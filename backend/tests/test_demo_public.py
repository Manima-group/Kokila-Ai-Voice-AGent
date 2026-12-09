"""Public test demo (DEMO_PUBLIC): locked-down shared account, per-person call allowance, shared credit pool."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import get_settings
from app.core.ratelimit import get_redis
from app.credits.service import apply_entry, charge_number_rentals
from app.telephony.models import PhoneNumber
from app.tenants.models import Tenant
from tests.conftest import grant_plan, make_published_agent, mock_provider, register

FROM = "+918041230000"


def _setup(client, db, balance_minor=10_000):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    t = db.get(Tenant, uuid.UUID(tid))
    t.billing_mode = "prepaid"
    db.commit()
    if balance_minor:
        apply_entry(db, t.id, "grant", balance_minor, f"grant-{uuid.uuid4().hex}", "Demo pool")
        db.commit()
    agent = make_published_agent(client, h)
    return h, tid, agent


@pytest.fixture
def public_demo(monkeypatch):
    s = get_settings()
    r = get_redis()
    for key in r.scan_iter("demo:*"):
        r.delete(key)

    def on():
        monkeypatch.setattr(s, "demo_mode", True)
        monkeypatch.setattr(s, "demo_public", True)

    return on


def _call(client, h, agent, to, device):
    return client.post(
        "/api/v1/calls/test",
        json={"agent_id": agent["id"], "from_number": FROM, "to_number": to},
        headers={**h, "X-Kokila-Device": device},
    )


def _balance(db, tid):
    db.expire_all()
    return db.get(Tenant, uuid.UUID(tid)).credit_balance_minor


def test_account_is_locked_down(client, db, public_demo):
    h, tid, agent = _setup(client, db)
    public_demo()
    blocked = [
        ("post", "/api/v1/auth/register", {"company_name": "X", "full_name": "X", "email": "x@example.com", "password": "Sup3rSecret99"}),
        ("post", "/api/v1/auth/password/forgot", {"email": "x@example.com"}),
        ("post", "/api/v1/auth/mfa/setup", {}),
        ("post", "/api/v1/billing/credits/topup", {"amount_minor": 50_000}),
        ("post", "/api/v1/users", {"email": "y@example.com", "full_name": "Y", "role": "VIEWER"}),
        ("patch", f"/api/v1/agents/{agent['id']}", {"name": "Hacked"}),
        ("patch", "/api/v1/tenants/current", {"name": "Hacked"}),
        ("get", "/api/v1/calls", None),
        ("get", "/api/v1/leads", None),
        ("get", "/api/v1/contacts", None),
        ("get", "/api/v1/developers/keys", None),
    ]
    for method, path, body in blocked:
        r = getattr(client, method)(path, headers=h, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (path, r.status_code, r.text)
        err = r.json()["error"]
        assert err["code"] == "demo_locked" and "business@manima.co.in" in err["message"] and "go live" in err["message"]
    # What a visitor needs still works.
    assert client.get("/api/v1/agents", headers=h).status_code == 200
    assert client.get("/api/v1/phone-numbers", headers=h).status_code == 200
    assert client.get("/api/v1/billing/credits", headers=h).status_code == 200
    assert client.get("/api/v1/notifications", headers=h).json() == {"unread": 0, "items": []}
    assert client.get("/api/v1/demo").json()["demo_public"] is True


def test_one_demo_call_per_person_and_two_per_network(client, db, public_demo):
    h, tid, agent = _setup(client, db)
    public_demo()
    assert _call(client, h, agent, "+919845011111", "device-aaaaaaaaaaaaaaaa").status_code == 200
    assert _balance(db, tid) == 10_000 - 500  # a whole 60-second call is taken from the pool when it is placed

    # Same phone from another browser, or same browser with another phone: this person's demo is done.
    for to, dev in (("+919845011111", "device-bbbbbbbbbbbbbbbb"), ("+919845022222", "device-aaaaaaaaaaaaaaaa")):
        r = _call(client, h, agent, to, dev)
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_person_done"
        assert "demo is complete" in r.json()["error"]["message"] and "+91 93912 67369" in r.json()["error"]["message"]

    # A second person on the same network gets their call; a third on that network waits for tomorrow.
    assert _call(client, h, agent, "+919845033333", "device-cccccccccccccccc").status_code == 200
    r = _call(client, h, agent, "+919845044444", "device-dddddddddddddddd")
    assert r.status_code == 429 and r.json()["error"]["code"] == "demo_network_done"
    assert len(mock_provider().placed) == 2


def test_shared_pool_runs_out_with_contact_message(client, db, public_demo):
    h, tid, agent = _setup(client, db, balance_minor=600)
    public_demo()
    assert _call(client, h, agent, "+919845011111", "device-aaaaaaaaaaaaaaaa").status_code == 200
    r = _call(client, h, agent, "+919845022222", "device-bbbbbbbbbbbbbbbb")
    assert r.status_code == 403 and r.json()["error"]["code"] == "demo_credits_exhausted"
    assert "demo credits are used up" in r.json()["error"]["message"] and "business@manima.co.in" in r.json()["error"]["message"]


def test_requires_browser_id_and_indian_number(client, db, public_demo):
    h, tid, agent = _setup(client, db)
    public_demo()
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "from_number": FROM, "to_number": "+919845011111"}, headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == "demo_device_missing"
    r = _call(client, h, agent, "+14155550100", "device-aaaaaaaaaaaaaaaa")
    assert r.status_code == 400 and r.json()["error"]["code"] == "demo_india_only"
    assert _balance(db, tid) == 10_000


def test_failed_call_gives_time_and_credits_back(client, db, public_demo):
    h, tid, agent = _setup(client, db)
    public_demo()
    mock_provider().fail_outbound = True
    assert _call(client, h, agent, "+919845011111", "device-aaaaaaaaaaaaaaaa").status_code == 502
    assert _balance(db, tid) == 10_000
    mock_provider().fail_outbound = False
    assert _call(client, h, agent, "+919845011111", "device-aaaaaaaaaaaaaaaa").status_code == 200


def test_allowance_endpoint(client, db, public_demo):
    h, tid, agent = _setup(client, db)
    public_demo()
    dev = {**h, "X-Kokila-Device": "device-aaaaaaaaaaaaaaaa"}
    a = client.get("/api/v1/calls/test/allowance", headers=dev).json()
    assert a["demo_public"] and a["seconds_left"] == 60 and a["pool_minor"] == 10_000 and a["pool_empty"] is False
    _call(client, h, agent, "+919845011111", "device-aaaaaaaaaaaaaaaa")
    assert client.get("/api/v1/calls/test/allowance", headers=dev).json()["seconds_left"] == 0


def test_demo_number_pays_no_rent(client, db, public_demo):
    h, tid, agent = _setup(client, db, balance_minor=0)
    n = PhoneNumber(
        tenant_id=uuid.UUID(tid),
        provider="mock",
        route_key="mock:platform",
        e164=FROM,
        status="active",
        monthly_fee_minor=64_900,
        rental_status="overdue",
        paid_until=datetime.now(UTC) - timedelta(days=1),
    )
    db.add(n)
    db.commit()
    public_demo()
    charge_number_rentals(db)
    db.expire_all()
    n = db.get(PhoneNumber, n.id)
    assert n.rental_status == "ok" and n.paid_until > datetime.now(UTC) and _balance(db, tid) == 0
