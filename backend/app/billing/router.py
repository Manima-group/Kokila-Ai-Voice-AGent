import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit.service import audit, audit_ctx
from app.auth.deps import TenantContext, require
from app.billing.models import Invoice, PaymentTransaction, Plan, Subscription, UsageRecord
from app.billing.service import current_entitlement, gst_breakup
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, ServiceUnavailable, Unauthorized
from app.db.session import SessionLocal, get_db
from app.integrations.models import WebhookEvent
from app.schemas.common import ORM, paginate

router = APIRouter(prefix="/billing", tags=["billing"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])


class PlanOut(ORM):
    id: uuid.UUID
    code: str
    name: str
    price_minor: int
    currency: str
    interval_months: int
    included_minutes: int
    overage_per_minute_minor: int | None
    max_agents: int
    max_concurrent_calls: int
    max_users: int
    features: dict


class CheckoutIn(BaseModel):
    plan_code: str


class VerifyIn(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class PaymentOut(ORM):
    id: uuid.UUID
    razorpay_order_id: str
    razorpay_payment_id: str | None
    amount_minor: int
    currency: str
    status: str
    created_at: datetime
    captured_at: datetime | None


class InvoiceOut(ORM):
    id: uuid.UUID
    number: str
    period_start: datetime
    period_end: datetime
    subtotal_minor: int
    tax_minor: int
    total_minor: int
    currency: str
    status: str
    line_items: list
    created_at: datetime


_client_factory = None


def razorpay_client():
    s = get_settings()
    if _client_factory:
        return _client_factory()
    if not s.payments_configured:
        raise ServiceUnavailable("Payments are not configured (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET)")
    import razorpay

    return razorpay.Client(auth=(s.razorpay_key_id, s.razorpay_key_secret))


MIN_ORDER_MINOR = 100  # Razorpay's minimum order amount (Rs 1)


def create_order(amount_minor: int, currency: str, receipt: str, notes: dict) -> dict:
    """Create a Razorpay order. Provider failures become 502s with a clear code (never a 401: that means *our* session)."""
    if amount_minor < MIN_ORDER_MINOR:
        raise AppError("Amount must be at least Rs 1 (100 paise)", code="validation_error", status_code=422)
    client = razorpay_client()
    try:
        return client.order.create({"amount": amount_minor, "currency": currency, "receipt": receipt, "notes": notes})
    except Exception as exc:  # noqa: BLE001 - razorpay raises BadRequestError / ServerError / GatewayError
        if "authentication" in str(exc).lower():
            raise AppError(
                "Razorpay rejected the API keys. Check RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET (test keys start with rzp_test_).",
                code="payment_provider_auth",
                status_code=502,
            )
        raise AppError(f"Payment provider error: {exc.__class__.__name__}", code="payment_provider_error", status_code=502)


def confirm_with_razorpay(db: Session, tx: PaymentTransaction, payment_id: str) -> bool:
    """Ask Razorpay (with our secret) whether the payment is captured; activate if so. The webhook remains the backup.

    Returns True when the payment is now captured. Any error leaves activation to the webhook.
    """
    try:
        payment = razorpay_client().payment.fetch(payment_id)
    except Exception:  # noqa: BLE001 - provider unreachable or unknown id: the webhook will confirm later
        return False
    if (
        not isinstance(payment, dict)
        or payment.get("order_id") != tx.razorpay_order_id
        or payment.get("status") != "captured"
        or int(payment.get("amount") or 0) != tx.amount_minor
    ):
        return False
    # populate_existing: re-read the row under the lock, so a webhook that just captured it is seen (no double credit)
    locked = db.scalar(select(PaymentTransaction).where(PaymentTransaction.id == tx.id).with_for_update().execution_options(populate_existing=True))
    if locked is None:
        return False
    activate_from_payment(db, locked, payment_id, int(payment.get("amount", 0)))
    return locked.status == "captured"


def set_client_factory(factory) -> None:
    global _client_factory
    _client_factory = factory


@router.get("/plans", response_model=list[PlanOut])
def plans(_: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db)):
    return db.scalars(select(Plan).where(Plan.is_active.is_(True), Plan.is_public.is_(True)).order_by(Plan.price_minor)).all()


