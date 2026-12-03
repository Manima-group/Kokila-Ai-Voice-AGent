"""Short-lived per-call state for the engine (Redis) and signed media-stream tokens."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from app.core.config import get_settings
from app.core.ratelimit import get_redis

CALL_TTL = 6 * 3600
IDEM_TTL = 24 * 3600
TOKEN_TTL = 120  # Plivo opens the media stream right after our answer XML


def new_call_id() -> str:
    return f"kv_{secrets.token_hex(12)}"


def _key(call_id: str) -> str:
    return f"kv:call:{call_id}"


def save(call_id: str, ctx: dict[str, Any]) -> None:
    get_redis().set(_key(call_id), json.dumps(ctx), ex=CALL_TTL)


def load(call_id: str) -> dict[str, Any] | None:
    raw = get_redis().get(_key(call_id))
    return json.loads(raw) if raw else None


def update(call_id: str, **fields: Any) -> dict[str, Any] | None:
    ctx = load(call_id)
    if ctx is None:
        return None
    ctx.update(fields)
    save(call_id, ctx)
    return ctx


def claim_idempotency(key: str, call_id: str) -> str | None:
    """Reserve `key` for `call_id`. Returns the call id that already holds the key, or None if we got it."""
    r = get_redis()
    if r.set(f"kv:idem:{key}", call_id, nx=True, ex=IDEM_TTL):
        return None
    existing = r.get(f"kv:idem:{key}")
    return existing.decode() if isinstance(existing, bytes) else existing


def release_idempotency(key: str) -> None:
    get_redis().delete(f"kv:idem:{key}")


def mark_once(call_id: str, what: str) -> bool:
    """True the first time `what` happens for this call (e.g. the final event was emitted)."""
    return bool(get_redis().set(f"kv:once:{call_id}:{what}", "1", nx=True, ex=CALL_TTL))


def _secret() -> bytes:
    s = get_settings().voice_engine_secret
    if not s:
        raise RuntimeError("VOICE_ENGINE_SECRET not configured")
    return s.encode()


def stream_token(call_id: str, now: float | None = None) -> str:
    exp = int((now or time.time()) + TOKEN_TTL)
    sig = hmac.new(_secret(), f"{call_id}.{exp}".encode(), hashlib.sha256).digest()
    return f"{exp}.{base64.urlsafe_b64encode(sig).decode().rstrip('=')}"


def valid_stream_token(call_id: str, token: str | None, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    exp_s, _, sig = token.partition(".")
    if not exp_s.isdigit() or int(exp_s) < (now or time.time()):
        return False
    expected = base64.urlsafe_b64encode(hmac.new(_secret(), f"{call_id}.{exp_s}".encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return hmac.compare_digest(expected, sig)
