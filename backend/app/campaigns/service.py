"""Consent-based outbound campaign engine: eligibility, compliance gates, dispatch, retries."""

import logging
import math
import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.models import Agent
from app.billing.service import check_call_allowed
from app.campaigns.models import CallAttempt, Campaign, CampaignContact
from app.contacts.models import Contact
from app.contacts.service import is_suppressed, valid_consent
from app.core.errors import AppError
from app.platform.entitlements import has as has_capability
from app.telephony.models import Call, PhoneNumber
from app.tenants.models import PlatformSetting, Tenant
from app.voice.base import OutboundRequest, ProviderError, customer_error
from app.voice.registry import get_provider

log = logging.getLogger("kokila.campaigns")

# TRAI TCCCPR: commercial calls only between 09:00 and 21:00 IST. Enforced regardless of campaign settings.
LEGAL_START, LEGAL_END, LEGAL_TZ = time(9, 0), time(21, 0), ZoneInfo("Asia/Kolkata")
RETRYABLE_OUTCOMES = {"no_answer", "busy", "failed"}
ACTIVE_ATTEMPT = ("queued", "dispatched", "in_progress")
MAX_CALLBACKS = 2  # "call me later" reschedules allowed per contact, on top of max_attempts
CALLBACK_HORIZON = timedelta(days=30)
# A call that reached a person (or a final decision) counts as "already called" for cross-campaign dedupe.
REACHED_OUTCOMES = {
    "interested",
    "qualified",
    "not_interested",
    "callback_requested",
    "appointment_requested",
    "appointment_confirmed",
    "human_transfer",
    "do_not_call",
}
OUTCOME_BUCKETS = {
    "interested": {"interested", "qualified", "appointment_requested", "appointment_confirmed", "human_transfer"},
    "call_back": {"callback_requested"},
    "not_interested": {"not_interested", "do_not_call"},
    "no_answer_retrying": {"no_answer", "busy", "failed", "voicemail"},
}
DEFAULT_CALL_SECONDS = 90


def kill_switch_on(db: Session) -> bool:
    s = db.get(PlatformSetting, "outbound_kill_switch")
    return bool(s and s.value.get("enabled"))


def _hm(v: str) -> time:
    h, m = v.split(":")
    return time(int(h), int(m))


def within_window(campaign: Campaign, at: datetime) -> tuple[bool, str | None]:
    legal = at.astimezone(LEGAL_TZ)
    if not (LEGAL_START <= legal.time() < LEGAL_END):
        return False, "outside_legal_hours_0900_2100_ist"
    local = at.astimezone(ZoneInfo(campaign.timezone))
    if local.weekday() not in (campaign.days_of_week or []):
        return False, "outside_campaign_days"
    if not (_hm(campaign.window_start) <= local.time() < _hm(campaign.window_end)):
        return False, "outside_campaign_window"
    if campaign.start_at and at < campaign.start_at:
        return False, "before_start"
    if campaign.end_at and at >= campaign.end_at:
        return False, "after_end"
    return True, None


def compliance_problems(db: Session, campaign: Campaign, tenant: Tenant, provider_name: str) -> list[str]:
    problems = []
    number = db.get(PhoneNumber, campaign.from_phone_number_id)
    if number is None or number.status != "active" or not number.outbound_enabled:
        problems.append("from_number_not_enabled_for_outbound")
    elif number.rental_status == "overdue":
        problems.append("from_number_rental_overdue")
    agent = db.get(Agent, campaign.agent_id)
    if agent is None or agent.status != "published" or not agent.provider_agent_id:
        problems.append("agent_not_published")
    if provider_name != "mock":
        comp = tenant.compliance or {}
        if not comp.get("outbound_approved"):
            problems.append("tenant_outbound_compliance_not_approved")
        # TCCCPR (Feb 2025 amendment): promotional calls from 140-series, service/transactional from 1600-series.
        if number is not None and number.number_type not in ("service", "promotional"):
            problems.append("caller_id_not_designated_commercial_series")
    return problems


