"""Results & performance: performance analytics, live calling activity, lead/conversation summaries and CSV exports.

Channels: inbound (direction), instant (instant-lead queue), bulk (list campaigns), direct (test/API single calls).
All day/hour buckets use India time (Asia/Kolkata).
"""

import csv
import io
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import Select, String, and_, case, func, literal, or_, select
from sqlalchemy.orm import Session

from app.auth.deps import TenantContext, require, require_capability
from app.billing.service import LIVE_CALL_STATUSES
from app.campaigns.models import CallAttempt, Campaign
from app.contacts.models import Contact, Lead
from app.core.phone import mask_phone
from app.credits.models import CreditLedgerEntry
from app.db.session import get_db
from app.platform.registry import PRODUCT_CALLING_AGENT
from app.telephony.models import Call

IST = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/insights", tags=["insights"], dependencies=[Depends(require_capability(PRODUCT_CALLING_AGENT, "voice.agents"))])

NOT_CONNECTED = ("no_answer", "busy", "failed")
POSITIVE = ("interested", "qualified", "appointment_requested", "appointment_confirmed")
BOOKED = ("appointment_requested", "appointment_confirmed")
CHANNELS = ("inbound", "instant", "bulk", "direct")
HOT_SCORE = 70

CONNECTED = and_(Call.status == "completed", or_(Call.outcome.is_(None), Call.outcome.not_in(NOT_CONNECTED)))
TECH_FAILURE = and_(Call.status == "failed", or_(Call.outcome.is_(None), Call.outcome == "failed"))
CHANNEL = case(
    (Call.direction == "inbound", literal("inbound")),
    (Campaign.kind == "instant", literal("instant")),
    (Campaign.kind == "api", literal("direct")),
    (Call.campaign_id.is_not(None), literal("bulk")),
    else_=literal("direct"),
)


def _range(days: int, start: date | None, end: date | None) -> tuple[datetime, datetime]:
    if start and end:
        return datetime.combine(start, time.min, IST).astimezone(UTC), datetime.combine(end + timedelta(days=1), time.min, IST).astimezone(UTC)
    now = datetime.now(UTC)
    return now - timedelta(days=days), now


def _calls(ctx: TenantContext, since: datetime, until: datetime, agent_id, channel, min_duration, issues_only, include_mock) -> Select:
    stmt = (
        select(Call)
        .outerjoin(Campaign, Campaign.id == Call.campaign_id)
        .where(Call.tenant_id == ctx.tenant_id, Call.created_at >= since, Call.created_at < until)
    )
    if not include_mock:
        stmt = stmt.where(Call.is_mock.is_(False))
    if agent_id:
        stmt = stmt.where(Call.agent_id == agent_id)
    if channel:
        stmt = stmt.where(CHANNEL == channel)
    if min_duration:
        stmt = stmt.where(Call.duration_seconds >= min_duration)
    if issues_only:
        stmt = stmt.where(or_(TECH_FAILURE, Call.handoff_requested.is_(True), Call.sentiment == "negative"))
    return stmt


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


