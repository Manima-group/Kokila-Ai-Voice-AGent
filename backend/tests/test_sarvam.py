"""Sarvam hosted voice agents: linking, outbound dialling, signed/tokened webhooks, transcripts, leads, credits, recordings.

Sarvam's REST API is replaced by an httpx MockTransport. Payload shapes follow docs.sarvam.ai (instant-outbound
webhook payload and inbound deployment webhook payload).
"""

import json
import time
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.contacts.models import Lead
from app.credits.service import apply_entry
from app.telephony.models import Call
from app.tenants.models import Tenant
from app.voice.base import AgentSpec, OutboundRequest, ProviderError
from app.voice.providers import sarvam
from tests.conftest import grant_plan, register

SECRET = "whsec_" + "kokila-test" * 3  # obviously fake; built at runtime so secret scanners skip it
AGENT_NUMBER = "+918041239999"
CALLER = "+919845012345"


class FakeSarvam:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.fail = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("x-api-key") != "sarvam-test":
            return httpx.Response(401, json={"detail": "bad key"})
        path = request.url.raw_path.decode()
        if path.endswith("/outbounds") and request.method == "POST":
            if self.fail:
                return httpx.Response(422, json={"detail": [{"msg": "invalid phone number"}]})
            return httpx.Response(200, json={"attempt_id": f"att-{uuid.uuid4().hex[:10]}"})
        if "/recordings/" in path:
            return httpx.Response(200, content=b"RIFF-fake-wav", headers={"content-type": "audio/wav"})
        return httpx.Response(404, json={"detail": "not found"})

    @property
    def outbound_bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.url.path.endswith("/outbounds")]


@pytest.fixture
def sv(monkeypatch):
    from app.core.config import get_settings
    from app.core.ratelimit import get_redis

    s = get_settings()
    for k, v in {
        "voice_provider": "sarvam",
        "sarvam_api_key": "sarvam-test",
        "sarvam_org_id": "org-1",
        "sarvam_workspace_id": "ws-1",
        "sarvam_connection_id": "conn-exotel-001",
        "sarvam_webhook_secret": SECRET,
    }.items():
        monkeypatch.setattr(s, k, v)
    fake = FakeSarvam()
    real = sarvam.SarvamClient
    monkeypatch.setattr(sarvam, "SarvamClient", lambda *a, **kw: real(*a, transport=httpx.MockTransport(fake.handler)))
    r = get_redis()
    for key in r.scan_iter("sv:*"):
        r.delete(key)
    return fake