@router.get("/subscription")
def subscription(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db)) -> dict:
    ent = current_entitlement(db, ctx.tenant_id)
    db.commit()
    if ent is None:
        return {"subscription": None}
    sub, plan = ent.subscription, ent.plan
    return {
        "status": sub.status,
        "plan": PlanOut.model_validate(plan).model_dump(mode="json"),  # type: ignore[attr-defined]
        "current_period_start": sub.current_period_start.isoformat(),
        "current_period_end": sub.current_period_end.isoformat(),  # type: ignore[attr-defined]
        "minutes_used": ent.minutes_used,
        "minutes_included": plan.included_minutes,
        "billing_configured": get_settings().billing_configured,  # type: ignore[attr-defined]
    }


@router.get("/usage")
def usage(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db), days: int = Query(30, le=366)) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = db.execute(
        select(func.date_trunc("day", UsageRecord.occurred_at).label("d"), func.sum(UsageRecord.quantity), func.count())
        .where(UsageRecord.tenant_id == ctx.tenant_id, UsageRecord.occurred_at >= since, UsageRecord.is_mock.is_(False))
        .group_by("d")
        .order_by("d")
    ).all()
    mock = db.scalar(
        select(func.coalesce(func.sum(UsageRecord.quantity), 0)).where(
            UsageRecord.tenant_id == ctx.tenant_id, UsageRecord.occurred_at >= since, UsageRecord.is_mock.is_(True)
        )
    )
    return {"daily": [{"day": d.date().isoformat(), "minutes": float(m), "calls": c} for d, m, c in rows], "mock_minutes_excluded": float(mock or 0)}


@router.post("/checkout")
def checkout(body: CheckoutIn, ctx: TenantContext = Depends(require("billing:write")), db: Session = Depends(get_db)) -> dict:
    plan = db.scalar(select(Plan).where(Plan.code == body.plan_code, Plan.is_active.is_(True)))
    if plan is None or plan.price_minor <= 0:
        raise NotFound("Plan not available for purchase")
    tax, total = gst_breakup(plan.price_minor)
    tx_id = uuid.uuid4()
    order = create_order(total, plan.currency, tx_id.hex[:40], {"tenant_id": str(ctx.tenant_id), "plan": plan.code})
    db.add(
        PaymentTransaction(
            id=tx_id,
            tenant_id=ctx.tenant_id,
            razorpay_order_id=order["id"],
            plan_id=plan.id,
            amount_minor=total,
            currency=plan.currency,
            status="created",
            meta={"subtotal": plan.price_minor, "tax": tax},
        )
    )
    audit_ctx(db, ctx, "billing.checkout_created", "payment", tx_id, plan=plan.code)
    db.commit()
    return {"order_id": order["id"], "amount_minor": total, "currency": plan.currency, "key_id": get_settings().razorpay_key_id}


@router.post("/verify")
def verify(body: VerifyIn, ctx: TenantContext = Depends(require("billing:write")), db: Session = Depends(get_db)) -> dict:
    """Client-side checkout callback. Verifies the signature but does NOT activate the plan; the signed webhook does."""
    tx = db.scalar(
        select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == body.razorpay_order_id, PaymentTransaction.tenant_id == ctx.tenant_id)
    )
    if tx is None:
        raise NotFound("Order not found")
    client = razorpay_client()
    try:
        client.utility.verify_payment_signature(body.model_dump())
    except Exception:  # noqa: BLE001 - razorpay raises SignatureVerificationError
        audit_ctx(db, ctx, "billing.signature_invalid", "payment", tx.id)
        db.commit()
        raise AppError("Payment signature verification failed", code="invalid_signature", status_code=400)
    if tx.status == "created":
        tx.status = "client_verified"
    db.commit()
    if tx.status != "captured" and confirm_with_razorpay(db, tx, body.razorpay_payment_id):
        db.commit()
        return {"status": "captured", "message": "Payment confirmed."}
    db.refresh(tx)
    if tx.status == "captured":
        return {"status": "captured", "message": "Payment confirmed."}
    return {"status": tx.status, "message": "Payment received; activation completes when Razorpay confirms capture."}