@router.get("/performance")
def performance(
    ctx: TenantContext = Depends(require("analytics:read")),
    db: Session = Depends(get_db),
    days: int = Query(30, ge=1, le=366),
    start: date | None = None,
    end: date | None = None,
    agent_id: uuid.UUID | None = None,
    channel: str | None = Query(None, pattern="^(inbound|instant|bulk|direct)$"),
    min_duration: int = Query(0, ge=0, le=7200),
    issues_only: bool = False,
    include_mock: bool = False,
) -> dict:
    since, until = _range(days, start, end)
    sub = (
        _calls(ctx, since, until, agent_id, channel, min_duration, issues_only, include_mock)
        .with_only_columns(
            Call.id, Call.status, Call.outcome, Call.duration_seconds, Call.created_at, Call.contact_id, CHANNEL.label("channel"), Call.handoff_requested
        )
        .subquery()
    )
    c = sub.c
    connected = and_(c.status == "completed", or_(c.outcome.is_(None), c.outcome.not_in(NOT_CONNECTED)))
    tech = and_(c.status == "failed", or_(c.outcome.is_(None), c.outcome == "failed"))
    total, conn, positive, booked, engaged, failures, avg_len, leads = db.execute(
        select(
            func.count(),
            func.count().filter(connected),
            func.count().filter(c.outcome.in_(POSITIVE)),
            func.count().filter(c.outcome.in_(BOOKED)),
            func.count().filter(connected, c.duration_seconds >= 30),
            func.count().filter(tech),
            func.avg(c.duration_seconds).filter(connected),
            func.count(func.distinct(c.contact_id)).filter(c.outcome.in_(POSITIVE)),
        )
    ).one()
    credits = db.scalar(
        select(func.coalesce(func.sum(CreditLedgerEntry.amount_minor), 0)).where(
            CreditLedgerEntry.call_id.in_(select(c.id)), CreditLedgerEntry.tenant_id == ctx.tenant_id
        )
    )
    day = func.date_trunc("day", func.timezone("Asia/Kolkata", c.created_at)).label("d")
    series = db.execute(
        select(day, func.count(), func.count().filter(connected), func.count().filter(c.outcome.in_(POSITIVE))).group_by(day).order_by(day)
    ).all()
    hour = func.extract("hour", func.timezone("Asia/Kolkata", c.created_at)).label("h")
    hours = {int(h): (n, k) for h, n, k in db.execute(select(hour, func.count(), func.count().filter(connected)).group_by(hour)).all()}
    by_channel = {
        ch: (n, k, p)
        for ch, n, k, p in db.execute(
            select(c.channel, func.count(), func.count().filter(connected), func.count().filter(c.outcome.in_(POSITIVE))).group_by(c.channel)
        ).all()
    }
    outcomes: dict[str, int] = dict(db.execute(select(c.outcome, func.count()).where(c.outcome.is_not(None)).group_by(c.outcome)).all())
    return {
        "range": {"since": since.isoformat(), "until": until.isoformat()},
        "filters": {"agent_id": str(agent_id) if agent_id else None, "channel": channel, "min_duration": min_duration, "issues_only": issues_only},
        "calls": total,
        "connected": conn,
        "connect_rate": _rate(conn, total),
        "conversion": _rate(positive, conn),
        "avg_call_seconds": round(float(avg_len)) if avg_len else None,
        "leads": leads,
        "success_rate": _rate(total - failures, total),
        "credits_used_minor": -int(credits or 0),
        "series": [{"day": d.date().isoformat(), "calls": n, "connected": k, "positive": p} for d, n, k, p in series],
        "funnel": [
            {"stage": "Dialled / received", "count": total},
            {"stage": "Connected", "count": conn},
            {"stage": "Talked 30s+", "count": engaged},
            {"stage": "Interested", "count": positive},
            {"stage": "Booked", "count": booked},
        ],
        "outcomes": outcomes,
        "by_channel": [
            {
                "channel": ch,
                "calls": by_channel.get(ch, (0, 0, 0))[0],
                "connected": by_channel.get(ch, (0, 0, 0))[1],
                "positive": by_channel.get(ch, (0, 0, 0))[2],
            }
            for ch in CHANNELS
        ],
        "busiest_hours": [{"hour": h, "calls": hours.get(h, (0, 0))[0], "connected": hours.get(h, (0, 0))[1]} for h in range(24)],
    }


@router.get("/live")
def live(ctx: TenantContext = Depends(require("calls:read")), db: Session = Depends(get_db)) -> dict:
    """Header pill + popover: what is happening on the phone right now (last-5-minute rates)."""
    now = datetime.now(UTC)
    fresh = Call.created_at >= now - timedelta(hours=3)  # ignore calls stuck without a final event
    talking, ringing = db.execute(
        select(
            func.count().filter(Call.status == "in_progress"),
            func.count().filter(Call.status.in_(tuple(s for s in LIVE_CALL_STATUSES if s != "in_progress"))),
        ).where(Call.tenant_id == ctx.tenant_id, fresh)
    ).one()
    window = now - timedelta(minutes=5)
    started = db.scalar(select(func.count()).select_from(Call).where(Call.tenant_id == ctx.tenant_id, Call.created_at >= window)) or 0
    first, retries = db.execute(
        select(func.count().filter(CallAttempt.attempt_no == 1), func.count().filter(CallAttempt.attempt_no > 1)).where(
            CallAttempt.tenant_id == ctx.tenant_id, CallAttempt.dispatched_at >= window
        )
    ).one()
    waiting = (
        db.scalar(
            select(func.count())
            .select_from(Call)
            .where(
                Call.tenant_id == ctx.tenant_id,
                Call.status.in_(("completed", "failed", "cancelled")),
                Call.analysis_status != "completed",
                Call.ended_at >= now - timedelta(minutes=30),
            )
        )
        or 0
    )
    return {
        "on_calls_now": talking + ringing,
        "talking": talking,
        "ringing": ringing,
        "calls_per_min": round(started / 5, 1),
        "first_calls_per_min": round(first / 5, 1),
        "retries_per_min": round(retries / 5, 1),
        "waiting_for_result": waiting,
        "updated_at": now.isoformat(),
    }


