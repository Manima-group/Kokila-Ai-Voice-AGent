"""Sarvam hosted voice agents behind Kokila: runtime agent, number store, inbound lines, tools, webhooks, credits, recordings.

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
from app.core.config import get_settings
from app.credits.service import apply_entry
from app.telephony.models import Call
from app.telephony.store import runtime_setup
from app.tenants.models import Tenant
from app.voice.base import AgentSpec, OutboundRequest, ProviderError
from app.voice.providers import sarvam
from tests.conftest import grant_plan, register

RUNTIME = "kokila-runtime-4889d972"
RENT = 64_900  # default number rental, charged when a prepaid workspace rents a number

SECRET = "whsec_" + "kokila-test" * 3  # obviously fake; built at runtime so secret scanners skip it
AGENT_NUMBER = "+918041239999"
CALLER = "+919845012345"


class FakeSarvam:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.fail = False
        self.deployments: dict[str, dict] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("x-api-key") != "sarvam-test":
            return httpx.Response(401, json={"detail": "bad key"})
        path = request.url.raw_path.decode()
        if path.endswith("/outbounds") and request.method == "POST":
            if self.fail:
                return httpx.Response(422, json={"detail": [{"msg": "invalid phone number"}]})
            return httpx.Response(200, json={"attempt_id": f"att-{uuid.uuid4().hex[:10]}"})
        if path.endswith("/deployments") and request.method == "POST":
            body = json.loads(request.content)
            dep = {"deployment_id": f"dep-{uuid.uuid4().hex[:8]}", "status": "active", **body}
            self.deployments[dep["deployment_id"]] = dep
            return httpx.Response(200, json=dep)
        if "/deployments/" in path:
            dep_id = path.split("/deployments/")[1].split("/")[0]
            dep = self.deployments.get(dep_id)
            if dep is None:
                return httpx.Response(404, json={"detail": "no deployment"})
            if request.method == "PUT" and path.endswith("/status"):
                dep["status"] = "paused" if json.loads(request.content)["action"] == "pause" else "active"
            elif request.method == "PATCH":
                dep.update(json.loads(request.content))
            elif request.method == "DELETE":
                self.deployments.pop(dep_id)
            return httpx.Response(200, json=dep)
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
        "sarvam_webhook_id": "",
        "sarvam_runtime_app_id": RUNTIME,
        "sarvam_runtime_app_version": 3,
    }.items():
        monkeypatch.setattr(s, k, v)
    fake = FakeSarvam()
    real = sarvam.SarvamClient
    monkeypatch.setattr(sarvam, "SarvamClient", lambda *a, **kw: real(*a, transport=httpx.MockTransport(fake.handler)))
    r = get_redis()
    for key in r.scan_iter("sv:*"):
        r.delete(key)
    return fake


def _agent(client, h, name="Sarvam Desk", tools=None):
    r = client.post("/api/v1/agents", json={"name": name, "template": "real_estate"}, headers=h)
    assert r.status_code == 201, r.text
    agent = r.json()
    assert agent["provider"] == "sarvam"
    if tools is not None:
        cfg = client.get(f"/api/v1/agents/{agent['id']}", headers=h).json()["latest"]["config"]
        assert client.post(f"/api/v1/agents/{agent['id']}/versions", json={**cfg, "allowed_tools": tools}, headers=h).status_code == 201
    version = 2 if tools is not None else 1
    r = client.post(f"/api/v1/agents/{agent['id']}/versions/{version}/publish", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["provider_agent_id"].startswith(f"{RUNTIME}@3#")
    return r.json()


def _superadmin(client, db):
    from app.tenants.models import User

    h, _, email = register(client, "Manima Root")
    db.scalar(select(User).where(User.email == email)).is_superadmin = True
    db.commit()
    return h


def _stock(client, db, e164=AGENT_NUMBER, **extra):
    root = _superadmin(client, db)
    r = client.post("/api/v1/admin/numbers", json={"e164": e164, "line_app_id": "kokila-line-1", "line_app_version": 1, **extra}, headers=root)
    assert r.status_code == 201, r.text
    return root, r.json()


def _tenant(client, db, *, prepaid_balance=None):
    """A workspace with a published agent and a number rented from the store (prepaid: the first 30 days are charged)."""
    h, tid, _ = register(client)
    grant_plan(db, tid)
    if prepaid_balance is not None:
        t = db.get(Tenant, uuid.UUID(tid))
        t.billing_mode = "prepaid"
        db.commit()
        apply_entry(db, t.id, "grant", prepaid_balance + RENT, "test-grant", "Test credits")
        db.commit()
    agent = _agent(client, h, tools=["capture_lead", "book_appointment"])
    _, stocked = _stock(client, db)
    store = client.get("/api/v1/phone-numbers/store", headers=h).json()
    assert store["enabled"] and [n["e164"] for n in store["numbers"]] == [AGENT_NUMBER]
    r = client.post(f"/api/v1/phone-numbers/store/{stocked['id']}/rent", json={"inbound_agent_id": agent["id"]}, headers=h)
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


def test_agents_run_on_the_runtime_agent(sv, monkeypatch):
    from app.core.config import get_settings
    from app.voice.base import ProviderAgentRef, UnsupportedCapability

    p = sarvam.SarvamVoiceProvider()
    spec = AgentSpec(name="t", system_prompt="x", greeting="hi", language="te", voice_id="v")
    ref = p.create_agent(spec)
    assert ref.agent_id.startswith(f"{RUNTIME}@3#") and sarvam.split_agent_ref(ref.agent_id) == (RUNTIME, 3)
    monkeypatch.setattr(get_settings(), "sarvam_runtime_app_version", 4)  # Manima published a new runtime version
    updated = p.update_agent(ProviderAgentRef(ref.agent_id), spec)
    assert updated.agent_id == ref.agent_id.replace("@3#", "@4#")
    with pytest.raises(UnsupportedCapability):
        p.create_agent(AgentSpec(name="t", system_prompt="x", greeting="hi", language="xx", voice_id="v"))


def test_tool_tokens(sv):
    tok = sarvam.make_tool_token("t1", "a1")
    assert sarvam.read_tool_token(tok) == ("t1", "a1")
    assert sarvam.read_tool_token(tok.replace("t1", "t2", 1)) is None
    assert sarvam.read_tool_token(sarvam.make_tool_token("t1", "a1", now=time.time() - 2 * 86400)) is None
    assert sarvam.read_tool_token("garbage") is None


def test_not_configured(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "sarvam_org_id", "")
    with pytest.raises(ProviderError, match="SARVAM_ORG_ID"):
        sarvam.SarvamVoiceProvider.require_configured()


# ---- Outbound ------------------------------------------------------------------------------------------------------
def test_test_call_goes_through_sarvam_and_result_lands_in_kokila(client, db, sv, monkeypatch):
    h, tid, agent = _tenant(client, db)
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "to_number": CALLER, "from_number": AGENT_NUMBER}, headers=h)
    assert r.status_code == 200, r.text
    attempt_id = r.json()["provider_call_id"]
    body = sv.outbound_bodies[0]
    assert [r.url.path for r in sv.requests if r.url.path.endswith("/outbounds")] == ["/api/outbounds/v1/orgs/org-1/workspaces/ws-1/outbounds"]
    assert body["app_config"]["app_id"] == RUNTIME and body["app_config"]["app_version"] == 3
    variables = body["app_config"]["agent_variables"]
    assert "Acme Realty" in variables["kokila_instructions"] and variables["kokila_company"] == "Acme Realty"
    assert variables["kokila_tools"] == "capture_lead,book_appointment"
    assert set(variables) == set(runtime_setup("https://x")["agent_variables"])  # Sarvam rejects unknown variables
    assert sarvam.read_tool_token(variables["kokila_tool_token"]) == (tid, agent["id"])
    assert body["app_config"]["app_overrides"] == {"initial_bot_message": variables["kokila_greeting"], "initial_language_name": "English"}
    # Manima commits a new runtime version in Sarvam: the next call uses it without republishing the Kokila agent.
    monkeypatch.setattr(get_settings(), "sarvam_runtime_app_version", 4)
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "to_number": CALLER, "from_number": AGENT_NUMBER}, headers=h)
    assert r.status_code == 200, r.text
    assert sv.outbound_bodies[-1]["app_config"]["app_version"] == 4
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


def test_outbound_is_idempotent_and_errors_are_clear(client, db, sv):
    _, _, agent = _tenant(client, db)
    p = sarvam.SarvamVoiceProvider()

    def req(key):
        return OutboundRequest(from_number=AGENT_NUMBER, to_number=CALLER, provider_agent_id=agent["provider_agent_id"], idempotency_key=key, metadata={})

    key = f"k-{uuid.uuid4().hex}"
    first = p.initiate_outbound_call(req(key))
    assert p.initiate_outbound_call(req(key)) == first and len(sv.outbound_bodies) == 1  # never ring twice
    sv.fail = True
    key2 = f"k-{uuid.uuid4().hex}"
    with pytest.raises(ProviderError, match="422") as exc:
        p.initiate_outbound_call(req(key2))
    assert not exc.value.retryable
    sv.fail = False
    assert p.initiate_outbound_call(req(key2))  # key released after a failed dial
    with pytest.raises(ProviderError, match="your own active Kokila numbers"):
        p.initiate_outbound_call(
            OutboundRequest(from_number="+918000000001", to_number=CALLER, provider_agent_id=agent["provider_agent_id"], idempotency_key="y", metadata={})
        )
    with pytest.raises(ProviderError, match="Publish it again"):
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


# ---- Number store, inbound lines, context and tools ----------------------------------------------------------------
def _tool_headers():
    return {"X-Kokila-Tool-Key": sarvam.tool_key(SECRET)}


def test_number_store_creates_and_manages_the_sarvam_line(client, db, sv):
    h, tid, agent = _tenant(client, db)
    # Renting created the inbound deployment on the line's own Sarvam agent, with Kokila's webhook.
    (dep,) = sv.deployments.values()
    assert dep["app_id"] == "kokila-line-1" and dep["connection_configs"] == [{"connection_id": "conn-exotel-001", "phone_numbers": [AGENT_NUMBER]}]
    assert dep["webhook_config"]["url"].endswith(f"token={sarvam.url_token(SECRET)}")
    assert client.get("/api/v1/phone-numbers/store", headers=h).json()["numbers"] == []  # no longer for sale
    # Workspaces cannot type in numbers on the Sarvam platform.
    r = client.post("/api/v1/phone-numbers", json={"e164": "+918041230001"}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "use_number_store"
    number = client.get("/api/v1/phone-numbers", headers=h).json()[0]
    # No inbound agent -> the line pauses; assigning one resumes it.
    client.patch(f"/api/v1/phone-numbers/{number['id']}", json={"inbound_agent_id": None}, headers=h)
    assert dep["status"] == "paused"
    client.patch(f"/api/v1/phone-numbers/{number['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    assert dep["status"] == "active"
    # Releasing deletes the deployment and puts the number back in the store.
    assert client.post(f"/api/v1/phone-numbers/{number['id']}/release", headers=h).status_code == 204
    assert sv.deployments == {} and len(client.get("/api/v1/phone-numbers/store", headers=h).json()["numbers"]) == 1


def test_renting_needs_credits_and_overdue_lines_pause(client, db, sv):
    from app.credits.service import charge_number_rentals

    h, tid, _ = register(client)
    grant_plan(db, tid)
    t = db.get(Tenant, uuid.UUID(tid))
    t.billing_mode = "prepaid"
    db.commit()
    _, stocked = _stock(client, db)
    r = client.post(f"/api/v1/phone-numbers/store/{stocked['id']}/rent", json={}, headers=h)
    assert r.status_code == 402
    apply_entry(db, t.id, "grant", 70_000, "test-grant", "Test credits")
    db.commit()
    agent = _agent(client, h)
    r = client.post(f"/api/v1/phone-numbers/store/{stocked['id']}/rent", json={"inbound_agent_id": agent["id"]}, headers=h)
    assert r.status_code == 201, r.text
    db.expire_all()
    assert db.get(Tenant, t.id).credit_balance_minor == 70_000 - 64_900
    (dep,) = sv.deployments.values()
    from app.telephony.models import PhoneNumber

    n = db.get(PhoneNumber, uuid.UUID(r.json()["id"]))
    n.paid_until = n.paid_until.replace(year=2000)
    db.commit()
    assert charge_number_rentals(db)["overdue"] == 1
    assert dep["status"] == "paused"


def test_line_context_gives_the_workspace_agent(client, db, sv):
    h, tid, agent = _tenant(client, db, prepaid_balance=100_000)
    body = {"line": AGENT_NUMBER, "line_token": sarvam.line_token(AGENT_NUMBER, SECRET), "phone": CALLER, "interaction_id": "20261204/x"}
    assert client.post("/api/v1/webhooks/sarvam/context", json=body).status_code == 401  # no tool key
    assert client.post("/api/v1/webhooks/sarvam/context", json={**body, "line_token": "bad"}, headers=_tool_headers()).status_code == 401
    r = client.post("/api/v1/webhooks/sarvam/context", json=body, headers=_tool_headers())
    assert r.status_code == 200, r.text
    ctx = r.json()
    assert ctx["kokila_available"] == "yes" and ctx["kokila_company"] == "Acme Realty" and "kokila_instructions" in ctx
    assert sarvam.read_tool_token(ctx["kokila_tool_token"]) == (tid, agent["id"])
    # Out of credits: the line answers with a polite closed message instead of the agent.
    db.expire_all()
    t = db.get(Tenant, uuid.UUID(tid))
    apply_entry(db, t.id, "adjustment", -int(t.credit_balance_minor), "test-drain", "Drain")
    db.commit()
    assert client.post("/api/v1/webhooks/sarvam/context", json=body, headers=_tool_headers()).json()["kokila_available"] == "no"


def test_sarvam_tools_save_leads_for_the_right_workspace(client, db, sv):
    h, tid, agent = _tenant(client, db)
    token = sarvam.make_tool_token(tid, agent["id"])
    body = {"token": token, "phone": CALLER, "interaction_id": "20261204/y", "name": "Priya", "interest": "3BHK"}
    assert client.post("/api/v1/webhooks/sarvam/tools/capture_lead", json=body).status_code == 401
    assert client.post("/api/v1/webhooks/sarvam/tools/capture_lead", json={**body, "token": "x.y.1.z"}, headers=_tool_headers()).status_code == 401
    r = client.post("/api/v1/webhooks/sarvam/tools/capture_lead", json=body, headers=_tool_headers())
    assert r.status_code == 200 and r.json()["status"] == "saved", r.text
    lead = db.scalar(select(Lead).where(Lead.tenant_id == uuid.UUID(tid)))
    assert lead is not None
    # A tool the workspace's agent does not allow is refused (opt-out is always allowed).
    r = client.post("/api/v1/webhooks/sarvam/tools/check_availability", json={**body, "date": "2026-12-10"}, headers=_tool_headers())
    assert r.json()["status"] == "error"
    assert client.post("/api/v1/webhooks/sarvam/tools/record_opt_out", json=body, headers=_tool_headers()).status_code == 200


def test_admin_voice_setup(client, db, sv):
    root, stocked = _stock(client, db)
    h, _, _ = register(client)
    assert client.get("/api/v1/admin/voice", headers=h).status_code == 403
    setup = client.get("/api/v1/admin/voice", headers=root).json()
    assert setup["missing"] == [] and setup["runtime_agent"]["workspace_secret"]["value"] == sarvam.tool_key(SECRET)
    line = client.get(f"/api/v1/admin/numbers/{stocked['id']}/line-setup", headers=root).json()
    assert line["on_start_tool"]["body"]["line_token"] == sarvam.line_token(AGENT_NUMBER, SECRET)
    assert client.get("/api/v1/admin/numbers", headers=root).json()[0]["line_ready"] is True


def test_outbound_webhook_always_inline_url_even_with_saved_webhook_id(monkeypatch):
    """Sarvam's instant outbound requires webhook_config.url; a saved webhook id alone is refused with 422."""
    s = get_settings()
    monkeypatch.setattr(s, "sarvam_webhook_secret", SECRET)
    monkeypatch.setattr(s, "sarvam_webhook_id", "wh_saved_123")
    monkeypatch.setattr(s, "public_base_url", "https://k.example.com")
    cfg = sarvam.webhook_config({"kokila_tenant_id": "t1"})
    assert cfg == {"url": f"https://k.example.com/api/v1/webhooks/sarvam?token={sarvam.url_token(SECRET)}", "metadata": {"kokila_tenant_id": "t1"}}


