"""Kokila Voice (India engine): Plivo callbacks, signatures, outbound/inbound routing, engine events and tools.

Plivo's REST API is replaced by an httpx MockTransport; Sarvam and the LLM are not called. The live audio
pipeline (app/voice_engine/runtime.py) is exercised by test_kokila_voice_runtime.py when Pipecat is installed.
"""

import json
import time
import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.contacts.models import Lead
from app.telephony.models import Call
from app.voice.base import AgentSpec, OutboundRequest, ProviderError
from app.voice_engine import events, plivo, session, state
from tests.conftest import PLIVO_TOKEN as TOKEN
from tests.conftest import grant_plan, make_published_agent, register

BASE = "http://testserver/api/v1/voice-engine/plivo"


def signed_post(client, url: str, form: dict):
    nonce = uuid.uuid4().hex
    sig = plivo.signature_v3(TOKEN, url, nonce, form)
    return client.post(url, data=form, headers={"X-Plivo-Signature-V3": sig, "X-Plivo-Signature-V3-Nonce": nonce})


def _tenant(client, db):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    agent = make_published_agent(client, h)
    num = client.post("/api/v1/phone-numbers", json={"e164": "+918041230000", "outbound_enabled": True, "number_type": "service"}, headers=h).json()
    return h, tid, agent, num


# ---- Signatures and tokens -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("https://k.example.com/api/v1/voice-engine/plivo/answer", {"CallUUID": "abc", "From": "919845011111", "To": "918041230000"}),
        ("https://k.example.com/api/v1/voice-engine/plivo/answer?cid=kv_123", {"CallUUID": "abc", "Direction": "outbound"}),
        ("https://k.example.com/api/v1/voice-engine/plivo/hangup?cid=kv_1&b=2", {}),
    ],
)
def test_signature_v3_matches_official_sdk(url, params):
    utils = pytest.importorskip("plivo.utils")
    nonce = "12345678901234567890"
    mine = plivo.signature_v3(TOKEN, url, nonce, params)
    method = "POST" if params else "GET"
    assert utils.validate_v3_signature(method, url, nonce, TOKEN, mine, params or None)
    assert plivo.valid_signature_v3(TOKEN, url, nonce, f"other,{mine}", params)
    assert not plivo.valid_signature_v3(TOKEN, url, nonce, mine, {**params, "To": "910000000000"})
    assert not plivo.valid_signature_v3(TOKEN, url, None, mine, params)


def test_stream_token(kokila):
    tok = state.stream_token("kv_a")
    assert state.valid_stream_token("kv_a", tok)
    assert not state.valid_stream_token("kv_b", tok)
    assert not state.valid_stream_token("kv_a", tok + "x")
    assert not state.valid_stream_token("kv_a", state.stream_token("kv_a", now=time.time() - 600))


def test_disconnection_reasons():
    assert plivo.disconnection_reason({"HangupCauseName": "Busy Line"}) == "dial_busy"
    assert plivo.disconnection_reason({"HangupCauseName": "No Answer"}) == "dial_no_answer"
    assert plivo.disconnection_reason({}) == "dial_no_answer"
    assert plivo.disconnection_reason({"HangupCauseName": "Unallocated Number"}) == "dial_failed"
    assert plivo.disconnection_reason({"AnswerTime": "2026-12-03 10:00:00", "HangupCauseName": "Normal Hangup"}) == "user_hangup"
    assert "<Dial" in plivo.dial_xml("+919845011111", caller_id="+918041230000")
    assert "&amp;" in plivo.stream_xml("wss://v.example.com/ws/kv_1?t=1&x=2")


# ---- Provider --------------------------------------------------------------------------------------------------
def test_provider_requires_configuration():
    from app.voice.providers.kokila import KokilaVoiceProvider

    p = KokilaVoiceProvider()
    assert {"te", "ml"} <= p.supported_languages
    with pytest.raises(ProviderError, match="PLIVO_AUTH_ID"):
        p.create_agent(AgentSpec(name="a", system_prompt="p", greeting="g", language="te", voice_id="priya"))


