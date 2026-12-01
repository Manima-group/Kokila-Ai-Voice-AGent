"""Instant leads: keyed intake, consent capture, idempotency, never-call-twice, dispatch, Meta Lead Ads."""

import hashlib
import hmac
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.campaigns.models import Campaign, CampaignContact
from app.campaigns.service import dispatch_campaign
from app.contacts.models import ContactConsent, Lead
from app.leadsources.models import LeadIntake, LeadSource
from app.leadsources.service import LeadPayload, ingest
from app.telephony.models import Call
from tests.conftest import grant_plan, make_published_agent, mock_provider, post_signed, register
from tests.test_campaigns import IN_HOURS, NIGHT

CONSENT = "I agree to receive a call from Acme Realty about my enquiry."


@pytest.fixture
def triggered(monkeypatch):
    calls: list[uuid.UUID] = []
    monkeypatch.setattr("app.leadsources.router.trigger_dispatch", lambda cid: calls.append(cid))
    return calls


def _tenant(client, db, outbound=True):
    h, tid, _ = register(client)
    grant_plan(db, tid, outbound=outbound)
    agent = make_published_agent(client, h)
    num = client.post("/api/v1/phone-numbers", json={"e164": "+918041230001", "outbound_enabled": True, "number_type": "service"}, headers=h).json()
    return h, tid, agent, num


