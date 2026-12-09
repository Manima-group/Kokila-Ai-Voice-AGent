"""Razorpay operations beyond the happy path: reconciling missed webhooks, refunds, production key checks."""

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.billing import router as billing_router
from app.billing.models import Invoice, PaymentTransaction
from app.credits.models import CreditLedgerEntry
from app.tenants.models import Tenant
from tests.conftest import register

WEBHOOK_SECRET = "test_webhook_secret"


class _Orders:
    def __init__(self, owner):
        self.owner = owner

    def create(self, data):
        oid = f"order_{uuid.uuid4().hex[:14]}"
        self.owner.orders[oid] = {"amount": data["amount"], "payments": []}
        return {"id": oid, "amount": data["amount"]}

    def payments(self, order_id):
        if self.owner.down:
            raise ConnectionError("razorpay down")
        return {"items": self.owner.orders[order_id]["payments"]}


class FakeRzp:
    orders: dict = {}
    down = False

    def __init__(self):
        self.order = _Orders(FakeRzp)


@pytest.fixture
def rzp():
    FakeRzp.orders, FakeRzp.down = {}, False
    billing_router.set_client_factory(FakeRzp)
    yield FakeRzp
    billing_router.set_client_factory(None)


def _topup(client, h, amount=1000):
    r = client.post("/api/v1/billing/credits/topup", json={"amount_minor": amount * 100}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _age(db, order_id, minutes):
    tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == order_id))
    tx.created_at = datetime.now(UTC) - timedelta(minutes=minutes)
    db.commit()
    return tx


def _balance(db, tid):
    db.expire_all()
    return db.get(Tenant, uuid.UUID(tid)).credit_balance_minor


def _webhook(client, body: dict, event_id: str):
    raw = json.dumps(body)
    sig = hmac.new(WEBHOOK_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return client.post("/api/v1/webhooks/razorpay", content=raw, headers={"x-razorpay-signature": sig, "x-razorpay-event-id": event_id})


def test_reconcile_settles_a_payment_whose_webhook_never_came(client, db, rzp):
    h, tid, _ = register(client)
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "prepaid"}, headers=h)
    order = _topup(client, h)
    start = _balance(db, tid)
    _age(db, order["order_id"], 2)
    rzp.orders[order["order_id"]]["payments"] = [{"id": "pay_RC1", "status": "captured", "amount": order["amount_minor"]}]
    assert billing_router.reconcile_payments(db)["settled"] == 0  # still inside the grace period
    _age(db, order["order_id"], 10)
    assert billing_router.reconcile_payments(db) == {"checked": 1, "settled": 1, "expired": 0, "errors": 0}
    assert _balance(db, tid) == start + 100000
    assert db.scalar(select(Invoice).where(Invoice.tenant_id == uuid.UUID(tid))) is not None
    # a late webhook for the same payment changes nothing
    late = {"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_RC1", "order_id": order["order_id"], "amount": order["amount_minor"]}}}}
    assert _webhook(client, late, "evt_late").json()["status"] == "processed"
    assert _balance(db, tid) == start + 100000
    assert billing_router.reconcile_payments(db)["checked"] == 0


def test_reconcile_ignores_wrong_amounts_expires_old_orders_and_survives_outages(client, db, rzp):
    h, _, _ = register(client)
    a, b = _topup(client, h), _topup(client, h, 2500)
    _age(db, a["order_id"], 10)
    rzp.orders[a["order_id"]]["payments"] = [{"id": "pay_X", "status": "captured", "amount": 100}]  # wrong amount
    rzp.down = True
    assert billing_router.reconcile_payments(db)["errors"] == 1
    rzp.down = False
    assert billing_router.reconcile_payments(db)["settled"] == 0
    _age(db, b["order_id"], 60 * 24 * 4)
    stats = billing_router.reconcile_payments(db)
    assert stats["expired"] == 1
    db.expire_all()
    assert db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == b["order_id"])).status == "expired"


