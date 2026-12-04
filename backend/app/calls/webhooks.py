"""Signed provider webhooks: call events, inbound routing, and agent tool calls."""

import json
import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.models import Agent
from app.billing.service import check_call_allowed
from app.calls.service import EventRejected, apply_event, ensure_call
from app.calls.tools import execute_tool
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, Unauthorized
from app.core.phone import try_normalize
from app.core.ratelimit import webhook_rate_limit
from app.core.security import decrypt_secret
from app.db.session import SessionLocal
from app.integrations.models import WebhookEvent
from app.telephony.models import PhoneNumber, ProviderAccount
from app.tenants.models import Tenant
from app.voice.base import VoiceProvider
from app.voice.registry import get_provider

log = logging.getLogger("kokila.webhooks")
router = APIRouter(prefix="/webhooks", tags=["webhooks"], dependencies=[Depends(webhook_rate_limit)])
SIG_HEADER = "x-retell-signature"
VOICE_PROVIDERS = ("retell", "mock", "kokila", "sarvam")


def _provider_for(db: Session, provider: str, account_id: uuid.UUID | None) -> tuple[VoiceProvider, str]:
    if provider not in VOICE_PROVIDERS:
        raise NotFound("Unknown provider")
    if account_id is None:
        return get_provider(provider), f"{provider}:platform"
    acct = db.get(ProviderAccount, account_id)
    if acct is None or acct.provider != provider or acct.status != "active":
        raise NotFound("Unknown provider account")
    return get_provider(provider, decrypt_secret(acct.encrypted_api_key)), f"{provider}:{acct.id}"


def _verified_payload(provider: VoiceProvider, raw: bytes, signature: str | None) -> dict:
    body = raw.decode("utf-8", errors="strict")
    if not provider.verify_webhook(body, signature):
        raise Unauthorized("Invalid webhook signature", code="invalid_signature")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise AppError("Malformed JSON", code="malformed_payload")
    if not isinstance(payload, dict):
        raise AppError("Malformed payload", code="malformed_payload")
    return payload


def _handle_inbound(db: Session, provider: VoiceProvider, route_key: str, payload: dict) -> dict:
    ev = provider.normalize_event(payload)
    to_number = try_normalize(ev.to_number)
    number = (
        db.scalar(select(PhoneNumber).where(PhoneNumber.route_key == route_key, PhoneNumber.e164 == to_number, PhoneNumber.status == "active"))
        if to_number
        else None
    )
    if number is None or number.rental_status == "overdue":
        return {"call_inbound": {}}
    if number.inbound_agent_id is None:
        number_agent = _callback_agent(db, number, ev)
        if number_agent is None:
            return {"call_inbound": {}}
        return _answer(db, number, number_agent, ev, callback=True)
    return _answer(db, number, db.get(Agent, number.inbound_agent_id), ev, callback=False)


def _callback_agent(db: Session, number: PhoneNumber, ev) -> Agent | None:
    """A lead ringing back the number an agent called them from reaches that same agent (smart follow-ups)."""
    from datetime import timedelta

    from app.telephony.models import Call

    tenant = db.get(Tenant, number.tenant_id)
    if tenant is None or not smart_followups_on(tenant):
        return None
    caller = try_normalize(ev.from_number)
    if not caller:
        return None
    last = db.scalar(
        select(Call)
        .where(
            Call.tenant_id == number.tenant_id,
            Call.direction == "outbound",
            Call.phone_number_id == number.id,
            Call.to_number == caller,
            Call.created_at >= datetime.now(UTC) - timedelta(days=30),
        )
        .order_by(Call.created_at.desc())
        .limit(1)
    )
    return db.get(Agent, last.agent_id) if last and last.agent_id else None


def smart_followups_on(tenant: Tenant) -> bool:
    return bool((tenant.settings or {}).get("smart_followups", True))


