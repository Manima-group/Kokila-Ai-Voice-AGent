"""Kokila number store (VOICE_PROVIDER=sarvam): Manima stocks numbers, workspaces rent them in Kokila.

Workspaces never deal with Sarvam. Renting a number charges the first 30 days from credits (prepaid workspaces),
and Kokila itself creates, pauses, resumes and deletes the Sarvam inbound deployment that answers the number.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, Conflict, NotFound
from app.telephony.models import PhoneNumber, PlatformNumber
from app.tenants.models import Tenant
from app.voice.base import ProviderError, customer_error

log = logging.getLogger("kokila.store")


def monthly_fee(db: Session, pn: PlatformNumber) -> int:
    from app.credits.service import rates

    return pn.monthly_fee_minor if pn.monthly_fee_minor is not None else rates(db)["number_monthly_minor"]


def _client():
    from app.voice.providers.sarvam import SarvamVoiceProvider

    SarvamVoiceProvider.require_configured()
    return SarvamVoiceProvider().client


def _line_app(pn: PlatformNumber) -> tuple[str, int]:
    s = get_settings()
    if pn.line_app_id and pn.line_app_version:
        return pn.line_app_id, pn.line_app_version
    return s.sarvam_runtime_app_id, s.sarvam_runtime_app_version


def _should_answer(db: Session, number: PhoneNumber | None) -> bool:
    if number is None or number.status != "active" or number.inbound_agent_id is None or number.rental_status == "overdue":
        return False
    tenant = db.get(Tenant, number.tenant_id)
    return bool(tenant and tenant.status == "active")


def sync_line(db: Session, pn: PlatformNumber) -> None:
    """Make Sarvam's inbound deployment for this number match Kokila (answer, or stay paused). Raises ProviderError."""
    from app.voice.providers.sarvam import webhook_config

    number = db.get(PhoneNumber, pn.phone_number_id) if pn.phone_number_id else None
    answer = pn.status == "assigned" and _should_answer(db, number)
    if not answer and not pn.deployment_id:
        return
    client = _client()
    app_id, version = _line_app(pn)
    try:
        if answer and not pn.deployment_id:
            d = client.create_deployment(
                {
                    "name": f"kokila-{re.sub(r'\D', '', pn.e164)}",
                    "description": "Managed by Kokila. Do not edit in Sarvam.",
                    "app_id": app_id,
                    "app_version": version,
                    "connection_configs": [{"connection_id": pn.connection_id or get_settings().sarvam_connection_id, "phone_numbers": [pn.e164]}],
                    "webhook_config": webhook_config({"kokila_line": pn.e164}),
                }
            )
            pn.deployment_id, pn.deployment_status = str(d["deployment_id"]), d.get("status") or "active"
        elif answer:
            assert pn.deployment_id
            client.update_deployment(pn.deployment_id, {"app_version": version})
            if pn.deployment_status != "active":
                client.set_deployment_status(pn.deployment_id, "resume")
            pn.deployment_status = "active"
        elif pn.deployment_status != "paused":
            assert pn.deployment_id
            client.set_deployment_status(pn.deployment_id, "pause")
            pn.deployment_status = "paused"
        pn.sync_error = None
    except ProviderError as exc:
        pn.sync_error = str(exc)[:500]
        raise


def sync_line_for(db: Session, number: PhoneNumber, *, strict: bool = True) -> None:
    db.flush()
    pn = db.scalar(select(PlatformNumber).where(PlatformNumber.phone_number_id == number.id))
    if pn is None:
        return
    try:
        sync_line(db, pn)
    except ProviderError as exc:
        if strict:
            raise AppError(customer_error(exc, "update this line"), code="provider_error", status_code=502)
        log.warning("line sync failed for %s: %s", pn.id, exc)


def rent(
    db: Session, tenant_id: uuid.UUID, store_id: uuid.UUID, *, label: str | None, inbound_agent_id: uuid.UUID | None, outbound_enabled: bool
) -> PhoneNumber:
    from app.credits.service import InsufficientCredits, apply_entry, is_prepaid

    pn = db.scalar(select(PlatformNumber).where(PlatformNumber.id == store_id).with_for_update())
    if pn is None or pn.status != "available":
        raise NotFound("This number is no longer available", code="number_unavailable")
    fee = monthly_fee(db, pn)
    now = datetime.now(UTC)
    number = PhoneNumber(
        tenant_id=tenant_id,
        provider=pn.provider,
        route_key=f"{pn.provider}:platform",
        e164=pn.e164,
        label=label,
        number_type=pn.number_type,
        inbound_agent_id=inbound_agent_id,
        outbound_enabled=outbound_enabled,
        monthly_fee_minor=fee or None,
    )
    db.add(number)
    db.flush()
    if fee and is_prepaid(db, tenant_id):
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or int(tenant.credit_balance_minor or 0) < fee:
            raise InsufficientCredits(f"Renting this number needs ₹{fee / 100:.2f} in credits for the first 30 days. Add credits to continue.")
        apply_entry(db, tenant_id, "number_rental", -fee, f"number:{number.id}:{now:%Y-%m-%d}", f"Phone number {pn.e164} · 30 days")
        number.paid_until = now + timedelta(days=30)
    pn.status, pn.tenant_id, pn.phone_number_id = "assigned", tenant_id, number.id
    db.flush()
    sync_line_for(db, number)
    return number


