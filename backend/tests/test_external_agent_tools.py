"""Public agent-tool endpoints used by external voice agents (e.g. a Sarvam hosted agent's API tool)."""

from sqlalchemy import select

from app.appointments.models import Appointment
from app.contacts.models import Contact, Lead, LeadActivity, SuppressionEntry
from tests.conftest import register
from tests.test_appointments_billing import _calendar, next_weekday_at

T = "/api/v1/public/tools"


def _auth(client, h, scopes=None):
    r = client.post("/api/v1/developers/keys", json={"name": "Sarvam", **({"scopes": scopes} if scopes else {})}, headers=h)
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['secret']}"}


def test_capture_lead_lands_in_the_key_owners_workspace(client, db):
    h, tid, _ = register(client)
    auth = _auth(client, h)
    body = {"phone": "+91 98450 11111", "interaction_id": "conv-1", "source": "sarvam_agent", "name": "Ravi", "interest": "2BHK", "budget": "80L"}
    r = client.post(f"{T}/capture_lead", json=body, headers=auth)
    assert r.status_code == 200 and r.json()["status"] == "saved", r.text
    lead = db.scalar(select(Lead).where(Lead.id == r.json()["lead_id"]))
    contact = db.get(Contact, lead.contact_id)
    assert str(lead.tenant_id) == tid and lead.source == "sarvam_agent" and lead.qualification == {"interest": "2BHK", "budget": "80L"}
    assert contact.phone_e164 == "+919845011111" and contact.name == "Ravi"
    note = db.scalar(select(LeadActivity).where(LeadActivity.lead_id == lead.id))
    assert note.call_id is None and "conv-1" in note.body
    # A second capture for the same caller updates the same lead.
    again = client.post(f"{T}/capture_lead", json={"phone": "9845011111", "timeline": "March"}, headers=auth).json()
    assert again["lead_id"] == str(lead.id)
    db.expire_all()
    assert db.get(Lead, lead.id).qualification["timeline"] == "March"
    # It shows up in the workspace's lead list, and not in another workspace's.
    assert any(x["id"] == str(lead.id) for x in client.get("/api/v1/leads", headers=h).json()["items"])
    h2, _, _ = register(client, company="Other Co")
    assert all(x["id"] != str(lead.id) for x in client.get("/api/v1/leads", headers=h2).json()["items"])


def test_auth_scope_unknown_tool_and_bad_phone(client):
    h, _, _ = register(client)
    body = {"phone": "9845011111", "name": "Ravi"}
    assert client.post(f"{T}/capture_lead", json=body).status_code == 401
    assert client.post(f"{T}/capture_lead", json=body, headers={"Authorization": "Bearer kk_live_nope"}).status_code == 401
    read_only = _auth(client, h, scopes=["leads:read"])
    r = client.post(f"{T}/capture_lead", json=body, headers=read_only)
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope"
    auth = _auth(client, h)
    assert client.post(f"{T}/delete_everything", json=body, headers=auth).json()["error"]["code"] == "unknown_tool"
    r = client.post(f"{T}/capture_lead", json={"phone": "hello123"}, headers=auth)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_phone"


def test_availability_and_idempotent_booking(client, db):
    h, _, _ = register(client)
    auth = _auth(client, h)
    start = next_weekday_at(11)
    r = client.post(f"{T}/check_availability", json={"phone": "9845011111", "date": start.date().isoformat()}, headers=auth).json()
    assert r["status"] == "unavailable", r  # no calendar connected yet
    _calendar(client, h)
    r = client.post(f"{T}/check_availability", json={"phone": "9845011111", "date": start.date().isoformat()}, headers=auth).json()
    assert r["status"] == "ok" and start.isoformat() in r["slots"]
    book = {"phone": "9845011111", "interaction_id": "conv-7", "start": start.isoformat(), "name": "Ravi", "purpose": "Site visit"}
    first = client.post(f"{T}/book_appointment", json=book, headers=auth).json()
    second = client.post(f"{T}/book_appointment", json=book, headers=auth).json()  # platform retry
    assert first["status"] == "confirmed" and second["appointment_id"] == first["appointment_id"]
    assert len(db.scalars(select(Appointment)).all()) == 1
    other = client.post(f"{T}/book_appointment", json={**book, "phone": "9845022222", "interaction_id": "conv-8"}, headers=auth).json()
    assert other["status"] == "not_booked"


def test_opt_out_suppresses_unknown_number_and_handoff_creates_task(client, db):
    h, tid, _ = register(client)
    auth = _auth(client, h)
    r = client.post(f"{T}/record_opt_out", json={"phone": "9845033333", "source": "sarvam_agent"}, headers=auth).json()
    assert r["status"] == "opted_out"
    sup = db.scalar(select(SuppressionEntry).where(SuppressionEntry.phone_e164 == "+919845033333"))
    assert sup is not None and str(sup.tenant_id) == tid
    r = client.post(f"{T}/request_human_transfer", json={"phone": "9845044444", "reason": "wants pricing"}, headers=auth).json()
    assert r["status"] == "requested"
    task = db.scalar(select(LeadActivity).where(LeadActivity.kind == "task"))
    assert task is not None and "wants pricing" in task.body and task.due_at is not None