def test_outbound_dial_is_idempotent_and_failures_release_the_key(kokila):
    from app.voice.registry import get_provider

    p = get_provider("kokila")
    req = OutboundRequest(
        from_number="+918041230000", to_number="+919845011111", provider_agent_id="kva_x", idempotency_key="k-1", metadata={"kokila_tenant_id": "t"}
    )
    cid = p.initiate_outbound_call(req)
    assert cid.startswith("kv_") and p.initiate_outbound_call(req) == cid
    dials = [r for r in kokila.requests if r.url.path.endswith("/Call/")]
    assert len(dials) == 1
    sent = json.loads(dials[0].content)
    assert sent["from"] == "918041230000" and sent["to"] == "919845011111"
    assert sent["answer_url"] == f"{BASE}/answer?cid={cid}" and sent["hangup_url"] == f"{BASE}/hangup?cid={cid}"
    assert state.load(cid)["agent"] == "kva_x"

    kokila.fail_calls = True
    bad = OutboundRequest(from_number="+918041230000", to_number="+919845011112", provider_agent_id="kva_x", idempotency_key="k-2", metadata={})
    with pytest.raises(ProviderError, match="invalid destination"):
        p.initiate_outbound_call(bad)
    kokila.fail_calls = False
    assert p.initiate_outbound_call(bad).startswith("kv_")  # retry allowed: nothing rang the first time


def test_number_routes_to_kokila_application(client, db, kokila):
    h, tid, agent, num = _tenant(client, db)
    assert agent["provider"] == "kokila" and agent["provider_agent_id"].startswith("kva_")
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    paths = [(r.method, r.url.path) for r in kokila.requests]
    assert ("POST", "/v1/Account/MAPLIVOTEST/Number/918041230000/") in paths
    assert kokila.apps[0]["answer_url"] == f"{BASE}/answer"


# ---- Plivo callbacks ------------------------------------------------------------------------------------------
def test_answer_rejects_bad_signature(client, kokila):
    r = client.post(f"{BASE}/answer", data={"CallUUID": "u1"}, headers={"X-Plivo-Signature-V3": "bad", "X-Plivo-Signature-V3-Nonce": "1"})
    assert r.status_code == 401


def test_outbound_answer_starts_signed_stream(client, kokila):
    state.save("kv_out1", {"direction": "outbound", "agent": "kva_x", "from": "+918041230000", "to": "+919845011111", "metadata": {}})
    r = signed_post(client, f"{BASE}/answer?cid=kv_out1", {"CallUUID": "plivo-uuid-1", "Direction": "outbound"})
    assert r.status_code == 200 and "<Stream" in r.text
    ws = r.text.split(">wss://", 1)[1].split("</Stream>")[0].replace("&amp;", "&")
    q = parse_qs(urlparse("wss://" + ws).query)
    assert ws.startswith("voice.example.com/ws/kv_out1") and state.valid_stream_token("kv_out1", q["t"][0])
    assert state.load("kv_out1")["plivo_call_uuid"] == "plivo-uuid-1"
    assert "<Hangup" in signed_post(client, f"{BASE}/answer?cid=kv_unknown", {"CallUUID": "x"}).text


def test_inbound_answer_routes_to_published_agent(client, db, kokila):
    h, tid, agent, num = _tenant(client, db)
    form = {"CallUUID": "in-1", "From": "919845022222", "To": "918041230000", "Direction": "inbound"}
    assert "<Hangup" in signed_post(client, f"{BASE}/answer", form).text  # no receptionist yet
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    r = signed_post(client, f"{BASE}/answer", {**form, "CallUUID": "in-2"})
    assert "<Stream" in r.text
    cid = r.text.split("/ws/", 1)[1].split("?", 1)[0]
    ctx = state.load(cid)
    assert ctx["agent"] == agent["provider_agent_id"] and ctx["from"] == "+919845022222" and ctx["metadata"]["kokila_phone_number_id"] == num["id"]


def test_unanswered_outbound_is_recorded_as_no_answer(client, db, kokila):
    h, tid, agent, num = _tenant(client, db)
    ctx = {"direction": "outbound", "agent": agent["provider_agent_id"], "from": "+918041230000", "to": "+919845033333"}
    state.save("kv_na", {**ctx, "metadata": {"kokila_tenant_id": tid, "kokila_test_call": "1"}})
    r = signed_post(client, f"{BASE}/hangup?cid=kv_na", {"CallUUID": "u-na", "HangupCauseName": "No Answer"})
    assert r.status_code == 204
    call = db.scalar(select(Call).where(Call.provider_call_id == "kv_na"))
    assert call is not None and call.status == "failed" and call.outcome == "no_answer"
    signed_post(client, f"{BASE}/hangup?cid=kv_na", {"CallUUID": "u-na"})  # repeated callback: no duplicate work
    assert db.scalar(select(Call).where(Call.provider_call_id == "kv_na")).id == call.id