@router.get("/payments")
def payments(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db), limit: int = Query(50, le=200), offset: int = 0):
    return paginate(
        db,
        select(PaymentTransaction).where(PaymentTransaction.tenant_id == ctx.tenant_id).order_by(PaymentTransaction.created_at.desc()),
        limit,
        offset,
        PaymentOut,
    )


@router.get("/invoices")
def invoices(ctx: TenantContext = Depends(require("billing:read")), db: Session = Depends(get_db), limit: int = Query(50, le=200), offset: int = 0):
    return paginate(db, select(Invoice).where(Invoice.tenant_id == ctx.tenant_id).order_by(Invoice.created_at.desc()), limit, offset, InvoiceOut)


@router.post("/cancel")
def cancel_subscription(ctx: TenantContext = Depends(require("billing:write")), db: Session = Depends(get_db)) -> dict:
    sub = db.scalar(select(Subscription).where(Subscription.tenant_id == ctx.tenant_id, Subscription.is_current.is_(True)))
    if sub is None or sub.status != "active":
        raise AppError("No active paid subscription", code="invalid_state", status_code=409)
    sub.cancel_at_period_end = True
    audit_ctx(db, ctx, "billing.cancel_requested", "subscription", sub.id)
    db.commit()
    return {"status": "cancels_at_period_end", "current_period_end": sub.current_period_end.isoformat()}


# ---- Razorpay webhook --------------------------------------------------------------------------------------------
ACTIVATED = ("captured", "partially_refunded", "refunded")


def activate_from_payment(db: Session, tx: PaymentTransaction, payment_id: str, amount: int) -> None:
    if tx.status in ACTIVATED:  # already activated (refunds keep it activated): a late event changes nothing
        return
    if amount != tx.amount_minor:
        raise AppError("Captured amount mismatch", code="amount_mismatch")
    plan = db.get(Plan, tx.plan_id) if tx.plan_id else None
    now = datetime.now(UTC)
    tx.status, tx.razorpay_payment_id, tx.captured_at = "captured", payment_id, now
    if tx.purpose == "credits":
        from app.credits.service import apply_entry

        credits = int(tx.meta.get("credits_minor", 0))
        apply_entry(db, tx.tenant_id, "topup", credits, f"payment:{tx.id}", f"Credits top-up (Razorpay {payment_id})", meta={"payment_id": payment_id})
        sub_total, tax = int(tx.meta.get("subtotal", credits)), int(tx.meta.get("tax", tx.amount_minor - credits))
        db.add(
            Invoice(
                tenant_id=tx.tenant_id,
                number=f"KOK-{now:%Y%m}-{tx.id.hex[:8].upper()}",
                payment_id=tx.id,
                period_start=now,
                period_end=now,
                subtotal_minor=sub_total,
                tax_minor=tax,
                total_minor=tx.amount_minor,
                currency=tx.currency,
                status="paid",
                line_items=[
                    {"description": f"Kokila call credits ({credits / 100:.2f})", "amount_minor": sub_total},
                    {"description": f"GST {get_settings().gst_rate_percent}%", "amount_minor": tax},
                ],
            )
        )
    elif plan:
        for old in db.scalars(select(Subscription).where(Subscription.tenant_id == tx.tenant_id, Subscription.is_current.is_(True))):
            old.is_current = False
            if old.status in ("trialing", "active"):
                old.status = "cancelled"
        db.flush()
        end = now + timedelta(days=30 * plan.interval_months)
        db.add(Subscription(tenant_id=tx.tenant_id, plan_id=plan.id, status="active", current_period_start=now, current_period_end=end, is_current=True))
        sub_total = int(tx.meta.get("subtotal", plan.price_minor))
        tax = int(tx.meta.get("tax", tx.amount_minor - sub_total))
        db.add(
            Invoice(
                tenant_id=tx.tenant_id,
                number=f"KOK-{now:%Y%m}-{tx.id.hex[:8].upper()}",
                payment_id=tx.id,
                period_start=now,
                period_end=end,
                subtotal_minor=sub_total,
                tax_minor=tax,
                total_minor=tx.amount_minor,
                currency=tx.currency,
                status="paid",
                line_items=[
                    {"description": f"{plan.name} subscription", "amount_minor": sub_total},
                    {"description": f"GST {get_settings().gst_rate_percent}%", "amount_minor": tax},
                ],
            )
        )
    audit(db, "billing.payment_captured", tenant_id=tx.tenant_id, actor_type="provider", resource_type="payment", resource_id=tx.id)
    db.flush()
    for refund_id, refund_amount in dict((tx.meta or {}).get("pending_refunds", {})).items():
        apply_refund(db, tx, refund_id, int(refund_amount))


