"""Credits & billing: balance, top-ups (Razorpay), statement, spend by agent, billing mode; Super Admin rates/grants."""

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.models import Agent
from app.audit.service import audit, audit_ctx
from app.auth.deps import Principal, TenantContext, require, require_superadmin
from app.billing.models import PaymentTransaction
from app.billing.service import gst_breakup
from app.core.config import get_settings
from app.core.errors import AppError, NotFound
from app.credits.models import CreditLedgerEntry
from app.credits.service import DEFAULT_RATES, apply_entry, rates, summary
from app.db.session import get_db
from app.schemas.common import ORM
from app.tenants.models import PlatformSetting, Tenant

router = APIRouter(prefix="/billing/credits", tags=["credits"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])


class TopupIn(BaseModel):
    amount_minor: int = Field(ge=100, le=50_000_000, description="Credits to add, in paise (GST is added on top)")


class ModeIn(BaseModel):
    billing_mode: str = Field(pattern="^(plan|prepaid)$")


class EntryOut(ORM):
    id: uuid.UUID
    entry_type: str
    amount_minor: int
    balance_after_minor: int
    description: str
    call_id: uuid.UUID | None
    agent_id: uuid.UUID | None
    created_at: datetime


@router.get("")
def get_summary(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db)) -> dict:
    return summary(db, ctx.tenant_id)


@router.post("/mode")
def set_mode(body: ModeIn, ctx: TenantContext = Depends(require("billing:write")), db: Session = Depends(get_db)) -> dict:
    t = db.get(Tenant, ctx.tenant_id)
    assert t is not None
    if t.billing_mode != body.billing_mode:
        audit_ctx(db, ctx, "billing.mode_changed", "tenant", t.id, old=t.billing_mode, new=body.billing_mode)
        t.billing_mode = body.billing_mode
        db.commit()
    return summary(db, ctx.tenant_id)


@router.post("/topup")
def topup(body: TopupIn, ctx: TenantContext = Depends(require("billing:write")), db: Session = Depends(get_db)) -> dict:
    """Create a Razorpay order for a credit top-up. Credits are added only when Razorpay's signed webhook confirms capture."""
    if body.amount_minor < rates(db)["min_topup_minor"]:
        raise AppError("Top-up is below the minimum amount", code="validation_error", status_code=422)
    from app.billing.router import razorpay_client

    tax, total = gst_breakup(body.amount_minor)
    tx_id = uuid.uuid4()
    try:
        order = razorpay_client().order.create(
            {"amount": total, "currency": "INR", "receipt": tx_id.hex[:40], "notes": {"tenant_id": str(ctx.tenant_id), "purpose": "credits"}}
        )
    except Exception as exc:  # noqa: BLE001
        raise AppError(f"Payment provider error: {exc.__class__.__name__}", code="payment_provider_error", status_code=502)
    db.add(
        PaymentTransaction(
            id=tx_id,
            tenant_id=ctx.tenant_id,
            razorpay_order_id=order["id"],
            plan_id=None,
            amount_minor=total,
            currency="INR",
            status="created",
            purpose="credits",
            meta={"subtotal": body.amount_minor, "tax": tax, "credits_minor": body.amount_minor},
        )
    )
    audit_ctx(db, ctx, "billing.credits_checkout_created", "payment", tx_id, credits_minor=body.amount_minor)
    db.commit()
    return {
        "order_id": order["id"],
        "amount_minor": total,
        "credits_minor": body.amount_minor,
        "tax_minor": tax,
        "currency": "INR",
        "key_id": get_settings().razorpay_key_id,
    }


def _statement_stmt(ctx: TenantContext, entry_type: str | None, days: int | None):
    stmt = select(CreditLedgerEntry).where(CreditLedgerEntry.tenant_id == ctx.tenant_id)
    if entry_type:
        stmt = stmt.where(CreditLedgerEntry.entry_type == entry_type)
    if days:
        stmt = stmt.where(CreditLedgerEntry.created_at >= datetime.now(UTC) - timedelta(days=days))
    return stmt.order_by(CreditLedgerEntry.created_at.desc())


@router.get("/statement")
def statement(
    ctx: TenantContext = Depends(require("billing:read")),
    db: Session = Depends(get_db),
    entry_type: str | None = None,
    days: int | None = Query(None, ge=1, le=3660),
    limit: int = Query(50, le=200),
    offset: int = 0,
) -> dict:
    stmt = _statement_stmt(ctx, entry_type, days)
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = db.scalars(stmt.limit(limit).offset(offset)).all()
    return {"items": [EntryOut.model_validate(r).model_dump(mode="json") for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/statement.csv")
def statement_csv(
    ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db), days: int | None = Query(None, ge=1, le=3660)
) -> StreamingResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "type", "description", "amount_inr", "balance_after_inr", "call_id"])
    for r in db.scalars(_statement_stmt(ctx, None, days).limit(100_000)):
        w.writerow(
            [r.created_at.isoformat(), r.entry_type, r.description, f"{r.amount_minor / 100:.2f}", f"{r.balance_after_minor / 100:.2f}", r.call_id or ""]
        )
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=kokila-credit-statement.csv"})