def _answer(db: Session, number: PhoneNumber, agent: Agent | None, ev, *, callback: bool) -> dict:
    tenant = db.get(Tenant, number.tenant_id)
    if tenant is None or tenant.status != "active" or agent is None or agent.status != "published" or not agent.provider_agent_id:
        return {"call_inbound": {}}
    from app.platform.entitlements import has as has_capability

    if not has_capability(db, tenant.id, "voice.inbound"):
        log.warning("inbound call blocked: voice.inbound not enabled")
        return {"call_inbound": {}}
    try:
        check_call_allowed(db, tenant.id)
    except AppError as exc:
        log.warning("inbound call blocked by entitlement: %s", exc.code)
        return {"call_inbound": {}}
    from app.campaigns.service import caller_memory
    from app.contacts.models import Contact

    memory = {"customer_name": "", "previous_call_summary": "", "previous_call_outcome": ""}
    caller = try_normalize(ev.from_number)
    if caller and smart_followups_on(tenant):
        contact = db.scalar(select(Contact).where(Contact.tenant_id == tenant.id, Contact.phone_e164 == caller))
        if contact is not None:
            memory = caller_memory(db, tenant.id, contact)
    return {
        "call_inbound": {
            "override_agent_id": agent.provider_agent_id,
            "dynamic_variables": {"company_name": tenant.name, **memory},
            "metadata": {"kokila_tenant_id": str(tenant.id), "kokila_phone_number_id": str(number.id), "kokila_callback": "1" if callback else "0"},
        }
    }


def process_stored_event(db: Session, event_id: uuid.UUID) -> str:
    """Process a persisted WebhookEvent (used inline and by the retry worker)."""
    we = db.get(WebhookEvent, event_id)
    if we is None or we.status in ("processed", "ignored"):
        return "skipped"
    provider_name, route_key = we.source, we.payload.get("_route_key", f"{we.source}:platform")
    provider = get_provider(provider_name) if provider_name == "mock" or route_key.endswith(":platform") else None
    if provider is None:
        acct = db.get(ProviderAccount, uuid.UUID(route_key.split(":", 1)[1]))
        provider = get_provider(provider_name, decrypt_secret(acct.encrypted_api_key)) if acct else get_provider(provider_name)
    we.attempts += 1
    try:
        ev = provider.normalize_event(we.payload)
        call, _ = apply_event(db, provider_name, route_key, ev, is_mock=provider_name == "mock")
        we.tenant_id, we.status, we.processed_at, we.error = call.tenant_id, "processed", datetime.now(UTC), None
        db.commit()
        return "processed"
    except EventRejected as exc:
        db.rollback()
        we = db.get(WebhookEvent, event_id)
        assert we is not None
        we.status, we.error = "ignored", str(exc)
        db.commit()
        return "ignored"
    except Exception as exc:  # noqa: BLE001 - durable retry via worker
        db.rollback()
        log.exception("webhook processing failed")
        we = db.get(WebhookEvent, event_id)
        assert we is not None
        we.status, we.error = "failed", f"{exc.__class__.__name__}: {str(exc)[:400]}"
        we.attempts += 1
        db.commit()
        return "failed"


Credentials = str | None | dict[str, dict[str, str]]


def _signature(provider: VoiceProvider, credentials: Credentials) -> str | None:
    """Request credentials are passed as {"headers", "query"}; each provider picks what it signs with."""
    if isinstance(credentials, dict):
        return provider.signature_from(credentials.get("headers", {}), credentials.get("query", {}))
    return credentials


def _credentials(request: Request) -> dict[str, dict[str, str]]:
    return {"headers": {k.lower(): v for k, v in request.headers.items()}, "query": dict(request.query_params)}


def receive(provider_name: str, account_id: uuid.UUID | None, raw: bytes, signature: Credentials) -> dict:
    """Verify, store durably, dedupe and apply one provider event (or answer a call_inbound)."""
    return _receive(provider_name, account_id, raw, signature)