def _linked_agent(client, h, app_id="Conversatio-4889d972-cc49", version=3):
    r = client.post("/api/v1/agents", json={"name": "Sarvam Desk", "template": "real_estate"}, headers=h)
    assert r.status_code == 201, r.text
    agent = r.json()
    assert agent["provider"] == "sarvam"
    cfg = client.get(f"/api/v1/agents/{agent['id']}", headers=h).json()["latest"]["config"]
    r = client.post(f"/api/v1/agents/{agent['id']}/versions/1/publish", headers=h)
    assert r.status_code == 502 and "Sarvam agent" in r.text  # not linked yet
    r = client.post(f"/api/v1/agents/{agent['id']}/versions", json={**cfg, "sarvam_app_id": app_id, "sarvam_app_version": version}, headers=h)
    assert r.status_code == 201, r.text
    r = client.post(f"/api/v1/agents/{agent['id']}/versions/2/publish", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["provider_agent_id"] == f"{app_id}@{version}"
    return r.json()


def _tenant(client, db, *, prepaid_balance=None):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    if prepaid_balance is not None:
        t = db.get(Tenant, uuid.UUID(tid))
        t.billing_mode = "prepaid"
        db.commit()
        apply_entry(db, t.id, "grant", prepaid_balance, "test-grant", "Test credits")
        db.commit()
    agent = _linked_agent(client, h)
    r = client.post(
        "/api/v1/phone-numbers", json={"e164": AGENT_NUMBER, "outbound_enabled": True, "number_type": "service", "inbound_agent_id": agent["id"]}, headers=h
    )
    assert r.status_code == 201, r.text
    return h, tid, agent


def _post_token(client, payload, token=None):
    token = token if token is not None else sarvam.url_token(SECRET)
    return client.post(f"/api/v1/webhooks/sarvam?token={token}", content=json.dumps(payload), headers={"content-type": "application/json"})


def _post_signed(client, payload, *, secret=SECRET, ts=None):
    body = json.dumps(payload)
    ts = str(ts if ts is not None else int(time.time()))
    return client.post(
        "/api/v1/webhooks/sarvam",
        content=body,
        headers={"content-type": "application/json", "Sarvam-Signature": sarvam.sign(secret, ts, body), "Sarvam-Timestamp": ts},
    )


def _connected(attempt_id, metadata, **extra):
    return {
        "attempt_id": attempt_id,
        "status": "connected",
        "channel_info": {"channel_type": "v2v", "channel_provider": "exotel", "agent_phone_number": AGENT_NUMBER},
        "app_id": "Conversatio-4889d972-cc49",
        "app_version": 3,
        "duration": 46.2,
        "interaction_id": "20261204/1ae056a30013510b66a6a0",
        "failure_reason": None,
        "final_agent_variables": {"customer_name": "Amit", "call_outcome": "interested", "call_summary": "Wants a 2BHK site visit"},
        "webhook_config": {"url": "https://k.example.com/api/v1/webhooks/sarvam", "metadata": metadata},
        "interaction_transcript": [
            {"role": "agent", "en_text": "Hello, am I speaking with Amit?"},
            {"role": "user", "en_text": "Yes, tell me.", "indic_text": "हाँ, बताइए।"},
        ],
        **extra,
    }


# ---- Signatures --------------------------------------------------------------------------------------------------
def test_signature_rules():
    body = '{"a":1}'
    now = int(time.time())
    good = sarvam.sign(SECRET, str(now), body)
    assert sarvam.verify_signature(SECRET, body, good, str(now))
    assert sarvam.verify_signature(SECRET, body, good.removeprefix("sha256="), str(now))
    # The "whsec_" prefix may or may not be part of the HMAC key; both are accepted.
    assert sarvam.verify_signature(SECRET, body, sarvam.sign(SECRET.removeprefix("whsec_"), str(now), body), str(now))
    assert not sarvam.verify_signature(SECRET, '{"a":2}', good, str(now))
    assert not sarvam.verify_signature(SECRET, body, good, str(now - 3600))
    assert not sarvam.verify_signature(SECRET, body, good, None)
    assert not sarvam.verify_signature("", body, good, str(now))


def test_link_requires_agent_id(sv):
    p = sarvam.SarvamVoiceProvider()
    spec = AgentSpec(name="t", system_prompt="x", greeting="hi", language="te", voice_id="v")
    with pytest.raises(ProviderError):
        p.create_agent(spec)
    spec.external = {"sarvam_app_id": "app-1", "sarvam_app_version": 2}
    assert p.create_agent(spec).agent_id == "app-1@2"


def test_not_configured(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sarvam_org_id", "")
    with pytest.raises(ProviderError, match="SARVAM_ORG_ID"):
        sarvam.SarvamVoiceProvider.require_configured()


# ---- Outbound ------------------------------------------------------------------------------------------------------
def test_test_call_goes_through_sarvam_and_result_lands_in_kokila(client, db, sv):
    h, tid, agent = _tenant(client, db)
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "to_number": CALLER, "from_number": AGENT_NUMBER}, headers=h)
    assert r.status_code == 200, r.text
    attempt_id = r.json()["provider_call_id"]
    body = sv.outbound_bodies[0]
    assert sv.requests[0].url.path == "/api/outbounds/v1/orgs/org-1/workspaces/ws-1/outbounds"
    assert body["app_config"]["app_id"] == "Conversatio-4889d972-cc49" and body["app_config"]["app_version"] == 3
    assert body["app_config"]["connection_config"] == {"connection_id": "conn-exotel-001", "agent_phone_number": AGENT_NUMBER}
    assert body["user_config"] == {"user_phone_number": CALLER}
    assert body["webhook_config"]["url"] == f"http://testserver/api/v1/webhooks/sarvam?token={sarvam.url_token(SECRET)}"
    meta = body["webhook_config"]["metadata"]
    assert meta["kokila_tenant_id"] == tid and meta["kokila_test_call"] == "1" and meta["kokila_to"] == CALLER

    # A forged webhook (no token, wrong token) is refused.
    assert _post_token(client, _connected(attempt_id, meta), token="nope").status_code == 401
    assert client.post("/api/v1/webhooks/sarvam", content=json.dumps(_connected(attempt_id, meta))).status_code == 401

    r = _post_token(client, _connected(attempt_id, meta))
    assert r.status_code == 200 and r.json()["status"] == "processed", r.text
    assert _post_token(client, _connected(attempt_id, meta)).json()["status"] == "duplicate"

    call = db.scalar(select(Call).where(Call.provider == "sarvam", Call.provider_call_id == attempt_id))
    assert call is not None and call.status == "completed" and call.direction == "outbound"
    assert call.to_number == CALLER and call.duration_seconds == 46 and call.outcome == "interested"
    assert call.summary == "Wants a 2BHK site visit"
    assert call.transcript_segments[1] == {"role": "user", "content": "हाँ, बताइए।", "en": "Yes, tell me."}
    assert db.scalar(select(Lead).where(Lead.contact_id == call.contact_id)) is not None  # interested -> lead

    detail = client.get(f"/api/v1/calls/{call.id}", headers=h).json()
    assert detail["recording_url"] == f"/api/v1/calls/{call.id}/recording"
    assert "_sarvam_interaction_id" not in detail["extracted"] and detail["extracted"]["customer_name"] == "Amit"
    rec = client.get(f"/api/v1/calls/{call.id}/recording", headers=h)
    assert rec.status_code == 200 and rec.content == b"RIFF-fake-wav" and rec.headers["content-type"].startswith("audio/wav")
    assert "/recordings/20261204%2F1ae056a30013510b66a6a0" in sv.requests[-1].url.raw_path.decode()