@router.get("/spending")
def spending(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db), days: int = Query(30, ge=1, le=366)) -> dict:
    """Where credits went, per agent ("employee")."""
    since = datetime.now(UTC) - timedelta(days=days)
    rows = db.execute(
        select(
            CreditLedgerEntry.agent_id,
            func.count(),
            func.coalesce(func.sum(CreditLedgerEntry.amount_minor), 0),
            func.coalesce(func.sum(CreditLedgerEntry.meta["blocks"].as_integer()), 0),
        )
        .where(CreditLedgerEntry.tenant_id == ctx.tenant_id, CreditLedgerEntry.entry_type == "call", CreditLedgerEntry.created_at >= since)
        .group_by(CreditLedgerEntry.agent_id)
    ).all()
    block = rates(db)["block_seconds"]
    names = {a.id: a.name for a in db.scalars(select(Agent).where(Agent.tenant_id == ctx.tenant_id))}
    total_spent = -sum(int(r[2]) for r in rows)
    items: list[dict[str, Any]] = []
    for agent_id, calls, amount, blocks in rows:
        spent = -int(amount)
        items.append(
            {
                "agent_id": str(agent_id) if agent_id else None,
                "agent_name": names.get(agent_id, "Deleted agent") if agent_id else "Unassigned",
                "spent_minor": spent,
                "share": round(spent / total_spent, 4) if total_spent else 0,
                "calls": int(calls),
                "minutes": round(int(blocks) * block / 60, 1),
                "per_call_minor": round(spent / calls) if calls else 0,
            }
        )
    items.sort(key=lambda x: x["spent_minor"], reverse=True)
    calls_total = sum(int(i["calls"]) for i in items)
    minutes_total = round(sum(float(i["minutes"]) for i in items), 1)
    return {
        "days": days,
        "spent_minor": total_spent,
        "calls": calls_total,
        "minutes": minutes_total,
        "avg_per_call_minor": round(total_spent / calls_total) if calls_total else None,
        "avg_call_seconds": round(minutes_total * 60 / calls_total) if calls_total else None,
        "agents": items,
    }


# --- Super Admin ---------------------------------------------------------------------------------------------


class RatesIn(BaseModel):
    standard_per_min_minor: int | None = Field(default=None, ge=1, le=100_000)
    premium_per_min_minor: int | None = Field(default=None, ge=1, le=100_000)
    block_seconds: int | None = Field(default=None, ge=1, le=60)
    number_monthly_minor: int | None = Field(default=None, ge=0, le=10_000_000)
    min_balance_to_dial_minor: int | None = Field(default=None, ge=0, le=10_000_000)
    min_topup_minor: int | None = Field(default=None, ge=100, le=10_000_000)
    low_balance_minor: int | None = Field(default=None, ge=0, le=10_000_000)


class GrantIn(BaseModel):
    amount_minor: int = Field(ge=-50_000_000, le=50_000_000)
    reason: str = Field(min_length=5, max_length=300)


@admin_router.get("/credit-rates")
def get_rates(_: Principal = Depends(require_superadmin), db: Session = Depends(get_db)) -> dict:
    return {"rates": rates(db), "defaults": DEFAULT_RATES}


@admin_router.put("/credit-rates")
def put_rates(body: RatesIn, principal: Principal = Depends(require_superadmin), db: Session = Depends(get_db)) -> dict:
    current = db.get(PlatformSetting, "credit_rates")
    value = {**(current.value if current else {}), **body.model_dump(exclude_none=True)}
    db.merge(PlatformSetting(key="credit_rates", value=value))
    audit(db, "platform.credit_rates_updated", actor_user_id=principal.user.id, actor_type="user", details=value)
    db.commit()
    return {"rates": rates(db)}


@admin_router.post("/tenants/{tenant_id}/credits")
def grant(tenant_id: uuid.UUID, body: GrantIn, principal: Principal = Depends(require_superadmin), db: Session = Depends(get_db)) -> dict:
    if db.get(Tenant, tenant_id) is None:
        raise NotFound("Tenant not found")
    entry = apply_entry(
        db,
        tenant_id,
        "grant" if body.amount_minor > 0 else "adjustment",
        body.amount_minor,
        f"admin:{uuid.uuid4().hex}",
        body.reason,
        created_by=principal.user.id,
    )
    audit(
        db,
        "platform.credits_adjusted",
        tenant_id=tenant_id,
        actor_user_id=principal.user.id,
        actor_type="user",
        details={"amount_minor": body.amount_minor, "reason": body.reason},
    )
    db.commit()
    return {"balance_minor": entry.balance_after_minor}