def _receive(provider_name: str, account_id: uuid.UUID | None, raw: bytes, signature: Credentials) -> dict:
    with SessionLocal() as db:
        provider, route_key = _provider_for(db, provider_name, account_id)
        payload = _verified_payload(provider, raw, _signature(provider, signature))
        if payload.get("event") == "call_inbound":
            return _handle_inbound(db, provider, route_key, payload)
        try:
            ev = provider.normalize_event(payload)
        except ValueError as exc:
            raise AppError(f"Malformed event: {exc}", code="malformed_payload")
        we = WebhookEvent(source=provider_name, dedupe_key=ev.dedupe_key, event_type=ev.event_type, payload={**payload, "_route_key": route_key})
        db.add(we)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {"status": "duplicate"}
        return {"status": process_stored_event(db, we.id)}


# ---- Sarvam agents calling back into Kokila (context at call start, live tools) --------------------------------------
def _tool_key_ok(request: Request) -> None:
    import hmac

    from app.voice.providers.sarvam import tool_key

    if get_settings().voice_provider != "sarvam" and not get_settings().sarvam_webhook_secret:
        raise NotFound("Not found")
    sent = request.headers.get("x-kokila-tool-key") or ""
    if not sent or not hmac.compare_digest(sent, tool_key()):
        raise Unauthorized("Invalid tool key", code="invalid_signature")


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise AppError("Malformed JSON", code="malformed_payload")
    if not isinstance(body, dict):
        raise AppError("Malformed payload", code="malformed_payload")
    return body


CLOSED_LINE = {
    "kokila_available": "no",
    "kokila_company": "",
    "kokila_language": "English",
    "kokila_tools": "",
    "kokila_transfer_number": "",
    "kokila_tool_token": "",
    "kokila_greeting": "Sorry, this number cannot take calls right now. Please try again later.",
    "kokila_instructions": "Politely say, in English and Hindi, that this number cannot take calls right now, then end the call.",
}


def sarvam_line_context(line: str, line_token: str, phone: str | None) -> dict:
    """Variables for an incoming call on a rented line: the workspace's published inbound agent, or a closed line."""
    import hmac

    from app.platform.entitlements import has as has_capability
    from app.voice.providers.sarvam import agent_variables
    from app.voice.providers.sarvam import line_token as expected_token

    e164 = try_normalize(line)
    if not e164 or not hmac.compare_digest(line_token or "", expected_token(e164)):
        raise Unauthorized("Invalid line token", code="invalid_signature")
    with SessionLocal() as db:
        number = db.scalar(select(PhoneNumber).where(PhoneNumber.route_key == "sarvam:platform", PhoneNumber.e164 == e164, PhoneNumber.status == "active"))
        if number is None or number.rental_status == "overdue":
            return dict(CLOSED_LINE)
        tenant = db.get(Tenant, number.tenant_id)
        ev = type("Ev", (), {"from_number": phone})()
        agent = db.get(Agent, number.inbound_agent_id) if number.inbound_agent_id else _callback_agent(db, number, ev)
        if tenant is None or tenant.status != "active" or agent is None or agent.status != "published":
            return dict(CLOSED_LINE)
        if not has_capability(db, tenant.id, "voice.inbound"):
            return dict(CLOSED_LINE)
        try:
            check_call_allowed(db, tenant.id)
        except AppError:
            return dict(CLOSED_LINE)  # out of credits / plan limits: the line stays closed
        variables, _ = agent_variables(db, tenant, agent)
        memory = {"customer_name": "", "previous_call_summary": "", "previous_call_outcome": ""}
        caller = try_normalize(phone)
        if caller and smart_followups_on(tenant):
            from app.campaigns.service import caller_memory
            from app.contacts.models import Contact

            contact = db.scalar(select(Contact).where(Contact.tenant_id == tenant.id, Contact.phone_e164 == caller))
            if contact is not None:
                memory = caller_memory(db, tenant.id, contact)
        return {"kokila_available": "yes", **variables, **memory}


