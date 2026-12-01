"""Prepaid credit wallet: rates, 30-second blocks, free unanswered calls, gating, top-ups, statement, rentals."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.credits.models import CreditLedgerEntry
from app.credits.service import DEFAULT_RATES, apply_entry, call_cost_minor, charge_call, charge_number_rentals
from app.telephony.models import Call, PhoneNumber
from app.tenants.models import Tenant
from tests.conftest import grant_plan, make_published_agent, register


def _prepaid(client, db, balance_minor=0):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    t = db.get(Tenant, uuid.UUID(tid))
    t.billing_mode = "prepaid"
    db.commit()
    if balance_minor:
        apply_entry(db, t.id, "grant", balance_minor, "test-grant", "Test credits")
        db.commit()
    return h, tid


def _call(db, tid, agent_id, *, status="completed", outcome="interested", seconds=40, mock=False, direction="outbound"):
    c = Call(
        tenant_id=uuid.UUID(tid),
        provider="mock",
        provider_call_id=f"c-{uuid.uuid4().hex[:10]}",
        direction=direction,
        agent_id=uuid.UUID(agent_id) if agent_id else None,
        from_number="+918041230000",
        to_number="+919845011111",
        status=status,
        outcome=outcome,
        duration_seconds=seconds,
        is_mock=mock,
        extracted={},
    )
    db.add(c)
    db.flush()
    return c


def test_cost_rules():
    r = dict(DEFAULT_RATES)
    assert call_cost_minor(r, connected=True, duration_seconds=29, voice_tier="standard") == (250, 1)  # half a minute
    assert call_cost_minor(r, connected=True, duration_seconds=40, voice_tier="standard") == (500, 2)  # 40 s = one minute
    assert call_cost_minor(r, connected=True, duration_seconds=61, voice_tier="premium") == (1020, 3)
    assert call_cost_minor(r, connected=False, duration_seconds=50, voice_tier="premium") == (0, 0)
    assert call_cost_minor(r, connected=True, duration_seconds=0, voice_tier="standard") == (0, 0)


def test_calls_are_charged_once_and_unanswered_free(client, db):
    h, tid = _prepaid(client, db, balance_minor=10_000)
    agent = make_published_agent(client, h)
    db.expire_all()
    answered = _call(db, tid, agent["id"], seconds=40)
    assert charge_call(db, answered).amount_minor == -500
    assert charge_call(db, answered).amount_minor == -500  # idempotent: same ledger row
    assert charge_call(db, _call(db, tid, agent["id"], status="failed", outcome="no_answer", seconds=0)) is None
    assert charge_call(db, _call(db, tid, agent["id"], outcome="busy", seconds=5)) is None
    assert charge_call(db, _call(db, tid, agent["id"], mock=True)) is None  # mock calls never charged
    inbound = _call(db, tid, agent["id"], direction="inbound", seconds=95)  # inbound uses credits too
    assert charge_call(db, inbound).amount_minor == -1000
    db.commit()
    t = db.get(Tenant, uuid.UUID(tid))
    assert t.credit_balance_minor == 10_000 - 500 - 1000
    assert db.scalar(select(CreditLedgerEntry).where(CreditLedgerEntry.call_id == answered.id)).balance_after_minor == 9_500


def test_premium_voice_rate(client, db):
    h, tid = _prepaid(client, db, balance_minor=10_000)
    agent = make_published_agent(client, h)
    r = client.patch(f"/api/v1/agents/{agent['id']}", json={"voice_tier": "premium"}, headers=h)
    assert r.status_code == 200 and r.json()["voice_tier"] == "premium"
    db.expire_all()
    assert charge_call(db, _call(db, tid, agent["id"], seconds=60)).amount_minor == -680


def test_plan_tenants_are_not_charged(client, db):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    agent = make_published_agent(client, h)
    db.expire_all()
    assert charge_call(db, _call(db, tid, agent["id"])) is None


def test_zero_balance_blocks_new_calls(client, db):
    h, tid = _prepaid(client, db, balance_minor=0)
    agent = make_published_agent(client, h)
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "from_number": "+918041230000", "to_number": "+919845011111"}, headers=h)
    assert r.status_code == 402 and r.json()["error"]["code"] == "insufficient_credits"
    client.post("/api/v1/billing/credits/mode", json={"billing_mode": "plan"}, headers=h)
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "from_number": "+918041230000", "to_number": "+919845011111"}, headers=h)
    assert r.status_code == 200


def test_summary_statement_and_spending(client, db):
    h, tid = _prepaid(client, db, balance_minor=5_000)
    agent = make_published_agent(client, h, name="Admissions caller")
    db.expire_all()
    charge_call(db, _call(db, tid, agent["id"], seconds=40))
    charge_call(db, _call(db, tid, agent["id"], seconds=120))
    db.commit()
    s = client.get("/api/v1/billing/credits", headers=h).json()
    assert s["billing_mode"] == "prepaid" and s["balance_minor"] == 5_000 - 500 - 1000
    assert s["low_balance"] is True and s["spent_24h_minor"] == 1500 and s["calls_30d"] == {"count": 2, "spent_minor": 1500}
    assert s["last_topup"]["amount_minor"] == 5_000 and s["minutes_left"]["standard"] == 7.0
    st = client.get("/api/v1/billing/credits/statement", headers=h).json()
    assert st["total"] == 3 and st["items"][0]["entry_type"] == "call"
    csv_text = client.get("/api/v1/billing/credits/statement.csv", headers=h).text
    assert csv_text.splitlines()[0].startswith("date,type,description") and len(csv_text.splitlines()) == 4
    sp = client.get("/api/v1/billing/credits/spending", headers=h).json()
    assert sp["spent_minor"] == 1500 and sp["calls"] == 2 and sp["minutes"] == 3.0
    assert sp["agents"][0]["agent_name"] == "Admissions caller" and sp["agents"][0]["share"] == 1.0


def test_topup_is_credited_only_by_signed_webhook(client, db, monkeypatch):
    h, tid = _prepaid(client, db)

    class FakeOrders:
        def create(self, data):
            assert data["amount"] == 59_000 and data["notes"]["purpose"] == "credits"  # Rs 500 + 18% GST
            return {"id": "order_credit_1"}

    class FakeClient:
        order = FakeOrders()

    monkeypatch.setattr("app.billing.router.razorpay_client", lambda: FakeClient())
    assert client.post("/api/v1/billing/credits/topup", json={"amount_minor": 5_000}, headers=h).status_code == 422  # below minimum
    r = client.post("/api/v1/billing/credits/topup", json={"amount_minor": 50_000}, headers=h)
    assert r.status_code == 200 and r.json()["credits_minor"] == 50_000 and r.json()["tax_minor"] == 9_000
    assert client.get("/api/v1/billing/credits", headers=h).json()["balance_minor"] == 0

    import razorpay

    from app.core.config import get_settings

    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_C1", "order_id": "order_credit_1", "amount": 59_000}}}})
    sig = hmac_sig(body, get_settings().razorpay_webhook_secret)
    assert razorpay.Utility(None).verify_webhook_signature(body, sig, get_settings().razorpay_webhook_secret) is not False
    for _ in range(2):  # redelivery is idempotent
        client.post("/api/v1/webhooks/razorpay", content=body, headers={"x-razorpay-signature": sig, "content-type": "application/json"})
    s = client.get("/api/v1/billing/credits", headers=h).json()
    assert s["balance_minor"] == 50_000 and s["last_topup"]["amount_minor"] == 50_000
    inv = client.get("/api/v1/billing/invoices", headers=h).json()["items"][0]
    assert inv["total_minor"] == 59_000 and inv["tax_minor"] == 9_000


def hmac_sig(body: str, secret: str) -> str:
    import hashlib
    import hmac

    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def test_number_rental_charges_and_overdue(client, db):
    h, tid = _prepaid(client, db, balance_minor=70_000)
    num = client.post("/api/v1/phone-numbers", json={"e164": "+918041230000", "outbound_enabled": True}, headers=h).json()
    db.expire_all()
    n = db.get(PhoneNumber, uuid.UUID(num["id"]))
    n.monthly_fee_minor = 64_900
    db.commit()
    assert charge_number_rentals(db)["charged"] == 1
    db.refresh(n)
    assert n.paid_until and n.paid_until > datetime.now(UTC) + timedelta(days=29)
    assert charge_number_rentals(db)["charged"] == 0  # not due again yet
    n.paid_until = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    assert charge_number_rentals(db)["overdue"] == 1  # 5,100 left < 64,900
    db.refresh(n)
    assert n.rental_status == "overdue"


def test_superadmin_rates_and_grants(client, db):
    from app.tenants.models import User

    h, tid = _prepaid(client, db)
    root_h, _, root_email = register(client, "Manima Root")
    db.scalar(select(User).where(User.email == root_email)).is_superadmin = True
    db.commit()
    assert client.put("/api/v1/admin/credit-rates", json={"standard_per_min_minor": 450}, headers=h).status_code == 403
    r = client.put("/api/v1/admin/credit-rates", json={"standard_per_min_minor": 450}, headers=root_h)
    assert r.status_code == 200 and r.json()["rates"]["standard_per_min_minor"] == 450
    r = client.post(f"/api/v1/admin/tenants/{tid}/credits", json={"amount_minor": 5_000, "reason": "Welcome credits"}, headers=root_h)
    assert r.json()["balance_minor"] == 5_000
    assert client.get("/api/v1/billing/credits", headers=h).json()["rates"]["standard_per_min_minor"] == 450


@pytest.mark.parametrize("bad", [{"billing_mode": "free"}, {}])
def test_mode_validation(client, db, bad):
    h, _ = _prepaid(client, db)
    assert client.post("/api/v1/billing/credits/mode", json=bad, headers=h).status_code == 422