def called_recently(db: Session, campaign: Campaign, contact: Contact, at: datetime | None = None) -> bool:
    """True if another campaign already reached this number within campaign.dedupe_days ("never call twice")."""
    if campaign.dedupe_days <= 0:
        return False
    since = (at or datetime.now(UTC)) - timedelta(days=campaign.dedupe_days)
    hit = db.scalar(
        select(Call.id)
        .where(
            Call.tenant_id == campaign.tenant_id,
            Call.contact_id == contact.id,
            Call.direction == "outbound",
            Call.campaign_id.is_distinct_from(campaign.id),
            Call.outcome.in_(REACHED_OUTCOMES),
            Call.created_at >= since,
        )
        .limit(1)
    )
    return hit is not None


def contact_eligibility(db: Session, campaign: Campaign, contact: Contact, at: datetime | None = None) -> str | None:
    """Return None if eligible, else the reason."""
    if is_suppressed(db, campaign.tenant_id, contact.phone_e164):
        return "suppressed"
    if not valid_consent(db, campaign.tenant_id, contact.id, campaign.purpose, at):
        return "no_valid_consent"
    if called_recently(db, campaign, contact, at):
        return "called_recently"
    return None


def campaign_minutes_used(db: Session, campaign_id: uuid.UUID) -> float:
    from app.billing.models import UsageRecord

    used = db.scalar(
        select(func.coalesce(func.sum(UsageRecord.quantity), 0))
        .join(Call, Call.id == UsageRecord.call_id)
        .where(Call.campaign_id == campaign_id, UsageRecord.kind == "voice_minutes")
    )
    return float(used or 0)


def auto_pause(campaign: Campaign, reason: str) -> None:
    if campaign.status == "running":
        campaign.status, campaign.pause_reason = "paused", reason
        log.warning("campaign %s auto-paused: %s", campaign.id, reason)


def record_dial_result(campaign: Campaign, *, connected: bool) -> None:
    """Track consecutive carrier/provider failures; pause when the threshold is reached."""
    if connected:
        campaign.consecutive_failures = 0
        return
    campaign.consecutive_failures = (campaign.consecutive_failures or 0) + 1
    if campaign.auto_pause_after_failures > 0 and campaign.consecutive_failures >= campaign.auto_pause_after_failures:
        auto_pause(campaign, "carrier_rejections")


def evaluate_contacts(db: Session, campaign: Campaign) -> dict:
    counts = {"eligible": 0, "ineligible": 0}
    for cc, contact in db.execute(
        select(CampaignContact, Contact)
        .join(Contact, Contact.id == CampaignContact.contact_id)
        .where(CampaignContact.campaign_id == campaign.id, CampaignContact.status.in_(("pending", "eligible", "ineligible")))
    ).all():
        reason = contact_eligibility(db, campaign, contact)
        cc.status, cc.ineligible_reason = ("ineligible", reason) if reason else ("eligible", None)
        counts["ineligible" if reason else "eligible"] += 1
    return counts


def start_campaign(db: Session, campaign: Campaign) -> dict:
    tenant = db.get(Tenant, campaign.tenant_id)
    assert tenant is not None
    if not has_capability(db, tenant.id, "voice.outbound"):
        raise AppError("Outbound campaigns are not enabled for your organization", code="capability_disabled", status_code=403)
    problems = compliance_problems(db, campaign, tenant, get_provider().name)
    if problems:
        raise AppError("Compliance prerequisites not met: " + ", ".join(problems), code="compliance_blocked", status_code=409)
    counts = evaluate_contacts(db, campaign)
    if counts["eligible"] == 0:
        raise AppError("No eligible contacts (consent/suppression checks)", code="no_eligible_contacts", status_code=409)
    campaign.status, campaign.pause_reason, campaign.consecutive_failures = "running", None, 0
    return counts