def test_refund_reverses_credits_once(client, db, rzp):
    h, tid, _ = register(client)
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "prepaid"}, headers=h)
    order = _topup(client, h)  # Rs 1000 credits, Rs 1180 paid incl. GST
    start = _balance(db, tid)
    paid = {"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_RF1", "order_id": order["order_id"], "amount": order["amount_minor"]}}}}
    _webhook(client, paid, "evt_pay")
    assert _balance(db, tid) == start + 100000
    half = {"event": "refund.processed", "payload": {"refund": {"entity": {"id": "rfnd_1", "payment_id": "pay_RF1", "amount": order["amount_minor"] // 2}}}}
    assert _webhook(client, half, "evt_r1").json()["status"] == "processed"
    assert _webhook(client, half, "evt_r1").json()["status"] == "duplicate"
    assert _webhook(client, half, "evt_r1_resent").json()["status"] == "processed"  # same refund id under a new event id
    assert _balance(db, tid) == start + 50000
    tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == order["order_id"]))
    assert tx.status == "partially_refunded"
    rest = {
        "event": "refund.processed",
        "payload": {"refund": {"entity": {"id": "rfnd_2", "payment_id": "pay_RF1", "amount": order["amount_minor"] - order["amount_minor"] // 2}}},
    }
    _webhook(client, rest, "evt_r2")
    db.expire_all()
    assert _balance(db, tid) == start
    assert db.get(PaymentTransaction, tx.id).status == "refunded"
    assert db.scalar(select(Invoice).where(Invoice.payment_id == tx.id)).status == "refunded"
    entries = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.tenant_id == uuid.UUID(tid), CreditLedgerEntry.entry_type == "refund")).all()
    assert sorted(e.amount_minor for e in entries) == [-50000, -50000]


def _captured(order, pay_id):
    return {"event": "payment.captured", "payload": {"payment": {"entity": {"id": pay_id, "order_id": order["order_id"], "amount": order["amount_minor"]}}}}


def _refund(order, pay_id, refund_id, amount):
    return {
        "event": "refund.processed",
        "payload": {
            "refund": {"entity": {"id": refund_id, "payment_id": pay_id, "amount": amount}},
            "payment": {"entity": {"id": pay_id, "order_id": order["order_id"], "amount": order["amount_minor"]}},
        },
    }


def test_refund_that_arrives_before_the_capture_is_applied_on_capture(client, db, rzp):
    h, tid, _ = register(client)
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "prepaid"}, headers=h)
    order = _topup(client, h)
    start = _balance(db, tid)
    assert _webhook(client, _refund(order, "pay_EARLY", "rfnd_early", order["amount_minor"] // 2), "evt_early").json()["status"] == "processed"
    assert _balance(db, tid) == start  # nothing to reverse yet
    _webhook(client, _captured(order, "pay_EARLY"), "evt_cap")
    assert _balance(db, tid) == start + 50000  # full credits added, refunded half removed
    tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == order["order_id"]))
    assert tx.status == "partially_refunded" and tx.meta["pending_refunds"] == {}


def test_late_capture_events_after_a_refund_change_nothing(client, db, rzp):
    h, tid, _ = register(client)
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "prepaid"}, headers=h)
    order = _topup(client, h)
    _webhook(client, _captured(order, "pay_LATE"), "evt_c1")
    _webhook(client, _refund(order, "pay_LATE", "rfnd_all", order["amount_minor"]), "evt_r")
    after_refund = _balance(db, tid)
    late = _webhook(client, {**_captured(order, "pay_LATE"), "event": "order.paid"}, "evt_c2")
    assert late.status_code == 200 and late.json()["status"] == "processed"
    assert _balance(db, tid) == after_refund
    tx = db.scalar(select(PaymentTransaction).where(PaymentTransaction.razorpay_order_id == order["order_id"]))
    assert tx.status == "refunded" and len(db.scalars(select(Invoice).where(Invoice.payment_id == tx.id)).all()) == 1


def test_reconcile_reaches_paid_orders_behind_many_unpaid_ones(client, db, rzp):
    h, tid, _ = register(client)
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "prepaid"}, headers=h)
    orders = [_topup(client, h, 500 + i) for i in range(5)]
    for i, o in enumerate(orders):
        _age(db, o["order_id"], 60 - i)  # oldest first; the paid one is the newest
    paid = orders[-1]
    rzp.orders[paid["order_id"]]["payments"] = [{"id": "pay_DEEP", "status": "captured", "amount": paid["amount_minor"]}]
    start = _balance(db, tid)
    stats = billing_router.reconcile_payments(db, page_size=2)
    assert stats["checked"] == 5 and stats["settled"] == 1
    assert _balance(db, tid) == start + 50400


def test_production_requires_live_razorpay_keys():
    from app.core.config import Settings

    base = dict(
        environment="production",
        jwt_secret="x" * 40,
        encryption_key=Fernet.generate_key().decode(),
        voice_provider="retell",
        retell_api_key="key_x",
        cookie_secure=True,
        smtp_host="smtp.example.com",
        smtp_from="no-reply@manima.co.in",
    )
    with pytest.raises(ValueError, match="RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET"):
        Settings(**base, razorpay_key_id="", razorpay_key_secret="", razorpay_webhook_secret="")
    with pytest.raises(ValueError, match="live key"):
        Settings(**base, razorpay_key_id="rzp_test_placeholder", razorpay_key_secret="s", razorpay_webhook_secret="w")
    assert Settings(**base, razorpay_key_id="rzp_live_placeholder", razorpay_key_secret="s", razorpay_webhook_secret="w").payments_configured
