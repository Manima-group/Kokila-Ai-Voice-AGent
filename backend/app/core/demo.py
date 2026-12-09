"""Public test demo (DEMO_PUBLIC=true).

One shared login and one shared credit pool are handed out publicly, so this module:

* blocks everything a visitor must not change (payments, sign-up, passwords, two-factor login, team, API keys,
  integrations, numbers, agents, campaigns) and hides other visitors' calls, leads and contacts;
* gives each person a small call allowance, counted against the phone number called, the browser (a random id the
  web app keeps in local storage and sends as X-Kokila-Device) and the network (IP address, per day);
* words every "you have run out" case as a demo message with Manima's contact details.

Allowances are reserved for a whole demo call (DEMO_CALL_SECONDS) when the call is placed, so they hold even if the
call's result never comes back from the voice provider.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.errors import AppError

IST = timezone(timedelta(hours=5, minutes=30))
DEVICE_HEADER = "X-Kokila-Device"
_DEVICE_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")
_PERSON_TTL = 60 * 60 * 24 * 365  # "ever", within reason
_NETWORK_TTL = 60 * 60 * 26

# Writes a demo visitor may make. Everything else that changes data is refused.
_WRITE_ALLOWED = [
    re.compile(p)
    for p in (
        r"^/api/v1/auth/(login|refresh|logout|mfa/verify)$",
        r"^/api/v1/calls/test$",
        r"^/api/v1/notifications(/.*)?$",
        r"^/api/v1/admin(/.*)?$",  # Super Admin only (checked by the endpoints themselves)
        r"^/api/v1/webhooks(/.*)?$",  # providers report calls, payments and tool calls
        r"^/api/v1/voice-engine(/.*)?$",
    )
]
# Reads that would show one visitor another visitor's calls, numbers, leads or account keys.
_READ_DENIED = [
    re.compile(p)
    for p in (
        r"^/api/v1/calls(/[^/]+(/recording)?)?$",
        r"^/api/v1/(leads|contacts|suppression|appointments|assistant|insights|audit-logs|campaigns|lead-sources|developers)(/.*)?$",
        r"^/api/v1/(public|intake)(/.*)?$",
    )
]


def contact() -> tuple[str, str]:
    s = get_settings()
    return s.demo_contact_email, s.demo_contact_phone


def _go_live() -> str:
    email, phone = contact()
    return f"To go live with your own account and credentials, contact Manima AI-Tech Solutions at {email} or {phone}."


def locked_message() -> str:
    return f"This is a test demo of Kokila, so this isn't available here. {_go_live()}"


def person_done_message() -> str:
    return f"Your demo is complete: you have used your free {get_settings().demo_person_seconds}-second test call. {_go_live()}"


def network_done_message() -> str:
    return f"Today's demo time for your network is used up. Please try again tomorrow. {_go_live()}"


def pool_empty_message() -> str:
    return f"The demo credits are used up, so new test calls are paused. {_go_live()}"


class DemoLimit(AppError):
    status_code = 403
    code = "demo_limit"


def is_public_demo() -> bool:
    s = get_settings()
    return bool(s.demo_mode and s.demo_public)


def is_blocked(method: str, path: str) -> bool:
    path = path.rstrip("/") or "/"
    if not path.startswith("/api/v1/"):
        return False
    if method in ("GET", "HEAD", "OPTIONS"):
        return method != "OPTIONS" and any(p.match(path) for p in _READ_DENIED)
    return not any(p.match(path) for p in _WRITE_ALLOWED)


def install_demo_guard(app: FastAPI) -> None:
    @app.middleware("http")
    async def demo_guard(request: Request, call_next):
        if is_public_demo():
            path = request.url.path.rstrip("/") or "/"
            if request.method == "GET" and path == "/api/v1/notifications":
                return JSONResponse({"unread": 0, "items": []})  # notifications name leads and callers
            if is_blocked(request.method, path):
                email, phone = contact()
                return JSONResponse(
                    status_code=403,
                    content={"error": {"code": "demo_locked", "message": locked_message(), "demo": {"email": email, "phone": phone}}},
                    headers={"x-kokila-error-code": "demo_locked"},
                )
        return await call_next(request)


# ---- Per-person allowance ------------------------------------------------------------------------------------------
@dataclass
class Allowance:
    person_seconds_left: int
    network_seconds_left: int

    @property
    def seconds_left(self) -> int:
        return max(0, min(self.person_seconds_left, self.network_seconds_left))


def client_ip(request: Request) -> str:
    # uvicorn runs with --proxy-headers behind Caddy, which sets X-Forwarded-For itself, so this is the visitor's IP.
    return request.client.host if request.client else "unknown"


def device_id(request: Request) -> str | None:
    d = (request.headers.get(DEVICE_HEADER) or "").strip()
    return d if _DEVICE_RE.match(d) else None


def _keys(phone: str | None, device: str | None, ip: str) -> dict[str, str]:
    day = datetime.now(IST).strftime("%Y%m%d")
    keys = {"network": f"demo:net:{ip}:{day}"}
    if phone:
        keys["phone"] = f"demo:phone:{phone}"
    if device:
        keys["device"] = f"demo:dev:{device}"
    return keys


def _used(r, key: str) -> int:
    v = r.get(key)
    return int(v) if v else 0


def allowance(phone: str | None, device: str | None, ip: str) -> Allowance:
    from app.core.ratelimit import get_redis

    s = get_settings()
    r = get_redis()
    k = _keys(phone, device, ip)
    person_used = max(_used(r, k[name]) for name in ("phone", "device") if name in k) if ("phone" in k or "device" in k) else 0
    return Allowance(
        person_seconds_left=max(0, s.demo_person_seconds - person_used),
        network_seconds_left=max(0, s.demo_network_seconds_per_day - _used(r, k["network"])),
    )


def reserve_call(phone: str, device: str | None, ip: str) -> dict[str, str]:
    """Check every allowance, then take one demo call's worth from each. Returns the keys, so a failed call can be
    given back with release(). Raises DemoLimit with the visitor-facing message when any allowance is spent."""
    from app.core.ratelimit import get_redis

    s = get_settings()
    if not device:
        raise DemoLimit("Please refresh the page and try again.", code="demo_device_missing", status_code=400)
    if not phone.startswith("+91"):
        raise DemoLimit(f"The demo can only call Indian mobile numbers (+91). {_go_live()}", code="demo_india_only", status_code=400)
    need = max(1, s.demo_call_seconds)
    r = get_redis()
    k = _keys(phone, device, ip)
    if _used(r, k["phone"]) + need > s.demo_person_seconds or _used(r, k["device"]) + need > s.demo_person_seconds:
        raise DemoLimit(person_done_message(), code="demo_person_done")
    if _used(r, k["network"]) + need > s.demo_network_seconds_per_day:
        raise DemoLimit(network_done_message(), code="demo_network_done", status_code=429)
    pipe = r.pipeline()
    for name, key in k.items():
        pipe.incrby(key, need)
        pipe.expire(key, _NETWORK_TTL if name == "network" else _PERSON_TTL)
    pipe.execute()
    return k


def release(keys: dict[str, str]) -> None:
    """Give a reserved call back (the provider refused it, so nobody was called)."""
    from app.core.ratelimit import get_redis

    need = max(1, get_settings().demo_call_seconds)
    r = get_redis()
    pipe = r.pipeline()
    for key in keys.values():
        pipe.decrby(key, need)
    pipe.execute()


def pool_left_minor(db, tenant_id) -> int:
    from app.tenants.models import Tenant

    t = db.get(Tenant, tenant_id)
    return int(t.credit_balance_minor or 0) if t else 0


def demo_call_cost_minor(db, voice_tier: str | None = "standard") -> int:
    """What one whole demo call (DEMO_CALL_SECONDS, answered) takes from the shared pool."""
    from app.credits.service import call_cost_minor, rates

    cost, _ = call_cost_minor(rates(db), connected=True, duration_seconds=get_settings().demo_call_seconds, voice_tier=voice_tier)
    return cost