def dispatch_campaign(db: Session, campaign: Campaign, now: datetime | None = None) -> dict:
    """Dispatch due eligible contacts up to concurrency. Safe to run concurrently (row locks + unique keys)."""
    now = now or datetime.now(UTC)
    stats: dict[str, Any] = {"dispatched": 0, "skipped": 0, "failed": 0, "reason": None}
    tenant = db.get(Tenant, campaign.tenant_id)
    assert tenant is not None
    if campaign.status != "running":
        stats["reason"] = "not_running"
        return stats
    if not has_capability(db, tenant.id, "voice.outbound"):
        stats["reason"] = "capability_disabled"
        return stats
    if kill_switch_on(db) or tenant.outbound_paused or tenant.status != "active":
        stats["reason"] = "paused_by_kill_switch"
        return stats
    ok, why = within_window(campaign, now)
    if not ok:
        stats["reason"] = why
        return stats
    provider = get_provider()
    problems = compliance_problems(db, campaign, tenant, provider.name)
    if problems:
        stats["reason"] = ",".join(problems)
        return stats
    if campaign.max_minutes is not None and campaign_minutes_used(db, campaign.id) >= campaign.max_minutes:
        auto_pause(campaign, "minute_cap_reached")
        db.commit()
        stats["reason"] = "minute_cap_reached"
        return stats
    active = db.scalar(select(func.count()).select_from(CallAttempt).where(CallAttempt.campaign_id == campaign.id, CallAttempt.status.in_(ACTIVE_ATTEMPT))) or 0
    capacity = campaign.max_concurrency - active
    if capacity <= 0:
        stats["reason"] = "campaign_concurrency_limit"
        return stats
    # Pacing: never start more than max_calls_per_minute dials in any rolling minute.
    recent = (
        db.scalar(
            select(func.count())
            .select_from(CallAttempt)
            .where(CallAttempt.campaign_id == campaign.id, CallAttempt.dispatched_at > now - timedelta(minutes=1), CallAttempt.dispatched_at <= now)
        )
        or 0
    )
    capacity = min(capacity, campaign.max_calls_per_minute - recent)
    if capacity <= 0:
        stats["reason"] = "pacing_limit"
        return stats
    due = db.scalars(
        select(CampaignContact)
        .where(
            CampaignContact.campaign_id == campaign.id,
            CampaignContact.status == "eligible",
            (CampaignContact.next_attempt_at.is_(None)) | (CampaignContact.next_attempt_at <= now),
        )
        .order_by(CampaignContact.created_at)
        .limit(capacity)
        .with_for_update(skip_locked=True)
    ).all()
    agent = db.get(Agent, campaign.agent_id)
    number = db.get(PhoneNumber, campaign.from_phone_number_id)
    assert agent is not None and number is not None
    for cc in due:
        if campaign.status != "running":  # auto-paused mid-batch
            stats["reason"] = campaign.pause_reason
            break
        contact = db.get(Contact, cc.contact_id)
        assert contact is not None
        reason = contact_eligibility(db, campaign, contact, now)  # re-check at dial time
        if reason:
            cc.status, cc.ineligible_reason = "ineligible", reason
            stats["skipped"] += 1
            continue
        try:
            check_call_allowed(db, campaign.tenant_id)
        except AppError as exc:
            stats["reason"] = exc.code
            break
        attempt_no = cc.attempts + 1
        attempt = CallAttempt(
            tenant_id=campaign.tenant_id,
            campaign_id=campaign.id,
            campaign_contact_id=cc.id,
            attempt_no=attempt_no,
            idempotency_key=f"kk-{cc.id.hex}-{attempt_no}",
            status="queued",
            meta={},
        )
        db.add(attempt)
        cc.attempts, cc.status = attempt_no, "in_progress"
        db.commit()  # persist the attempt before contacting the provider (crash-safe, dedup by unique key)
        try:
            provider_call_id = provider.initiate_outbound_call(
                OutboundRequest(
                    from_number=number.e164,
                    to_number=contact.phone_e164,
                    provider_agent_id=agent.provider_agent_id or "",
                    idempotency_key=attempt.idempotency_key,
                    metadata={"kokila_tenant_id": str(campaign.tenant_id), "kokila_attempt_id": str(attempt.id), "kokila_campaign_id": str(campaign.id)},
                    dynamic_variables={**caller_memory(db, campaign.tenant_id, contact), **{str(k): str(v) for k, v in (cc.variables or {}).items()}},
                )
            )
        except ProviderError as exc:
            attempt.status, attempt.error, attempt.dispatched_at = "failed", customer_error(exc, "place this call")[:500], now
            _schedule_retry(campaign, cc, "failed", now, retryable=exc.retryable)
            record_dial_result(campaign, connected=False)
            stats["failed"] += 1
            db.commit()
            continue
        call = Call(
            tenant_id=campaign.tenant_id,
            provider=provider.name,
            provider_call_id=provider_call_id,
            direction="outbound",
            agent_id=agent.id,
            agent_version_id=agent.published_version_id,
            phone_number_id=number.id,
            contact_id=contact.id,
            campaign_id=campaign.id,
            call_attempt_id=attempt.id,
            from_number=number.e164,
            to_number=contact.phone_e164,
            status="provider_accepted",
            is_mock=provider.name == "mock",
            extracted={},
        )
        db.add(call)
        db.flush()
        attempt.status, attempt.provider_call_id, attempt.call_id, attempt.dispatched_at = "dispatched", provider_call_id, call.id, now
        db.commit()
        stats["dispatched"] += 1
    _maybe_complete(db, campaign)
    db.commit()
    return stats