def _source(client, h, agent, num, **kw):
    body = {
        "name": "Website form",
        "kind": "website_form",
        "purpose": "sales",
        "consent_text": CONSENT,
        "agent_id": agent["id"],
        "from_phone_number_id": num["id"],
        **kw,
    }
    r = client.post("/api/v1/lead-sources", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def _post(client, key, body, **headers):
    return client.post("/api/v1/intake/leads", json=body, headers={"X-Kokila-Key": key, **headers})


def test_source_creation_shows_key_once_and_starts_instant_queue(client, db):
    h, _, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    assert src["intake_key"].startswith("kkl_") and src["key_prefix"] == src["intake_key"][:12]
    assert src["campaign_status"] == "running"
    listed = client.get("/api/v1/lead-sources", headers=h).json()
    assert "intake_key" not in listed[0]
    stored = db.get(LeadSource, uuid.UUID(src["id"]))
    assert stored.key_hash == hashlib.sha256(src["intake_key"].encode()).hexdigest()
    camp = db.get(Campaign, uuid.UUID(src["campaign_id"]))
    assert camp.kind == "instant" and camp.days_of_week == [0, 1, 2, 3, 4, 5, 6]
    # Instant calling without an agent is rejected
    r = client.post("/api/v1/lead-sources", json={"name": "No agent", "consent_text": CONSENT}, headers=h)
    assert r.status_code == 422


def test_intake_auth_and_key_rotation(client, db, triggered):
    h, _, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    lead = {"phone": "9845012345", "consent": True}
    assert client.post("/api/v1/intake/leads", json=lead).status_code == 401
    assert _post(client, "kkl_wrong", lead).status_code == 401
    rotated = client.post(f"/api/v1/lead-sources/{src['id']}/rotate-key", headers=h).json()["intake_key"]
    assert _post(client, src["intake_key"], lead).status_code == 401
    r = client.post("/api/v1/intake/leads", json=lead, headers={"Authorization": f"Bearer {rotated}"})
    assert r.status_code == 202, r.text
    client.patch(f"/api/v1/lead-sources/{src['id']}", json={"status": "disabled"}, headers=h)
    assert _post(client, rotated, {**lead, "phone": "9845012346"}).status_code == 401


def test_enquiry_with_consent_is_called(client, db, triggered):
    h, tid, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    r = _post(client, src["intake_key"], {"phone": "98450 11111", "name": "Priya", "consent": True, "external_id": "form-1", "fields": {"budget": "80L"}})
    assert r.status_code == 202, r.text
    out = r.json()
    assert out["status"] == "queued" and out["call"] in ("queued_now", "scheduled_next_window")
    assert triggered == ([uuid.UUID(src["campaign_id"])] if out["call"] == "queued_now" else [])
    consent = db.scalar(select(ContactConsent).where(ContactConsent.tenant_id == uuid.UUID(tid)))
    assert consent.purpose == "sales" and consent.source == "lead_form:website_form"
    assert json.loads(consent.evidence)["consent_text"] == CONSENT
    lead = db.scalar(select(Lead).where(Lead.tenant_id == uuid.UUID(tid)))
    assert lead.source == "instant_lead" and lead.qualification["budget"] == "80L"
    # The worker dials it (deterministic clock)
    camp = db.get(Campaign, uuid.UUID(src["campaign_id"]))
    assert dispatch_campaign(db, camp, now=IN_HOURS)["dispatched"] == 1
    placed = mock_provider().placed[-1]
    assert placed.to_number == "+919845011111" and placed.dynamic_variables["customer_name"] == "Priya"
    listed = client.get(f"/api/v1/lead-sources/{src['id']}/intakes", headers=h).json()["items"][0]
    assert listed["status"] == "queued" and listed["call_status"] == "in_progress" and listed["call_attempts"] == 1


def test_idempotency_and_never_call_twice(client, db, triggered):
    h, _, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    first = _post(client, src["intake_key"], {"phone": "9845022222", "consent": True, "external_id": "fb-77"}).json()
    again = _post(client, src["intake_key"], {"phone": "9845022222", "consent": True, "external_id": "fb-77"}).json()
    assert again["status"] == "duplicate" and again["intake_id"] == first["intake_id"]
    # Same number, new enquiry id: recorded, but not queued again
    second = _post(client, src["intake_key"], {"phone": "9845022222", "consent": True, "external_id": "fb-78"}).json()
    assert second["status"] == "duplicate" and second["reason"] == "already_queued_or_called"
    # No id at all: the same number on the same day is one enquiry
    a = _post(client, src["intake_key"], {"phone": "9845033333", "consent": True}).json()
    b = _post(client, src["intake_key"], {"phone": "9845033333", "consent": True}).json()
    assert a["status"] == "queued" and b["status"] == "duplicate"
    # Idempotency-Key header is honoured too
    c1 = _post(client, src["intake_key"], {"phone": "9845044444", "consent": True}, **{"Idempotency-Key": "k-1"}).json()
    c2 = _post(client, src["intake_key"], {"phone": "9845055555", "consent": True}, **{"Idempotency-Key": "k-1"}).json()
    assert c2["status"] == "duplicate" and c2["intake_id"] == c1["intake_id"]


def test_no_consent_suppressed_and_invalid_are_never_called(client, db, triggered):
    h, tid, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    client.post("/api/v1/suppression", json={"phone": "9845066666", "reason": "dnd"}, headers=h)
    assert _post(client, src["intake_key"], {"phone": "9845077777"}).json()["status"] == "no_consent"
    assert _post(client, src["intake_key"], {"phone": "9845066666", "consent": True}).json()["status"] == "suppressed"
    assert _post(client, src["intake_key"], {"phone": "12345678", "consent": True}).json()["status"] == "invalid"
    assert triggered == []
    camp = db.get(Campaign, uuid.UUID(src["campaign_id"]))
    assert dispatch_campaign(db, camp, now=IN_HOURS)["dispatched"] == 0
    assert mock_provider().placed == []
    intakes = client.get(f"/api/v1/lead-sources/{src['id']}/intakes", headers=h).json()["items"]
    assert {i["status"] for i in intakes} == {"no_consent", "suppressed", "invalid"}


def test_after_hours_enquiry_waits_for_window_and_queue_stays_open(client, db):
    h, tid, agent, num = _tenant(client, db)
    src_out = _source(client, h, agent, num)
    src = db.get(LeadSource, uuid.UUID(src_out["id"]))
    res = ingest(db, src, LeadPayload(phone="9845088888", consent=True, external_id="late-1"), now=NIGHT)
    assert res == {**res, "status": "queued", "call": "scheduled_next_window", "reason": "outside_legal_hours_0900_2100_ist"}
    camp = db.get(Campaign, src.campaign_id)
    assert dispatch_campaign(db, camp, now=NIGHT)["dispatched"] == 0
    next_morning = IN_HOURS + timedelta(days=1)  # 11:00 IST the day after the 22:30 enquiry
    assert dispatch_campaign(db, camp, now=next_morning)["dispatched"] == 1
    call = db.scalar(select(Call).where(Call.campaign_id == camp.id))
    payload = {
        "event": "call_ended",
        "call": {
            "call_id": call.provider_call_id,
            "direction": "outbound",
            "from_number": call.from_number,
            "to_number": call.to_number,
            "disconnection_reason": "user_hangup",
        },
    }
    post_signed(client, "/api/v1/webhooks/mock", payload)
    post_signed(
        client,
        "/api/v1/webhooks/mock",
        {"event": "call_analyzed", "call": {**payload["call"], "call_analysis": {"custom_analysis_data": {"outcome": "interested"}}}},
    )
    db.expire_all()
    assert db.get(Campaign, camp.id).status == "running"  # instant queues never auto-complete
    cc = db.scalar(select(CampaignContact).where(CampaignContact.campaign_id == camp.id))
    assert cc.status == "completed" and cc.last_outcome == "interested"


def test_isolation_and_capability_gate(client, db):
    h, _, agent, num = _tenant(client, db)
    src = _source(client, h, agent, num)
    other_h, other_tid, _ = register(client, "Other Co")
    grant_plan(db, other_tid, code="other_plan")
    assert client.get(f"/api/v1/lead-sources/{src['id']}/intakes", headers=other_h).status_code == 404
    assert client.post(f"/api/v1/lead-sources/{src['id']}/rotate-key", headers=other_h).status_code == 404
    third_h, third_tid, _ = register(client, "No Outbound Co")
    grant_plan(db, third_tid, outbound=False, code="no_outbound")
    assert client.get("/api/v1/lead-sources", headers=third_h).status_code == 403


def _meta_source(client, h, agent, num, **kw):
    return _source(client, h, agent, num, name="Meta ads", kind="meta_lead_ads", meta_page_id="1122", meta_app_secret="app-secret-123", **kw)


def _meta_post(client, src_id, body: dict, secret="app-secret-123"):
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(f"/api/v1/webhooks/meta/{src_id}", content=raw, headers={"x-hub-signature-256": sig, "content-type": "application/json"})


def _leadgen(leadgen_id="L1", page="1122"):
    return {"object": "page", "entry": [{"id": page, "changes": [{"field": "leadgen", "value": {"leadgen_id": leadgen_id, "page_id": page, "form_id": "F9"}}]}]}


def test_meta_verification_and_signature(client, db):
    h, _, agent, num = _tenant(client, db)
    src = _meta_source(client, h, agent, num)
    token = src["meta"]["verify_token"]
    assert src["meta"]["app_secret_set"] and not src["meta"]["page_access_token_set"]
    ok = client.get(f"/api/v1/webhooks/meta/{src['id']}", params={"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": "12345"})
    assert ok.status_code == 200 and ok.text == "12345"
    bad = client.get(f"/api/v1/webhooks/meta/{src['id']}", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"})
    assert bad.status_code == 401
    assert _meta_post(client, src["id"], _leadgen(), secret="wrong").status_code == 401
    # Valid signature but no page token yet: kept for later, nobody called
    r = _meta_post(client, src["id"], _leadgen())
    assert r.status_code == 200 and r.json()["statuses"] == ["pending_fetch"]
    # Other pages are ignored
    assert _meta_post(client, src["id"], _leadgen("L2", page="999")).json()["received"] == 0


def test_meta_lead_fetched_and_queued(client, db, triggered, monkeypatch):
    h, tid, agent, num = _tenant(client, db)
    src = _meta_source(client, h, agent, num, meta_page_access_token="page-token")
    seen = {}

    def fake_graph(url, params):
        seen["url"], seen["token"] = url, params["access_token"]
        return {
            "field_data": [
                {"name": "full_name", "values": ["Ravi Kumar"]},
                {"name": "phone_number", "values": ["+919845099999"]},
                {"name": "city", "values": ["Pune"]},
            ]
        }

    monkeypatch.setattr("app.leadsources.service.graph_get", fake_graph)
    r = _meta_post(client, src["id"], _leadgen("L77"))
    assert r.status_code == 200 and r.json()["statuses"] == ["queued"]
    assert seen["url"].endswith("/L77") and seen["token"] == "page-token"
    intake = db.scalar(select(LeadIntake).where(LeadIntake.source_id == uuid.UUID(src["id"])))
    assert intake.external_id == "meta:L77" and intake.name == "Ravi Kumar" and intake.fields["city"] == "Pune"
    # Redelivery of the same leadgen is idempotent
    assert _meta_post(client, src["id"], _leadgen("L77")).json()["statuses"] == ["duplicate"]
    # Secrets are encrypted at rest
    stored = db.get(LeadSource, uuid.UUID(src["id"]))
    assert "page-token" not in (stored.encrypted_secret or "") and "app-secret-123" not in json.dumps(stored.config)
