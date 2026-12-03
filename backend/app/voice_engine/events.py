"""Turn engine activity into Retell-shaped, signed events and push them through Kokila's webhook pipeline."""

import logging
from typing import Any

from app.core.phone import try_normalize
from app.db.session import SessionLocal
from app.voice.registry import get_provider

log = logging.getLogger("kokila.voice_engine")
PROVIDER = "kokila"
ROUTE_KEY = "kokila:platform"


def e164(raw: str | None) -> str | None:
    """Plivo sends numbers as digits without '+' (e.g. 919876543210)."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.isdigit() and len(raw) > 10:
        raw = f"+{raw}"
    return try_normalize(raw) or raw


def call_object(call_id: str, ctx: dict[str, Any], **fields: Any) -> dict[str, Any]:
    obj = {
        "call_id": call_id,
        "agent_id": ctx.get("agent"),
        "direction": ctx.get("direction"),
        "from_number": ctx.get("from"),
        "to_number": ctx.get("to"),
        "metadata": ctx.get("metadata") or {},
    }
    obj.update({k: v for k, v in fields.items() if v is not None})
    return obj


def emit(call_id: str, ctx: dict[str, Any], event: str, **fields: Any) -> dict:
    """Sign and process one event in-process (same path as an HTTP webhook: verified, stored, deduped)."""
    from app.calls.webhooks import receive
    from app.voice.providers.kokila import KokilaVoiceProvider

    provider = get_provider(PROVIDER)
    assert isinstance(provider, KokilaVoiceProvider)
    body, sig = provider.signed({"event": event, "call": call_object(call_id, ctx, **fields)})
    result = receive(PROVIDER, None, body.encode(), sig)
    if result.get("status") not in ("processed", "duplicate"):
        log.warning("engine event %s for %s: %s", event, call_id, result.get("status"))
    return result


def inbound_decision(from_raw: str | None, to_raw: str | None) -> dict:
    """Ask Kokila who answers a number (same rules as Retell inbound: number mapping, agent, entitlements, memory)."""
    from app.calls.webhooks import _handle_inbound

    payload = {"event": "call_inbound", "call_inbound": {"from_number": e164(from_raw), "to_number": e164(to_raw)}}
    with SessionLocal() as db:
        return _handle_inbound(db, get_provider(PROVIDER), ROUTE_KEY, payload).get("call_inbound") or {}


def run_tool(call_id: str, ctx: dict[str, Any], tool: str, args: dict) -> dict:
    from app.calls.webhooks import run_tool as _run
    from app.core.errors import AppError

    with SessionLocal() as db:
        try:
            return _run(db, PROVIDER, get_provider(PROVIDER), ROUTE_KEY, call_object(call_id, ctx), tool, args)
        except AppError as exc:
            log.warning("tool %s failed for %s: %s", tool, call_id, exc)
            return {"status": "error", "message": "That action failed. Offer a human follow-up."}