def test_post_call_fields_segregate_the_lead_and_never_leak_runtime_variables(client, db, sv):
    """Sarvam echoes every agent variable after the call; only the runtime's post-call fields may reach the CRM."""
    from datetime import UTC, datetime, timedelta

    from app.contacts.models import Contact

    _tenant(client, db, prepaid_balance=10_000)
    callback = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    payload = _inbound("20261208/lead-fields")
    payload["final_agent_variables"] = {
        # inputs Kokila sent (must be dropped)
        "kokila_instructions": "You are an AI voice assistant...",
        "kokila_tool_token": "secret-token",
        "kokila_greeting": "Hello!",
        "company_name": "Acme Realty",
        "user_name": "",
        # post-call extraction configured on the runtime agent
        "outcome": "callback_requested",
        "customer_name": "Ravi Kumar",
        "interest": "Home loan",
        "budget": "40 lakh",
        "timeline": "",
        "callback_at": callback.isoformat(),
        "sentiment": "positive",
        "call_summary": "Ravi wants a 40 lakh home loan; call back tomorrow.",
    }
    payload["output_agent_variables"] = {}
    assert _post_signed(client, payload).json()["status"] == "processed"
    call = db.scalar(select(Call).where(Call.provider_call_id == "20261208/lead-fields"))
    assert call.outcome == "callback_requested" and call.sentiment == "positive" and call.summary.startswith("Ravi wants")
    assert not any(k.startswith("kokila_") or k in ("company_name", "user_name", "timeline") for k in call.extracted)
    lead = db.scalar(select(Lead).where(Lead.contact_id == call.contact_id))
    assert lead.status == "contacted" and lead.last_outcome == "callback_requested"
    assert lead.qualification == {"interest": "Home loan", "budget": "40 lakh", "callback_at": callback.isoformat()}
    assert lead.next_follow_up_at == callback
    assert db.get(Contact, call.contact_id).name == "Ravi Kumar"