def caller_memory(db: Session, tenant_id: uuid.UUID, contact: Contact) -> dict[str, str]:
    """Dynamic variables so the agent recognises a returning customer (name + last call summary).

    Off when the organisation disables smart follow-ups; calls before a "forget this caller" are ignored.
    """
    out = {"customer_name": contact.name or "", "previous_call_summary": "", "previous_call_outcome": ""}
    tenant = db.get(Tenant, tenant_id)
    if tenant is not None and not (tenant.settings or {}).get("smart_followups", True):
        return out
    stmt = select(Call).where(Call.tenant_id == tenant_id, Call.contact_id == contact.id, Call.summary.is_not(None))
    reset = (contact.attributes or {}).get("memory_reset_at")
    if reset:
        stmt = stmt.where(Call.created_at > datetime.fromisoformat(reset))
    last = db.scalar(stmt.order_by(Call.created_at.desc()).limit(1))
    if last is not None:
        out["previous_call_summary"] = (last.summary or "")[:600]
        out["previous_call_outcome"] = last.outcome or ""
    return out


def parse_callback_at(value: object, now: datetime) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LEGAL_TZ)
    if dt <= now or dt - now > CALLBACK_HORIZON:
        return None
    return dt


def _schedule_retry(
    campaign: Campaign, cc: CampaignContact, outcome: str | None, now: datetime, retryable: bool = True, callback_at: datetime | None = None
) -> None:
    cc.last_outcome = outcome
    if outcome == "callback_requested":
        # "Call me later": reschedule at the time the customer asked for (or after the retry delay).
        if cc.callbacks < MAX_CALLBACKS:
            cc.callbacks += 1
            cc.status, cc.next_attempt_at = "eligible", callback_at or now + timedelta(minutes=campaign.retry_delay_minutes)
        else:
            cc.status = "completed"
        return
    if retryable and outcome in RETRYABLE_OUTCOMES and cc.attempts < campaign.max_attempts:
        cc.status, cc.next_attempt_at = "eligible", now + timedelta(minutes=campaign.retry_delay_minutes)
    elif outcome in RETRYABLE_OUTCOMES or not retryable:
        cc.status = "exhausted"
    else:
        cc.status = "completed"


def on_call_finished(db: Session, call: Call) -> None:
    """Apply a finished call to its campaign contact.

    Runs on call_ended and again on call_analyzed: the analysed outcome (e.g. "call me later") usually arrives
    after the hang-up, so an attempt finished without an outcome is re-applied once the outcome is known.
    """
    from app.calls.service import TERMINAL

    if not call.call_attempt_id or call.status not in TERMINAL:
        return
    attempt = db.get(CallAttempt, call.call_attempt_id)
    if attempt is None:
        return
    first = attempt.status not in ("completed", "failed")
    if not first and not (attempt.outcome is None and call.outcome):
        return
    cc = db.get(CampaignContact, attempt.campaign_contact_id)
    campaign = db.get(Campaign, attempt.campaign_id)
    if first:
        attempt.status = "completed" if call.status == "completed" else "failed"
        if campaign is not None:
            # A carrier-level failure (dial_failed) counts toward auto-pause; busy/no-answer are normal and do not.
            if call.status == "completed":
                record_dial_result(campaign, connected=True)
            elif call.outcome == "failed":
                record_dial_result(campaign, connected=False)
    attempt.outcome = call.outcome
    if cc and campaign:
        now = datetime.now(UTC)
        if call.outcome == "do_not_call":
            cc.status, cc.last_outcome = "cancelled", "do_not_call"
        else:
            _schedule_retry(
                campaign,
                cc,
                call.outcome or ("failed" if call.status == "failed" else None),
                now,
                callback_at=parse_callback_at((call.extracted or {}).get("callback_at"), now),
            )
            if cc.status == "eligible" and campaign.status == "completed":
                campaign.status = "running"  # a late "call me later" reopens a finished list
        _maybe_complete(db, campaign)