def test_transfer_xml_dials_configured_number(client, kokila):
    state.save("kv_t", {"direction": "inbound", "from": "+919845011111", "to": "+918041230000", "transfer_to": "+919900000000"})
    r = signed_post(client, f"{BASE}/transfer?cid=kv_t", {"CallUUID": "u-t"})
    assert "<Number>+919900000000</Number>" in r.text and 'callerId="+918041230000"' in r.text


# ---- Engine events and tools -----------------------------------------------------------------------------------
def test_engine_events_tools_and_analysis_flow_through_pipeline(client, db, kokila):
    h, tid, agent, num = _tenant(client, db)
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    r = signed_post(client, f"{BASE}/answer", {"CallUUID": "in-9", "From": "919845044444", "To": "918041230000"})
    cid = r.text.split("/ws/", 1)[1].split("?", 1)[0]
    ctx = state.update(cid, connected=True)

    sess = session.load_session(ctx)
    assert sess is not None and sess.locale == "en-IN" and sess.speaker == "priya"
    assert "{{" not in sess.greeting and sess.variables["company_name"] == "Acme Realty"
    names = {t["name"] for t in session.function_tools(sess.spec)}
    assert {"end_call", "capture_lead"} <= names

    now = int(time.time() * 1000)
    assert events.emit(cid, ctx, "call_started", start_timestamp=now)["status"] == "processed"
    res = events.run_tool(cid, ctx, "capture_lead", {"name": "Meena", "interest": "2BHK"})
    assert res.get("status") != "error", res
    assert events.run_tool(cid, ctx, "no_such_tool", {})["status"] == "error"
    text, segments = session.transcript(
        [
            {"role": "system", "content": "x"},
            {"role": "assistant", "content": "Hello, Acme Realty here."},
            {"role": "user", "content": [{"type": "text", "text": "I want a 2BHK"}]},
            {"role": "tool", "content": "{}"},
        ]
    )
    assert text == "Agent: Hello, Acme Realty here.\nUser: I want a 2BHK" and len(segments) == 2
    common = {"transcript": text, "transcript_object": segments, "start_timestamp": now, "end_timestamp": now + 95000, "duration_ms": 95000}
    events.emit(cid, ctx, "call_ended", disconnection_reason="user_hangup", **common)
    analysis = session.parse_analysis(
        'Sure: {"call_summary": "Wants a 2BHK.", "user_sentiment": "positive", "custom_analysis_data": {"outcome": "interested", "budget": "50L"}}',
        sess.spec,
    )
    events.emit(cid, ctx, "call_analyzed", call_analysis=analysis, **common)

    call = db.scalar(select(Call).where(Call.provider_call_id == cid))
    assert call.status == "completed" and call.duration_seconds == 95 and call.outcome == "interested"
    assert call.summary == "Wants a 2BHK." and "2BHK" in call.transcript and call.direction == "inbound"
    assert db.scalar(select(Lead).where(Lead.tenant_id == call.tenant_id)) is not None


def test_session_helpers():
    spec = AgentSpec(
        name="a",
        system_prompt="Hi {{customer_name}} from {{ company_name }} {{missing}}",
        greeting="g",
        language="te",
        voice_id="sarvam-Kavya",
        post_call_fields=[{"name": "outcome", "choices": ["interested", "not_interested"]}, {"name": "budget"}],
    )
    assert session.render(spec.system_prompt, {"customer_name": "Ravi", "company_name": "Acme"}) == "Hi Ravi from Acme "
    assert session.speaker_for("sarvam-Kavya") == "kavya" and session.speaker_for("11labs-Adrian") == "priya"
    bad = session.parse_analysis('{"user_sentiment": "angry", "custom_analysis_data": {"outcome": "maybe", "budget": 5}}', spec)
    assert bad == {"call_summary": None, "user_sentiment": "Unknown", "custom_analysis_data": {"budget": "5"}}
    assert session.parse_analysis("not json", spec)["custom_analysis_data"] == {}
    assert "outcome" in session.analysis_instruction(spec)