PENDING = ("created", "client_verified")


def reconcile_payments(
    db: Session, *, now: datetime | None = None, grace_minutes: int = 5, expire_after_days: int = 3, max_orders: int = 5000, page_size: int = 200
) -> dict:
    """Settle payments whose webhook never arrived (browser closed, webhook down): ask Razorpay about each pending
    order. A captured payment of the right amount activates the purchase exactly as the webhook would; orders still
    unpaid after `expire_after_days` are marked expired. Safe to run repeatedly."""
    now = now or datetime.now(UTC)
    if not (get_settings().payments_configured or _client_factory):
        return {"skipped": "payments not configured"}
    client = razorpay_client()
    stats = {"checked": 0, "settled": 0, "expired": 0, "errors": 0}
    eligible = (
        select(PaymentTransaction.id, PaymentTransaction.created_at)
        .where(PaymentTransaction.status.in_(PENDING), PaymentTransaction.created_at < now - timedelta(minutes=grace_minutes))
        .order_by(PaymentTransaction.created_at, PaymentTransaction.id)
    )
    ids: list[uuid.UUID] = []
    cursor = None
    while len(ids) < max_orders:  # keyset pages, so old unpaid orders can't hide newer paid ones
        q = (
            eligible
            if cursor is None
            else eligible.where(
                (PaymentTransaction.created_at > cursor[1]) | ((PaymentTransaction.created_at == cursor[1]) & (PaymentTransaction.id > cursor[0]))
            )
        )
        page = db.execute(q.limit(page_size)).all()
        if not page:
            break
        ids += [r[0] for r in page]
        cursor = page[-1]
    for tx in (db.get(PaymentTransaction, i) for i in ids[:max_orders]):
        if tx is None:
            continue
        stats["checked"] += 1
        try:
            result = client.order.payments(tx.razorpay_order_id)
        except Exception:  # noqa: BLE001 - provider down: try again on the next run
            stats["errors"] += 1
            continue
        items = result.get("items", []) if isinstance(result, dict) else []
        paid = next((p for p in items if p.get("status") == "captured" and int(p.get("amount") or 0) == tx.amount_minor), None)
        locked = db.scalar(select(PaymentTransaction).where(PaymentTransaction.id == tx.id).with_for_update().execution_options(populate_existing=True))
        if locked is None or locked.status not in PENDING:
            db.commit()
            continue
        if paid:
            activate_from_payment(db, locked, paid["id"], int(paid["amount"]))
            audit(db, "billing.payment_reconciled", tenant_id=locked.tenant_id, actor_type="system", resource_type="payment", resource_id=locked.id)
            stats["settled"] += 1
        elif locked.created_at < now - timedelta(days=expire_after_days):
            locked.status = "expired"
            stats["expired"] += 1
        db.commit()
    return stats


