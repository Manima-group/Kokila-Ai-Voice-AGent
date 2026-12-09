"""Prepaid credit wallet (pay-as-you-go talk time).

Rules (configurable by the Super Admin via platform setting ``credit_rates``):
* 1 credit = Rs 1. Amounts are stored in paise.
* Talk time is charged per 30-second block at the agent's voice-tier rate (standard / premium).
* Calls nobody answered (ringing, busy, no answer, dial failure) cost nothing. Mock calls are never charged.
* Inbound calls use credits at the same rate.
* A new call is blocked when the balance is below ``min_balance_to_dial_minor``.
* Every movement is an append-only ledger entry with an idempotency reference.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.credits.models import CreditLedgerEntry
from app.tenants.models import PlatformSetting, Tenant

DEFAULT_RATES: dict[str, int] = {
    "standard_per_min_minor": 500,  # Rs 5.00 / min
    "premium_per_min_minor": 680,  # Rs 6.80 / min
    "block_seconds": 30,
    "number_monthly_minor": 64900,  # Rs 649 / month
    "min_balance_to_dial_minor": 500,
    "min_topup_minor": 10000,  # Rs 100
    "low_balance_minor": 10000,
}
NOT_CONNECTED_OUTCOMES = {"no_answer", "busy", "failed"}


class InsufficientCredits(AppError):
    status_code = 402
    code = "insufficient_credits"


def rates(db: Session) -> dict[str, int]:
    s = db.get(PlatformSetting, "credit_rates")
    merged = dict(DEFAULT_RATES)
    if s and isinstance(s.value, dict):
        merged.update({k: int(v) for k, v in s.value.items() if k in DEFAULT_RATES and isinstance(v, int | float)})
    return merged


def per_min_rate(r: dict[str, int], voice_tier: str | None) -> int:
    return r["premium_per_min_minor"] if voice_tier == "premium" else r["standard_per_min_minor"]


def billable_blocks(duration_seconds: int | None, block_seconds: int) -> int:
    if not duration_seconds or duration_seconds <= 0:
        return 0
    return math.ceil(duration_seconds / block_seconds)


def call_cost_minor(r: dict[str, int], *, connected: bool, duration_seconds: int | None, voice_tier: str | None) -> tuple[int, int]:
    """Return (cost_minor, blocks). Unanswered calls are free."""
    if not connected:
        return 0, 0
    blocks = billable_blocks(duration_seconds, r["block_seconds"])
    per_block = math.ceil(per_min_rate(r, voice_tier) * r["block_seconds"] / 60)
    return blocks * per_block, blocks


def apply_entry(
    db: Session,
    tenant_id: uuid.UUID,
    entry_type: str,
    amount_minor: int,
    reference: str,
    description: str,
    *,
    call_id: uuid.UUID | None = None,
    agent_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
    meta: dict[str, Any] | None = None,
) -> CreditLedgerEntry:
    """Idempotent on (tenant, reference). Locks the tenant row so concurrent entries serialise."""
    existing = db.scalar(select(CreditLedgerEntry).where(CreditLedgerEntry.tenant_id == tenant_id, CreditLedgerEntry.reference == reference))
    if existing is not None:
        return existing
    tenant = db.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise AppError("Unknown organisation", code="not_found", status_code=404)
    tenant.credit_balance_minor = int(tenant.credit_balance_minor or 0) + int(amount_minor)
    entry = CreditLedgerEntry(
        tenant_id=tenant_id,
        entry_type=entry_type,
        amount_minor=int(amount_minor),
        balance_after_minor=tenant.credit_balance_minor,
        reference=reference[:120],
        description=description,
        call_id=call_id,
        agent_id=agent_id,
        created_by=created_by,
        meta=meta or {},
    )
    db.add(entry)
    db.flush()
    return entry


def is_prepaid(db: Session, tenant_id: uuid.UUID) -> bool:
    t = db.get(Tenant, tenant_id)
    return bool(t and t.billing_mode == "prepaid")


def require_balance_to_dial(db: Session, tenant_id: uuid.UUID) -> None:
    t = db.get(Tenant, tenant_id)
    if t is None or t.billing_mode != "prepaid":
        return
    if int(t.credit_balance_minor or 0) < rates(db)["min_balance_to_dial_minor"]:
        raise InsufficientCredits("Not enough credits to place a call. Add credits to continue.")


def charge_call(db: Session, call: Any) -> CreditLedgerEntry | None:
    """Debit a finished call once (reference call:<id>). No-op for plan tenants and mock calls."""
    if call.is_mock or not is_prepaid(db, call.tenant_id):
        return None
    from app.core.demo import is_public_demo

    if is_public_demo() and call.direction == "outbound":
        return None  # public demo: every outbound call is a test call, paid for in full when it was placed
    from app.agents.models import Agent

    agent = db.get(Agent, call.agent_id) if call.agent_id else None
    tier = agent.voice_tier if agent else "standard"
    connected = call.status == "completed" and call.outcome not in NOT_CONNECTED_OUTCOMES
    r = rates(db)
    cost, blocks = call_cost_minor(r, connected=connected, duration_seconds=call.duration_seconds, voice_tier=tier)
    if cost == 0:
        return None
    return apply_entry(
        db,
        call.tenant_id,
        "call",
        -cost,
        f"call:{call.id}",
        f"{'Incoming' if call.direction == 'inbound' else 'Outgoing'} call · {blocks * r['block_seconds']}s billed ({tier})",
        call_id=call.id,
        agent_id=call.agent_id,
        meta={"blocks": blocks, "duration_seconds": call.duration_seconds, "voice_tier": tier, "per_min_minor": per_min_rate(r, tier)},
    )


def charge_number_rentals(db: Session, now: datetime | None = None) -> dict:
    """Monthly number rental for prepaid tenants. Overdue numbers stop working until the balance covers the fee."""
    from app.telephony.models import PhoneNumber

    now = now or datetime.now(UTC)
    out = {"charged": 0, "overdue": 0}
    numbers = db.scalars(
        select(PhoneNumber).where(
            PhoneNumber.status == "active",
            PhoneNumber.monthly_fee_minor.is_not(None),
            (PhoneNumber.paid_until.is_(None)) | (PhoneNumber.paid_until <= now),
        )
    ).all()
    from app.core.demo import is_public_demo

    demo_free = is_public_demo()
    for n in numbers:
        tenant = db.get(Tenant, n.tenant_id)
        if tenant is None or tenant.billing_mode != "prepaid":
            continue
        if demo_free:  # public demo: numbers cost the demo pool nothing, so demo credits are spent only on calls
            if n.rental_status == "overdue":
                n.rental_status = "ok"
                _sync_line(db, n)
            n.paid_until = now + timedelta(days=30)
            continue
        fee = int(n.monthly_fee_minor or 0)
        if int(tenant.credit_balance_minor or 0) < fee:
            if n.rental_status != "overdue":
                n.rental_status = "overdue"
                _sync_line(db, n)  # Sarvam lines stop answering
            out["overdue"] += 1
            continue
        was_overdue = n.rental_status == "overdue"
        period = (n.paid_until or now).strftime("%Y-%m-%d")
        apply_entry(db, n.tenant_id, "number_rental", -fee, f"number:{n.id}:{period}", f"Phone number {n.e164} · 30 days")
        n.paid_until = (n.paid_until if n.paid_until and n.paid_until > now - timedelta(days=30) else now) + timedelta(days=30)
        n.rental_status = "ok"
        if was_overdue:
            _sync_line(db, n)
        out["charged"] += 1
    db.commit()
    return out


def _sync_line(db: Session, number: Any) -> None:
    if number.provider == "sarvam":
        from app.telephony.store import sync_line_for

        sync_line_for(db, number, strict=False)


def summary(db: Session, tenant_id: uuid.UUID, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    t = db.get(Tenant, tenant_id)
    assert t is not None
    r = rates(db)
    spent_24h = db.scalar(
        select(func.coalesce(func.sum(CreditLedgerEntry.amount_minor), 0)).where(
            CreditLedgerEntry.tenant_id == tenant_id, CreditLedgerEntry.amount_minor < 0, CreditLedgerEntry.created_at >= now - timedelta(hours=24)
        )
    )
    calls_30 = db.execute(
        select(func.count(), func.coalesce(func.sum(CreditLedgerEntry.amount_minor), 0)).where(
            CreditLedgerEntry.tenant_id == tenant_id, CreditLedgerEntry.entry_type == "call", CreditLedgerEntry.created_at >= now - timedelta(days=30)
        )
    ).one()
    last_topup = db.scalar(
        select(CreditLedgerEntry)
        .where(CreditLedgerEntry.tenant_id == tenant_id, CreditLedgerEntry.entry_type.in_(("topup", "grant")))
        .order_by(CreditLedgerEntry.created_at.desc())
        .limit(1)
    )
    bal = int(t.credit_balance_minor or 0)
    return {
        "billing_mode": t.billing_mode,
        "balance_minor": bal,
        "low_balance": bal < r["low_balance_minor"],
        "minutes_left": {
            "premium": round(max(bal, 0) / r["premium_per_min_minor"], 1),
            "standard": round(max(bal, 0) / r["standard_per_min_minor"], 1),
        },
        "spent_24h_minor": -int(spent_24h or 0),
        "calls_30d": {"count": int(calls_30[0]), "spent_minor": -int(calls_30[1] or 0)},
        "last_topup": {"amount_minor": last_topup.amount_minor, "at": last_topup.created_at.isoformat()} if last_topup else None,
        "rates": r,
    }