# --- Leads ---------------------------------------------------------------------------------------------------


def _lead_query(ctx: TenantContext, q, status, outcome, hot_only, channel_source, contacted_days, assigned_to_me) -> Select:
    stmt = select(Lead, Contact).join(Contact, Contact.id == Lead.contact_id).where(Lead.tenant_id == ctx.tenant_id)
    if ctx.role == "OPERATOR" or assigned_to_me:
        stmt = stmt.where(Lead.assigned_to == ctx.user.id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Contact.name.ilike(like), Contact.phone_e164.ilike(like), Lead.qualification.cast(String).ilike(like), Lead.notes.ilike(like)))
    if status:
        stmt = stmt.where(Lead.status == status)
    if outcome:
        stmt = stmt.where(Lead.last_outcome == outcome)
    if hot_only:
        stmt = stmt.where(or_(Lead.score >= HOT_SCORE, Lead.last_outcome.in_(POSITIVE)))
    if channel_source:
        stmt = stmt.where(Lead.source == channel_source)
    if contacted_days:
        stmt = stmt.where(Lead.updated_at >= datetime.now(UTC) - timedelta(days=contacted_days))
    return stmt


@router.get("/leads")
def leads(
    ctx: TenantContext = Depends(require("leads:read")),
    db: Session = Depends(get_db),
    q: str | None = Query(None, max_length=100),
    status: str | None = None,
    outcome: str | None = None,
    hot_only: bool = False,
    source: str | None = None,
    contacted_days: int | None = Query(None, ge=1, le=366),
    assigned_to_me: bool = False,
    sort: str = Query("recent", pattern="^(recent|score|follow_up)$"),
    limit: int = Query(100, le=500),
    offset: int = 0,
) -> dict:
    """Leads & results: summary counters, filters, and rows for list / pipeline / cards / priority views."""
    base = _lead_query(ctx, q, status, outcome, hot_only, source, contacted_days, assigned_to_me)
    sub = base.with_only_columns(Lead.id, Lead.status, Lead.score, Lead.last_outcome, Lead.next_follow_up_at).subquery()
    total, qualified, pending_cb, hot = db.execute(
        select(
            func.count(),
            func.count().filter(sub.c.status.in_(("qualified", "converted"))),
            func.count().filter(or_(sub.c.last_outcome == "callback_requested", sub.c.next_follow_up_at.is_not(None))),
            func.count().filter(or_(sub.c.score >= HOT_SCORE, sub.c.last_outcome.in_(POSITIVE))),
        )
    ).one()
    order: Any = {"recent": Lead.updated_at.desc(), "score": Lead.score.desc(), "follow_up": Lead.next_follow_up_at.asc().nulls_last()}[sort]
    rows = db.execute(base.order_by(order).limit(limit).offset(offset)).all()
    by_status: dict[str, int] = dict(db.execute(select(sub.c.status, func.count()).group_by(sub.c.status)).all())
    return {
        "summary": {"total": total, "qualified": qualified, "pending_callback": pending_cb, "hot": hot, "by_status": by_status},
        "items": [_lead_row(lead, contact) for lead, contact in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def _lead_row(lead: Lead, contact: Contact) -> dict[str, Any]:
    return {
        "id": str(lead.id),
        "contact_id": str(contact.id),
        "name": contact.name,
        "phone": contact.phone_e164,
        "status": lead.status,
        "score": lead.score,
        "hot": lead.score >= HOT_SCORE or (lead.last_outcome or "") in POSITIVE,
        "source": lead.source,
        "last_outcome": lead.last_outcome,
        "next_follow_up_at": lead.next_follow_up_at.isoformat() if lead.next_follow_up_at else None,
        "qualification": lead.qualification or {},
        "assigned_to": str(lead.assigned_to) if lead.assigned_to else None,
        "updated_at": lead.updated_at.isoformat(),
    }


def _csv(rows: list[list[Any]], filename: str) -> StreamingResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    for r in rows:
        # Neutralise spreadsheet formula injection in user-supplied text.
        w.writerow([("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") and not v[1:2].isdigit() else v for v in r])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename={filename}"})


@router.get("/leads.csv")
def export_leads(
    ctx: TenantContext = Depends(require("leads:read")),
    db: Session = Depends(get_db),
    q: str | None = Query(None, max_length=100),
    status: str | None = None,
    outcome: str | None = None,
    hot_only: bool = False,
    source: str | None = None,
    contacted_days: int | None = Query(None, ge=1, le=366),
) -> StreamingResponse:
    rows = db.execute(_lead_query(ctx, q, status, outcome, hot_only, source, contacted_days, False).order_by(Lead.updated_at.desc()).limit(50_000)).all()
    keys = sorted({k for lead, _ in rows for k in (lead.qualification or {})})
    out: list[list[Any]] = [["name", "phone", "status", "score", "last_outcome", "source", "next_follow_up_at", "updated_at", *keys]]
    for lead, ct in rows:
        q_ = lead.qualification or {}
        out.append(
            [
                ct.name or "",
                ct.phone_e164,
                lead.status,
                lead.score,
                lead.last_outcome or "",
                lead.source,
                lead.next_follow_up_at or "",
                lead.updated_at.isoformat(),
                *[q_.get(k, "") for k in keys],
            ]
        )
    return _csv(out, "kokila-leads.csv")


# --- Conversations -------------------------------------------------------------------------------------------


@router.get("/conversations")
def conversations_summary(
    ctx: TenantContext = Depends(require("calls:read")), db: Session = Depends(get_db), days: int | None = Query(None, ge=1, le=3660)
) -> dict:
    person = case((Call.direction == "inbound", Call.from_number), else_=Call.to_number)
    stmt = select(func.count(), func.count(func.distinct(person)).filter(Call.outcome.in_(POSITIVE))).where(Call.tenant_id == ctx.tenant_id)
    if days:
        stmt = stmt.where(Call.created_at >= datetime.now(UTC) - timedelta(days=days))
    calls, qualified = db.execute(stmt).one()
    credits = db.scalar(
        select(func.coalesce(func.sum(CreditLedgerEntry.amount_minor), 0)).where(
            CreditLedgerEntry.tenant_id == ctx.tenant_id, CreditLedgerEntry.entry_type == "call"
        )
    )
    return {"calls": calls, "qualified_people": qualified, "credits_used_minor": -int(credits or 0)}


@router.get("/conversations.csv")
def export_calls(
    ctx: TenantContext = Depends(require("calls:read")),
    db: Session = Depends(get_db),
    days: int = Query(30, ge=1, le=3660),
    agent_id: uuid.UUID | None = None,
    channel: str | None = Query(None, pattern="^(inbound|instant|bulk|direct)$"),
) -> StreamingResponse:
    since, until = _range(days, None, None)
    stmt = _calls(ctx, since, until, agent_id, channel, 0, False, True).add_columns(CHANNEL.label("channel")).order_by(Call.created_at.desc()).limit(50_000)
    rows = db.execute(stmt).all()
    full = ctx.can("calls:transcript")
    out: list[list[Any]] = [["started_at", "direction", "channel", "from", "to", "status", "outcome", "duration_seconds", "sentiment", "summary", "is_test"]]
    for call, ch in rows:
        frm, to = (call.from_number, call.to_number) if full else (mask_phone(call.from_number), mask_phone(call.to_number))
        out.append(
            [
                (call.started_at or call.created_at).isoformat(),
                call.direction,
                ch,
                frm or "",
                to or "",
                call.status,
                call.outcome or "",
                call.duration_seconds,
                call.sentiment or "",
                call.summary or "",
                call.is_mock,
            ]
        )
    return _csv(out, "kokila-conversations.csv")