def apply_refund(db: Session, tx: PaymentTransaction, refund_id: str, amount: int) -> None:
    """Record a Razorpay refund once. Credit top-ups lose the refunded share of their credits (the balance may go
    below zero if they were already spent, which blocks new calls until topped up). Plan refunds are recorded and
    audited; the plan itself is left for the Super Admin to cancel."""
    refunds = dict((tx.meta or {}).get("refunds", {}))
    if refund_id in refunds:
        return
    if tx.status in PENDING:
        # Webhooks can arrive out of order: keep the refund and apply it as soon as the capture is recorded.
        tx.meta = {**(tx.meta or {}), "pending_refunds": {**(tx.meta or {}).get("pending_refunds", {}), refund_id: int(amount)}}
        return
    if tx.status not in ("captured", "partially_refunded"):
        return
    refunds[refund_id] = int(amount)
    total = sum(refunds.values())
    pending = {k: v for k, v in (tx.meta or {}).get("pending_refunds", {}).items() if k != refund_id}
    tx.meta = {**(tx.meta or {}), "refunds": refunds, "pending_refunds": pending}
    tx.status = "refunded" if total >= tx.amount_minor else "partially_refunded"
    if tx.purpose == "credits" and tx.amount_minor:
        from app.credits.service import apply_entry

        credits = int(tx.meta.get("credits_minor", 0))
        reverse = round(credits * int(amount) / tx.amount_minor)
        if reverse:
            apply_entry(db, tx.tenant_id, "refund", -reverse, f"refund:{refund_id}", f"Refund {refund_id}: credits removed")
    invoice = db.scalar(select(Invoice).where(Invoice.payment_id == tx.id))
    if invoice is not None:
        invoice.status = tx.status
    audit(
        db,
        "billing.payment_refunded",
        tenant_id=tx.tenant_id,
        actor_type="provider",
        resource_type="payment",
        resource_id=tx.id,
        details={"refund_id": refund_id, "amount_minor": int(amount), "status": tx.status},
    )


def _razorpay_webhook(raw: bytes, signature: str | None, event_id: str | None) -> dict:
    s = get_settings()
    if not s.razorpay_webhook_secret:
        raise ServiceUnavailable("Razorpay webhook secret not configured")
    body = raw.decode("utf-8")
    if not signature:
        raise Unauthorized("Missing signature", code="invalid_signature")
    import razorpay

    try:
        razorpay.Utility(None).verify_webhook_signature(body, signature, s.razorpay_webhook_secret)
    except Exception:  # noqa: BLE001
        raise Unauthorized("Invalid signature", code="invalid_signature")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise AppError("Malformed JSON", code="malformed_payload")
    event = payload.get("event", "")
    payment = ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}
    refund = ((payload.get("payload") or {}).get("refund") or {}).get("entity") or {}
    dedupe = f"razorpay:{event_id or (payment.get('id') or refund.get('id', '')) + ':' + event}"
    with SessionLocal() as db:
        we = WebhookEvent(source="razorpay", dedupe_key=dedupe, event_type=event, payload=payload)
        db.add(we)
        try:
            db.commit()
        except IntegrityError:
            return {"status": "duplicate"}
        if payment.get("order_id"):
            tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == payment["order_id"]).with_for_update())
        elif refund.get("payment_id"):
            tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_payment_id == refund["payment_id"]).with_for_update())
        else:
            tx = None
        if tx is None:
            we.status, we.error = "ignored", "unknown order"
        elif event in ("payment.captured", "order.paid"):
            activate_from_payment(db, tx, payment["id"], int(payment.get("amount", 0)))
            we.tenant_id, we.status = tx.tenant_id, "processed"
        elif event == "payment.failed":
            if tx.status in PENDING:
                tx.status = "failed"
            we.tenant_id, we.status = tx.tenant_id, "processed"
        elif event == "refund.processed" and refund.get("id"):
            apply_refund(db, tx, refund["id"], int(refund.get("amount") or 0))
            we.tenant_id, we.status = tx.tenant_id, "processed"
        else:
            we.status = "ignored"
        we.processed_at = datetime.now(UTC)
        db.commit()
        return {"status": we.status}


@webhook_router.post("/razorpay")
async def razorpay_webhook(request: Request) -> dict:
    raw = await request.body()
    return await run_in_threadpool(_razorpay_webhook, raw, request.headers.get("x-razorpay-signature"), request.headers.get("x-razorpay-event-id"))