def release(db: Session, number: PhoneNumber) -> None:
    pn = db.scalar(select(PlatformNumber).where(PlatformNumber.phone_number_id == number.id).with_for_update())
    if pn is None:
        raise Conflict("This number was not rented from the Kokila number store", code="not_store_number")
    if pn.deployment_id:
        try:
            _client().delete_deployment(pn.deployment_id)
        except ProviderError as exc:
            raise AppError(customer_error(exc, "release this line"), code="provider_error", status_code=502)
    pn.status, pn.tenant_id, pn.phone_number_id, pn.deployment_id, pn.deployment_status, pn.sync_error = "available", None, None, None, None, None
    db.delete(number)


# ---- Super Admin setup help --------------------------------------------------------------------------------------
RUNTIME_INSTRUCTIONS = """You are {{kokila_company}}'s voice assistant, speaking {{kokila_language}}.
Follow these instructions exactly; they come from the business's Kokila agent:

{{kokila_instructions}}

Before you end the call, set call_outcome to one of: interested, qualified, not_interested, callback_requested,
appointment_requested, appointment_confirmed, do_not_call, voicemail, human_transfer. Set call_summary to one or two
sentences and sentiment to positive, neutral or negative. Only use the tools listed in {{kokila_tools}} (record_opt_out
is always allowed)."""

TOOLS = {
    "capture_lead": "Save the caller's name and requirement once they share them (name, interest, budget, timeline).",
    "check_availability": "Check free appointment slots for a date (date as YYYY-MM-DD).",
    "book_appointment": "Book an appointment the caller agreed to (start as ISO date-time, name, purpose).",
    "record_opt_out": "The caller does not want to be called again.",
    "request_human_transfer": "The caller wants a human; record the request and reason.",
}


def runtime_setup(base_url: str) -> dict:
    """What Manima builds once in Sarvam (by hand or with Claude through Sarvam's MCP server)."""
    from app.voice.providers.sarvam import tool_key

    tools = [
        {
            "name": name,
            "description": desc,
            "method": "POST",
            "url": f"{base_url}/api/v1/webhooks/sarvam/tools/{name}",
            "headers": {"X-Kokila-Tool-Key": "<secret KOKILA_TOOL_KEY>"},
            "body": {"token": "{{kokila_tool_token}}", "phone": "@User Identifier", "interaction_id": "@Interaction ID", "...": "tool arguments"},
        }
        for name, desc in TOOLS.items()
    ]
    return {
        "agent_name": "kokila-runtime",
        "instructions": RUNTIME_INSTRUCTIONS,
        "initial_message": "{{kokila_greeting}}",
        "agent_variables": [
            "kokila_instructions",
            "kokila_greeting",
            "kokila_company",
            "kokila_language",
            "kokila_tools",
            "kokila_transfer_number",
            "kokila_tool_token",
        ],
        # Filled by Sarvam after each call (update_post_interaction) and read back by Kokila from the call webhook:
        # outcome moves the lead's stage, customer_name names the contact, the rest land in the lead's details.
        "post_call_variables": {
            "outcome": "enum: interested | qualified | not_interested | callback_requested | appointment_requested | "
            "appointment_confirmed | voicemail | human_transfer | do_not_call",
            "customer_name": "caller's name",
            "interest": "what the caller wants, in English",
            "budget": "amount mentioned",
            "timeline": "when they need it",
            "callback_at": "ISO 8601 India time, if a callback was asked for",
            "sentiment": "enum: positive | neutral | negative",
            "call_summary": "1-2 line summary",
        },
        "tools": tools,
        "workspace_secret": {"name": "KOKILA_TOOL_KEY", "value": tool_key()},
    }


def line_setup(base_url: str, pn: PlatformNumber) -> dict:
    """The per-number Sarvam agent: a clone of kokila-runtime whose on_start tool fetches the renting workspace's agent."""
    from app.voice.providers.sarvam import line_token

    return {
        "agent_name": f"kokila-line-{re.sub(r'\D', '', pn.e164)}",
        "clone_of": "kokila-runtime",
        "on_start_tool": {
            "name": "kokila_context",
            "when": "on_start",
            "method": "POST",
            "url": f"{base_url}/api/v1/webhooks/sarvam/context",
            "headers": {"X-Kokila-Tool-Key": "<secret KOKILA_TOOL_KEY>"},
            "body": {"line": pn.e164, "line_token": line_token(pn.e164), "phone": "@User Identifier", "interaction_id": "@Interaction ID"},
            "save_reply_into_variables": [
                "kokila_instructions",
                "kokila_greeting",
                "kokila_company",
                "kokila_language",
                "kokila_tools",
                "kokila_transfer_number",
                "kokila_tool_token",
                "customer_name",
                "previous_call_summary",
            ],
        },
    }
