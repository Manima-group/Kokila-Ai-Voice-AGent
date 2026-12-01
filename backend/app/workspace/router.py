"""Workspace: calling settings (smart follow-ups), remembered callers, getting-started checklist, incoming-calls overview."""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.agents.models import Agent
from app.audit.service import audit_ctx
from app.auth.deps import TenantContext, get_owned, require, require_capability
from app.contacts.models import Contact
from app.db.session import get_db
from app.platform.registry import PRODUCT_CALLING_AGENT
from app.telephony.models import Call, PhoneNumber
from app.tenants.models import Tenant

router = APIRouter(prefix="/workspace", tags=["workspace"], dependencies=[Depends(require_capability(PRODUCT_CALLING_AGENT, "voice.agents"))])
IST = ZoneInfo("Asia/Kolkata")
MISSED_SHORT_SECONDS = 10


class CallingSettingsIn(BaseModel):
    smart_followups: bool | None = None
    default_language: str | None = Field(default=None, pattern="^(en|hi|te|ta|kn|ml|mr)$")


def _calling_settings(t: Tenant) -> dict:
    s = t.settings or {}
    return {"smart_followups": bool(s.get("smart_followups", True)), "default_language": s.get("default_language", "en"), "business_name": t.name}


@router.get("/calling-settings")
def get_calling_settings(ctx: TenantContext = Depends(require("agents:read")), db: Session = Depends(get_db)) -> dict:
    t = db.get(Tenant, ctx.tenant_id)
    assert t is not None
    return _calling_settings(t)


@router.patch("/calling-settings")
def patch_calling_settings(body: CallingSettingsIn, ctx: TenantContext = Depends(require("tenant:write")), db: Session = Depends(get_db)) -> dict:
    t = db.get(Tenant, ctx.tenant_id)
    assert t is not None
    changes = body.model_dump(exclude_none=True)
    t.settings = {**(t.settings or {}), **changes}
    audit_ctx(db, ctx, "workspace.calling_settings_updated", "tenant", t.id, **changes)
    db.commit()
    return _calling_settings(t)


@router.get("/remembered-callers")
def remembered_callers(
    ctx: TenantContext = Depends(require("contacts:read")), db: Session = Depends(get_db), limit: int = Query(50, le=200), offset: int = 0
) -> dict:
    """People the agents will recognise: contacts with a summarised call since their last 'forget'."""
    last = (
        select(Call.contact_id, func.max(Call.created_at).label("last_call"), func.count().label("calls"))
        .where(Call.tenant_id == ctx.tenant_id, Call.contact_id.is_not(None), Call.summary.is_not(None))
        .group_by(Call.contact_id)
        .subquery()
    )
    reset = Contact.attributes["memory_reset_at"].astext
    stmt = (
        select(Contact, last.c.last_call, last.c.calls)
        .join(last, last.c.contact_id == Contact.id)
        .where(Contact.tenant_id == ctx.tenant_id, or_(reset.is_(None), last.c.last_call > func.cast(reset, Call.created_at.type)))
    )
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(stmt.order_by(last.c.last_call.desc()).limit(limit).offset(offset)).all()
    items = []
    for contact, last_call, calls in rows:
        summary = db.scalar(
            select(Call.summary)
            .where(Call.tenant_id == ctx.tenant_id, Call.contact_id == contact.id, Call.summary.is_not(None))
            .order_by(Call.created_at.desc())
            .limit(1)
        )
        items.append(
            {
                "contact_id": str(contact.id),
                "name": contact.name,
                "phone": contact.phone_e164,
                "calls": calls,
                "last_call_at": last_call.isoformat(),
                "last_summary": summary,
            }
        )
    return {"items": items, "total": total}


@router.post("/remembered-callers/{contact_id}/forget")
def forget_caller(contact_id: uuid.UUID, ctx: TenantContext = Depends(require("contacts:write")), db: Session = Depends(get_db)) -> dict:
    """Agents stop using earlier conversations with this person. Call records themselves are kept (see retention)."""
    contact = get_owned(db, Contact, contact_id, ctx)
    contact.attributes = {**(contact.attributes or {}), "memory_reset_at": datetime.now(UTC).isoformat()}
    audit_ctx(db, ctx, "workspace.caller_forgotten", "contact", contact.id)
    db.commit()
    return {"status": "forgotten"}


