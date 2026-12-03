"""The `voice` service (Pipecat). Skipped unless the optional voice dependencies are installed."""

import asyncio
import json

import pytest
from sqlalchemy import select

pytest.importorskip("pipecat")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app.telephony.models import Call  # noqa: E402
from app.voice_engine import runtime, session, state  # noqa: E402
from tests.test_kokila_voice import BASE, _tenant, signed_post  # noqa: E402


class _WS:
    """Minimal stand-in for a Starlette WebSocket (the pipeline is only constructed, never run)."""

    def __init__(self, messages=()):
        self.messages = list(messages)
        self.client_state = self.application_state = None

    async def receive_text(self):
        return self.messages.pop(0)


def _inbound_call(client, db, kokila_fixture):
    h, tid, agent, num = _tenant(client, db)
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    r = signed_post(client, f"{BASE}/answer", {"CallUUID": "rt-1", "From": "919845055555", "To": "918041230000"})
    cid = r.text.split("/ws/", 1)[1].split("?", 1)[0]
    return cid, state.update(cid, connected=True)


def test_read_start_skips_until_start_event():
    ws = _WS([json.dumps({"event": "connected"}), json.dumps({"event": "start", "start": {"streamId": "s1", "callId": "c1"}})])
    assert asyncio.run(runtime.read_start(ws)) == {"stream_id": "s1", "call_id": "c1"}
    with pytest.raises(ValueError):
        asyncio.run(runtime.read_start(_WS([json.dumps({"event": "media"})] * 5)))


def test_pipeline_builds_with_tools_for_every_language(client, db, kokila):
    cid, ctx = _inbound_call(client, db, kokila)
    sess = session.load_session(ctx)
    assert sess is not None
    for locale in ("en-IN", "hi-IN", "te-IN", "ta-IN", "kn-IN", "ml-IN", "mr-IN", "unknown"):
        sess.locale = locale
        run = runtime.CallRun(cid, ctx, sess)
        transport, worker = run.build(_WS(), {"stream_id": "s1", "call_id": "plivo-c1"})
        assert worker is not None and run.context is not None
        assert {t.name for t in run.context.tools.standard_tools} >= {"end_call", "capture_lead"}


def test_finish_records_transcript_and_analysis(client, db, kokila, monkeypatch):
    cid, ctx = _inbound_call(client, db, kokila)
    sess = session.load_session(ctx)
    run = runtime.CallRun(cid, ctx, sess)
    run.build(_WS(), {"stream_id": "s1", "call_id": "plivo-c1"})
    run.context.add_message({"role": "assistant", "content": "Namaste, Acme Realty."})
    run.context.add_message({"role": "user", "content": "Call me tomorrow"})
    run.end_reason = "agent_hangup"

    async def fake_analyse(text):
        assert "Call me tomorrow" in text
        return session.parse_analysis('{"call_summary": "Asked for a callback.", "user_sentiment": "Neutral"}', sess.spec)

    monkeypatch.setattr(run, "_analyse", fake_analyse)
    asyncio.run(run.finish())
    asyncio.run(run.finish())  # a second finish (e.g. crash path) does not double-end the call
    call = db.scalar(select(Call).where(Call.provider_call_id == cid))
    assert call.status == "completed" and call.summary == "Asked for a callback." and "Namaste" in call.transcript


def test_media_stream_rejects_bad_or_stale_tokens(client, db, kokila):
    cid, ctx = _inbound_call(client, db, kokila)
    with TestClient(runtime.app) as rc:
        with pytest.raises(WebSocketDisconnect) as e:
            with rc.websocket_connect(f"/ws/{cid}?t=bogus") as ws:
                ws.receive_text()
        assert e.value.code == 4401
        with pytest.raises(WebSocketDisconnect) as e:
            with rc.websocket_connect(f"/ws/kv_gone?t={state.stream_token('kv_gone')}") as ws:
                ws.receive_text()
        assert e.value.code == 4404
        assert rc.get("/health").json()["status"] == "ok"


def test_media_stream_runs_a_call_and_records_it(client, db, kokila, monkeypatch):
    """Plivo-shaped stream end to end; Sarvam is swapped for pass-through processors (no network)."""
    import base64
    import time

    from pipecat.processors.filters.identity_filter import IdentityFilter

    class PassThrough:
        Settings = staticmethod(lambda **kw: kw)

        def __new__(cls, **kw):
            return IdentityFilter()

    monkeypatch.setattr(runtime, "SarvamSTTService", PassThrough)
    monkeypatch.setattr(runtime, "SarvamTTSService", PassThrough)
    cid, _ = _inbound_call(client, db, kokila)
    state.update(cid, connected=False)
    url = f"/ws/{cid}?t={state.stream_token(cid)}"
    silence = base64.b64encode(b"\xff" * 160).decode()
    with TestClient(runtime.app) as rc:
        with rc.websocket_connect(url) as ws:
            ws.send_text(json.dumps({"event": "start", "start": {"streamId": "st-1", "callId": "rt-1"}}))
            for _ in range(20):
                ws.send_text(json.dumps({"event": "media", "media": {"payload": silence}}))
            time.sleep(1)
        call = None
        for _ in range(80):  # the call is recorded in its own task after the stream closes
            db.expire_all()
            call = db.scalar(select(Call).where(Call.provider_call_id == cid))
            if call is not None and call.status == "completed" and call.analysis_status != "pending":
                break
            time.sleep(0.25)
    assert call is not None and call.status == "completed" and call.disconnection_reason == "user_hangup"
    assert call.duration_seconds >= 1 and state.load(cid)["connected"] is True