def _maybe_complete(db: Session, campaign: Campaign) -> None:
    if campaign.status != "running" or campaign.kind in ("instant", "api"):  # always-on queues stay open
        return
    open_count = (
        db.scalar(
            select(func.count())
            .select_from(CampaignContact)
            .where(CampaignContact.campaign_id == campaign.id, CampaignContact.status.in_(("pending", "eligible", "in_progress")))
        )
        or 0
    )
    if open_count == 0:
        campaign.status = "completed"


def dispatch_all(db: Session) -> dict:
    results = {}
    for cid in db.scalars(select(Campaign.id).where(Campaign.status == "running")).all():
        campaign = db.get(Campaign, cid)
        if campaign is None:
            continue
        try:
            results[str(cid)] = dispatch_campaign(db, campaign)
        except Exception as exc:  # noqa: BLE001 - isolate tenants from each other's failures
            db.rollback()
            log.exception("dispatch failed for campaign %s", cid)
            results[str(cid)] = {"error": str(exc)[:200]}
    return results


def campaign_stats(db: Session, campaign_id: uuid.UUID) -> dict:
    by_status = dict(
        db.execute(select(CampaignContact.status, func.count()).where(CampaignContact.campaign_id == campaign_id).group_by(CampaignContact.status)).all()
    )
    by_outcome = dict(
        db.execute(select(Call.outcome, func.count()).where(Call.campaign_id == campaign_id, Call.outcome.is_not(None)).group_by(Call.outcome)).all()
    )
    attempts = db.scalar(select(func.count()).select_from(CallAttempt).where(CallAttempt.campaign_id == campaign_id)) or 0
    return {"contacts_by_status": by_status, "outcomes": by_outcome, "attempts": attempts, "progress": campaign_progress(db, campaign_id)}


def campaign_progress(db: Session, campaign_id: uuid.UUID, now: datetime | None = None) -> dict:
    """Live view: called / remaining / outcome buckets / estimated calling time remaining."""
    now = now or datetime.now(UTC)
    campaign = db.get(Campaign, campaign_id)
    assert campaign is not None
    rows = db.execute(
        select(CampaignContact.status, CampaignContact.attempts, CampaignContact.last_outcome).where(CampaignContact.campaign_id == campaign_id)
    ).all()
    buckets = dict.fromkeys(OUTCOME_BUCKETS, 0)
    total = called = remaining = in_progress = 0
    for status, attempts, last in rows:
        if status in ("ineligible", "cancelled") and not attempts:
            continue
        total += 1
        called += 1 if attempts else 0
        remaining += 1 if status in ("pending", "eligible") else 0
        in_progress += 1 if status == "in_progress" else 0
        for name, outcomes in OUTCOME_BUCKETS.items():
            if last in outcomes:
                buckets[name] += 1
                break
    avg = db.scalar(select(func.avg(Call.duration_seconds)).where(Call.campaign_id == campaign_id, Call.duration_seconds > 0))
    avg_seconds = int(avg) if avg else DEFAULT_CALL_SECONDS
    per_minute = max(1e-9, min(float(campaign.max_calls_per_minute), campaign.max_concurrency * 60.0 / max(avg_seconds, 1)))
    work = remaining + in_progress
    calls_last_minute = (
        db.scalar(
            select(func.count()).select_from(CallAttempt).where(CallAttempt.campaign_id == campaign_id, CallAttempt.dispatched_at > now - timedelta(minutes=1))
        )
        or 0
    )
    return {
        "total": total,
        "called": called,
        "remaining": remaining,
        "in_progress": in_progress,
        "buckets": buckets,
        "avg_call_seconds": avg_seconds,
        "calls_last_minute": calls_last_minute,
        "eta_minutes": math.ceil(work / per_minute) if work else 0,
        "minutes_used": campaign_minutes_used(db, campaign_id),
        "pause_reason": campaign.pause_reason,
    }