@router.post("/sarvam/context")
async def sarvam_context(request: Request) -> dict:
    _tool_key_ok(request)
    body = await _json(request)
    return await run_in_threadpool(sarvam_line_context, str(body.get("line") or ""), str(body.get("line_token") or ""), body.get("phone"))


def sarvam_tool(tool: str, body: dict) -> dict:
    from app.agents.models import AgentVersion
    from app.calls.tools import run_external_tool
    from app.voice.providers.sarvam import read_tool_token

    ref = read_tool_token(body.get("token"))
    if ref is None:
        raise Unauthorized("Invalid or expired call token", code="invalid_signature")
    phone = try_normalize(str(body.get("phone") or ""))
    if phone is None:
        raise AppError("phone is not a valid phone number", code="invalid_phone", status_code=422)
    with SessionLocal() as db:
        tenant_id, agent = uuid.UUID(ref[0]), db.get(Agent, uuid.UUID(ref[1]))
        if agent is None or agent.tenant_id != tenant_id:
            raise NotFound("Unknown agent")
        version = db.get(AgentVersion, agent.published_version_id) if agent.published_version_id else None
        allowed = set((version.config if version else {}).get("allowed_tools", [])) | {"record_opt_out"}
        if tool not in allowed:
            return {"status": "error", "message": "This action is not available. Offer a human follow-up."}
        skip = {"token", "phone", "interaction_id"}
        args = {k: v for k, v in body.items() if k not in skip and isinstance(v, str | int | float)}
        interaction_id = str(body.get("interaction_id") or "")[:120] or None
        result = run_external_tool(db, tenant_id, tool, phone, args, source="voice_agent", interaction_id=interaction_id)
        db.commit()
        return result


@router.post("/sarvam/tools/{tool}")
async def sarvam_tool_call(tool: str, request: Request) -> dict:
    _tool_key_ok(request)
    body = await _json(request)
    return await run_in_threadpool(sarvam_tool, tool, body)


@router.post("/{provider}")
async def provider_webhook(provider: str, request: Request) -> dict:
    raw = await request.body()
    return await run_in_threadpool(_receive, provider, None, raw, _credentials(request))


@router.post("/{provider}/accounts/{account_id}")
async def provider_account_webhook(provider: str, account_id: uuid.UUID, request: Request) -> dict:
    raw = await request.body()
    return await run_in_threadpool(_receive, provider, account_id, raw, _credentials(request))


def run_tool(db: Session, provider_name: str, provider: VoiceProvider, route_key: str, call_obj: object, tool: str, args: object) -> dict:
    """Execute an agent tool for a verified call payload (shared by Retell tool webhooks and Kokila Voice)."""
    if not isinstance(call_obj, dict):
        raise AppError("Missing call", code="malformed_payload")
    ev = provider.normalize_event({"event": "tool_call", "call": call_obj})
    try:
        call = ensure_call(db, provider_name, route_key, ev, is_mock=provider_name == "mock")
    except EventRejected as exc:
        raise AppError(str(exc), code="unknown_call", status_code=404)
    result = execute_tool(db, call, tool, args if isinstance(args, dict) else {})
    db.commit()
    return result


def _tool(provider_name: str, tool: str, raw: bytes, signature: str | None) -> dict:
    with SessionLocal() as db:
        provider, route_key = _provider_for(db, provider_name, None)
        payload = _verified_payload(provider, raw, signature)
        return run_tool(db, provider_name, provider, route_key, payload.get("call"), tool, payload.get("args") or {})


@router.post("/{provider}/tools/{tool}")
async def tool_call(provider: str, tool: str, request: Request) -> dict:
    raw = await request.body()
    return await run_in_threadpool(_tool, provider, tool, raw, request.headers.get(SIG_HEADER))