@router.get("/getting-started")
def getting_started(ctx: TenantContext = Depends(require("agents:read")), db: Session = Depends(get_db)) -> dict:
    tid = ctx.tenant_id
    t = db.get(Tenant, tid)
    assert t is not None
    published = db.scalar(select(func.count()).select_from(Agent).where(Agent.tenant_id == tid, Agent.status == "published")) or 0
    tested = db.scalar(select(func.count()).select_from(Call).where(Call.tenant_id == tid)) or 0
    numbers = db.scalar(select(func.count()).select_from(PhoneNumber).where(PhoneNumber.tenant_id == tid, PhoneNumber.status == "active")) or 0
    live = db.scalar(select(func.count()).select_from(Call).where(Call.tenant_id == tid, Call.is_mock.is_(False), Call.status == "completed")) or 0
    funded = t.billing_mode == "plan" or (t.credit_balance_minor or 0) > 0
    steps = [
        {"key": "business", "title": "Your business details", "done": bool(t.name), "href": "/settings"},
        {"key": "agent", "title": "Hire your first employee", "done": published > 0, "href": "/calling-agent"},
        {"key": "test", "title": "Hear it on a test call", "done": tested > 0, "href": "/calling-agent/voice-test"},
        {"key": "number", "title": "Connect a phone number", "done": numbers > 0, "href": "/calling-agent/phone-numbers"},
        {"key": "funds", "title": "Add credits or pick a plan", "done": funded, "href": "/billing"},
        {"key": "live", "title": "First real conversation", "done": live > 0, "href": "/calling-agent/calls"},
    ]
    done = sum(1 for s in steps if s["done"])
    return {"steps": steps, "done": done, "total": len(steps), "next": next((s for s in steps if not s["done"]), None)}


@router.get("/inbound")
def inbound_overview(ctx: TenantContext = Depends(require("calls:read")), db: Session = Depends(get_db)) -> dict:
    tid = ctx.tenant_id
    numbers = db.scalars(select(PhoneNumber).where(PhoneNumber.tenant_id == tid, PhoneNumber.status == "active").order_by(PhoneNumber.created_at)).all()
    agents = {a.id: a for a in db.scalars(select(Agent).where(Agent.tenant_id == tid))}
    receptionists = [a for a in agents.values() if a.status == "published" and a.channel == "inbound"]
    answering = [
        n
        for n in numbers
        if n.inbound_agent_id and agents.get(n.inbound_agent_id) and agents[n.inbound_agent_id].status == "published" and n.rental_status != "overdue"
    ]
    today = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    answered_today = (
        db.scalar(
            select(func.count())
            .select_from(Call)
            .where(Call.tenant_id == tid, Call.direction == "inbound", Call.status == "completed", Call.created_at >= today)
        )
        or 0
    )
    return {
        "answering": bool(answering),
        "answered_today": answered_today,
        "checklist": [
            {"key": "number", "title": "Get a phone number", "done": bool(numbers)},
            {"key": "receptionist", "title": "Hire a receptionist", "done": bool(receptionists)},
            {"key": "attach", "title": "Attach it to your number", "done": bool(answering)},
        ],
        "numbers": [
            {
                "id": str(n.id),
                "e164": n.e164,
                "label": n.label,
                "agent_id": str(n.inbound_agent_id) if n.inbound_agent_id else None,
                "agent_name": agents[n.inbound_agent_id].name if n.inbound_agent_id in agents else None,
                "live": n in answering,
                "rental_status": n.rental_status,
            }
            for n in numbers
        ],
        "receptionists": [{"id": str(a.id), "name": a.name} for a in receptionists],
    }


@router.get("/inbound/missed")
def missed_callers(ctx: TenantContext = Depends(require("calls:read")), db: Session = Depends(get_db), days: int = Query(7, ge=1, le=90)) -> dict:
    """Incoming calls that ended without a real conversation, grouped by caller, newest first."""
    since = datetime.now(UTC) - timedelta(days=days)
    missed = or_(Call.status.in_(("failed", "cancelled")), Call.duration_seconds < MISSED_SHORT_SECONDS)
    rows = db.execute(
        select(Call.from_number, func.count(), func.max(Call.created_at), func.max(Call.contact_id.cast(Call.from_number.type)))
        .where(Call.tenant_id == ctx.tenant_id, Call.direction == "inbound", Call.created_at >= since, missed)
        .group_by(Call.from_number)
        .order_by(func.max(Call.created_at).desc())
        .limit(200)
    ).all()
    answered_later = {
        r[0]
        for r in db.execute(
            select(Call.to_number).where(Call.tenant_id == ctx.tenant_id, Call.direction == "outbound", Call.status == "completed", Call.created_at >= since)
        ).all()
    }
    return {
        "items": [
            {"phone": frm, "missed_calls": n, "last_missed_at": last.isoformat(), "contact_id": cid, "called_back": frm in answered_later}
            for frm, n, last, cid in rows
            if frm
        ]
    }
