"""Plivo callbacks for Kokila Voice: answer (start the media stream), hangup, and live transfer to a human."""

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.core.ratelimit import webhook_rate_limit
from app.voice_engine import events, plivo, state

log = logging.getLogger("kokila.voice_engine")
router = APIRouter(prefix="/voice-engine/plivo", tags=["voice-engine"], dependencies=[Depends(webhook_rate_limit)])


def _xml(body: str) -> Response:
    return Response(content=body, media_type="application/xml")


async def _verified_form(request: Request) -> dict[str, str]:
    """Plivo signs the public URL it called plus the posted form fields (Signature V3)."""
    s = get_settings()
    form = {k: str(v) for k, v in (await request.form()).items()}
    url = s.public_base_url.rstrip("/") + request.url.path + (f"?{request.url.query}" if request.url.query else "")
    ok = plivo.valid_signature_v3(
        s.plivo_auth_token,
        url,
        request.headers.get("x-plivo-signature-v3-nonce"),
        request.headers.get("x-plivo-signature-v3"),
        form,
    )
    if not ok:
        raise Unauthorized("Invalid Plivo signature", code="invalid_signature")
    return form


def stream_url(call_id: str) -> str:
    base = get_settings().voice_engine_ws_url.rstrip("/")
    return f"{base}/ws/{call_id}?t={state.stream_token(call_id)}"


def _answer(call_id: str | None, form: dict[str, str]) -> str:
    plivo_uuid = form.get("CallUUID", "")
    if call_id:  # outbound call we placed
        ctx = state.update(call_id, plivo_call_uuid=plivo_uuid)
        if ctx is None:
            return plivo.hangup_xml()
    else:  # someone called a Kokila number
        decision = events.inbound_decision(form.get("From"), form.get("To"))
        if not decision.get("override_agent_id"):
            return plivo.hangup_xml()
        call_id = state.new_call_id()
        state.save(
            call_id,
            {
                "direction": "inbound",
                "agent": decision["override_agent_id"],
                "from": events.e164(form.get("From")),
                "to": events.e164(form.get("To")),
                "metadata": decision.get("metadata") or {},
                "variables": decision.get("dynamic_variables") or {},
                "plivo_call_uuid": plivo_uuid,
            },
        )
    if plivo_uuid:
        state.get_redis().set(f"kv:plivo:{plivo_uuid}", call_id, ex=state.CALL_TTL)
    return plivo.stream_xml(stream_url(call_id))


@router.post("/answer")
async def answer(request: Request, cid: str | None = None) -> Response:
    form = await _verified_form(request)
    return _xml(await run_in_threadpool(_answer, cid, form))


def _hangup(call_id: str | None, form: dict[str, str]) -> None:
    if not call_id and form.get("CallUUID"):
        raw = state.get_redis().get(f"kv:plivo:{form['CallUUID']}")
        call_id = raw.decode() if isinstance(raw, bytes) else raw
    if not call_id:
        return
    ctx = state.load(call_id)
    if ctx is None or ctx.get("connected"):
        return  # the voice service reports connected calls itself, with the transcript
    if state.mark_once(call_id, "ended"):
        events.emit(call_id, ctx, "call_ended", call_status="ended", disconnection_reason=plivo.disconnection_reason(form), duration_ms=0)


@router.post("/hangup")
async def hangup(request: Request, cid: str | None = None) -> Response:
    form = await _verified_form(request)
    await run_in_threadpool(_hangup, cid, form)
    return Response(status_code=204)


def _transfer(call_id: str) -> str:
    ctx = state.load(call_id) or {}
    number = ctx.get("transfer_to")
    if not number:
        return plivo.hangup_xml("hangup")
    ours = ctx.get("from") if ctx.get("direction") == "outbound" else ctx.get("to")
    return plivo.dial_xml(number, caller_id=ours)


@router.post("/transfer")
async def transfer(request: Request, cid: str) -> Response:
    await _verified_form(request)
    return _xml(await run_in_threadpool(_transfer, cid))