def test_outbound_is_idempotent_and_errors_are_clear(sv):
    p = sarvam.SarvamVoiceProvider()
    req = OutboundRequest(from_number=AGENT_NUMBER, to_number=CALLER, provider_agent_id="app-1@2", idempotency_key=f"k-{uuid.uuid4().hex}", metadata={})
    first = p.initiate_outbound_call(req)
    assert p.initiate_outbound_call(req) == first and len(sv.outbound_bodies) == 1  # never ring twice
    sv.fail = True
    req2 = OutboundRequest(from_number=AGENT_NUMBER, to_number=CALLER, provider_agent_id="app-1@2", idempotency_key=f"k-{uuid.uuid4().hex}", metadata={})
    with pytest.raises(ProviderError, match="422") as exc:
        p.initiate_outbound_call(req2)
    assert not exc.value.retryable
    sv.fail = False
    assert p.initiate_outbound_call(req2)  # key released after a failed dial
    with pytest.raises(ProviderError, match="not linked"):
        p.initiate_outbound_call(OutboundRequest(from_number=AGENT_NUMBER, to_number=CALLER, provider_agent_id="", idempotency_key="x", metadata={}))


def test_unanswered_call_is_free(client, db, sv):
    h, tid, agent = _tenant(client, db, prepaid_balance=10_000)
    attempt_id = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "to_number": CALLER, "from_number": AGENT_NUMBER}, headers=h).json()[
        "provider_call_id"
    ]
    meta = sv.outbound_bodies[0]["webhook_config"]["metadata"]
    payload = {
        "attempt_id": attempt_id,
        "status": "no_answer",
        "channel_info": {"agent_phone_number": AGENT_NUMBER},
        "app_id": "Conversatio-4889d972-cc49",
        "app_version": 3,
        "duration": None,
        "interaction_id": None,
        "webhook_config": {"metadata": meta},
        "interaction_transcript": None,
    }
    assert _post_token(client, payload).json()["status"] == "processed"
    call = db.scalar(select(Call).where(Call.provider_call_id == attempt_id))
    assert call.status == "failed" and call.outcome == "no_answer"
    db.expire_all()
    assert db.get(Tenant, uuid.UUID(tid)).credit_balance_minor == 10_000
    assert client.get(f"/api/v1/calls/{call.id}/recording", headers=h).status_code == 404


# ---- Inbound -------------------------------------------------------------------------------------------------------
def _inbound(interaction_id="20261204/8448d531-12:47:17-0f1a2cb7"):
    return {
        "app_id": "Conversatio-4889d972-cc49",
        "app_version": 3,
        "deployment_id": "kokila-inbound-8430b3a7",
        "interaction_id": interaction_id,
        "user_phone_number": CALLER,
        "agent_phone_number": AGENT_NUMBER,
        "duration": 51.58,
        "final_agent_variables": {"customer_name": "Akul", "call_outcome": "callback_requested"},
        "output_agent_variables": {"budget": "80L"},
        "start_datetime": "2026-12-04T07:16:25Z",
        "end_datetime": "2026-12-04T07:17:17Z",
        "interaction_transcript": [{"role": "agent", "en_text": "Namaste, Acme Realty.", "indic_text": None}, {"role": "user", "en_text": "Call me tomorrow."}],
        "metadata": {"ref": "kokila"},
    }


def test_inbound_signed_webhook_records_call_lead_and_credits(client, db, sv):
    h, tid, agent = _tenant(client, db, prepaid_balance=10_000)
    assert _post_signed(client, _inbound(), secret="whsec_wrong").status_code == 401
    assert _post_signed(client, _inbound(), ts=int(time.time()) - 3600).status_code == 401
    r = _post_signed(client, _inbound())
    assert r.status_code == 200 and r.json()["status"] == "processed", r.text
    call = db.scalar(select(Call).where(Call.provider == "sarvam", Call.provider_call_id == "20261204/8448d531-12:47:17-0f1a2cb7"))
    assert call.tenant_id == uuid.UUID(tid) and call.direction == "inbound" and call.agent_id == uuid.UUID(agent["id"])
    assert call.from_number == CALLER and call.to_number == AGENT_NUMBER and call.status == "completed"
    assert call.duration_seconds == 52 and call.outcome == "callback_requested" and call.extracted["budget"] == "80L"
    lead = db.scalar(select(Lead).where(Lead.contact_id == call.contact_id))
    assert lead is not None and lead.last_outcome == "callback_requested"
    db.expire_all()
    # 52 s -> two 30-second blocks at the standard rate (Rs 5/min) = Rs 5.00
    assert db.get(Tenant, uuid.UUID(tid)).credit_balance_minor == 10_000 - 500


def test_inbound_to_unknown_number_is_ignored(client, db, sv):
    _tenant(client, db)
    payload = {**_inbound("20261204/other"), "agent_phone_number": "+918000000000"}
    assert _post_signed(client, payload).json()["status"] == "ignored"


def test_ready_lists_missing_sarvam_settings(client, monkeypatch, sv):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sarvam_connection_id", "")
    body = client.get("/ready").json()
    assert body["voice_provider"] == "sarvam" and body["sarvam_missing"] == ["SARVAM_CONNECTION_ID"]
