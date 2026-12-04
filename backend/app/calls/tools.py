"""Server-side implementations of agent tools. Arguments come from an LLM and are treated as untrusted."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.models import Agent, AgentVersion
from app.appointments.service import available_slots, book, default_connection
from app.contacts.models import Contact, Lead, LeadActivity
from app.contacts.service import suppress
from app.core.errors import AppError
from app.integrations.outbox import emit
from app.telephony.models import Call


def _s(args: dict, key: str, maxlen: int = 300) -> str | None:
    v = args.get(key)
    if v is None:
        return None
    return str(v).strip()[:maxlen] or None


def _allowed(db: Session, call: Call, tool: str) -> bool:
    if not call.agent_id:
        return False
    agent = db.get(Agent, call.agent_id)
    if not agent or agent.tenant_id != call.tenant_id:
        return False
    version = db.get(AgentVersion, call.agent_version_id or agent.published_version_id) if (call.agent_version_id or agent.published_version_id) else None
    return bool(version and tool in version.config.get("allowed_tools", []))


@dataclass
class ToolContext:
    """Who a tool runs for. `call` is set for calls Kokila carries; external agents (e.g. Sarvam) have none."""

    tenant_id: uuid.UUID
    contact: Contact | None
    call: Call | None = None
    lead_source: str = "inbound_call"
    idem_scope: str = ""
    note: str = "Details captured by voice agent"


def _lead(db: Session, ctx: ToolContext, contact: Contact) -> Lead:
    lead = db.scalar(select(Lead).where(Lead.tenant_id == ctx.tenant_id, Lead.contact_id == contact.id).order_by(Lead.created_at.desc()))
    if lead is None:
        lead = Lead(tenant_id=ctx.tenant_id, contact_id=contact.id, source=ctx.lead_source[:30], qualification={})
        db.add(lead)
        db.flush()
    return lead


def execute_tool(db: Session, call: Call, name: str, args: dict) -> dict:
    if name not in ("record_opt_out",) and not _allowed(db, call, name):
        # Opt-out is always honoured, even if not configured on the agent.
        return {"status": "error", "message": "This action is not available. Offer a human follow-up."}
    contact = db.get(Contact, call.contact_id) if call.contact_id else None
    ctx = ToolContext(call.tenant_id, contact, call, lead_source=f"{call.direction}_call", idem_scope=f"call:{call.id}")
    return run_tool(db, ctx, name, args)


def run_tool(db: Session, ctx: ToolContext, name: str, args: dict) -> dict:
    """Tool logic shared by Kokila-carried calls and external agents. Callers decide whether the tool is allowed."""
    if not isinstance(args, dict):
        args = {}
    call, contact, tenant_id = ctx.call, ctx.contact, ctx.tenant_id
    call_id = call.id if call else None

    if name == "record_opt_out":
        if contact:
            suppress(db, tenant_id, contact.phone_e164, "opt_out", "voice_agent")
        if call:
            call.outcome = "do_not_call"
        emit(db, tenant_id, "contact.opted_out", {"call_id": str(call_id)} if call_id else {"contact_id": str(contact.id) if contact else None})
        return {"status": "opted_out", "message": "The number has been removed from future calls."}

    if name == "check_availability":
        try:
            day = date.fromisoformat(_s(args, "date", 10) or "")
        except ValueError:
            return {"status": "error", "message": "Please ask for the date again (YYYY-MM-DD)."}
        if day > datetime.now(UTC).date() + timedelta(days=90):
            return {"status": "error", "message": "Bookings are only available up to 90 days ahead."}
        try:
            conn = default_connection(db, tenant_id)
            slots = available_slots(db, conn, day)
        except AppError as exc:
            return {"status": "unavailable", "message": "Booking is not available right now. Offer a callback.", "code": exc.code}
        except Exception:  # noqa: BLE001 - external calendar down
            return {"status": "unavailable", "message": "The calendar is unavailable. Offer a callback."}
        return {"status": "ok", "timezone": conn.timezone, "slots": [s.isoformat() for s in slots[:8]]}

    if contact is None:
        return {"status": "error", "message": "Caller number unavailable; offer a human follow-up."}

    if name == "capture_lead":
        if _s(args, "name") and not contact.name:
            contact.name = _s(args, "name", 200)
        email = _s(args, "email", 320)
        if email and "@" in email and not contact.email:
            contact.email = email
        lead = _lead(db, ctx, contact)
        lead.qualification = {**(lead.qualification or {}), **{k: _s(args, k) for k in ("interest", "budget", "timeline") if _s(args, k)}}
        db.add(LeadActivity(tenant_id=tenant_id, lead_id=lead.id, kind="note", body=ctx.note, call_id=call_id))
        return {"status": "saved", "lead_id": str(lead.id)}

    if name == "book_appointment":
        raw = _s(args, "start", 40) or ""
        try:
            start = datetime.fromisoformat(raw)
        except ValueError:
            return {"status": "error", "message": "Invalid time; check availability again."}
        if _s(args, "name") and not contact.name:
            contact.name = _s(args, "name", 200)
        lead = _lead(db, ctx, contact)
        try:
            appt = book(
                db,
                tenant_id,
                start=start,
                title=f"{_s(args, 'purpose', 120) or 'Appointment'} - {contact.name or contact.phone_e164}",
                idempotency_key=f"{ctx.idem_scope}:{start.isoformat()}",
                contact_id=contact.id,
                lead_id=lead.id,
                call_id=call_id,
            )
        except AppError as exc:
            return {"status": "not_booked", "reason": exc.code, "message": "That slot could not be booked. Offer another slot."}
        if appt.status == "confirmed":
            if call:
                call.outcome = "appointment_confirmed"
            return {"status": "confirmed", "appointment_id": str(appt.id), "start": appt.start_at.isoformat()}
        return {"status": appt.status, "message": "The booking is not confirmed yet. Tell the caller the team will confirm."}

    if name == "request_human_transfer":
        if call:
            call.handoff_requested = True
        lead = _lead(db, ctx, contact)
        db.add(
            LeadActivity(
                tenant_id=tenant_id,
                lead_id=lead.id,
                kind="task",
                call_id=call_id,
                body=f"Human handoff requested: {_s(args, 'reason', 300) or 'n/a'}",
                due_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        reason = _s(args, "reason", 300)
        emit(db, tenant_id, "call.handoff_requested", {"call_id": str(call_id) if call_id else None, "contact_id": str(contact.id), "reason": reason})
        from app.assistant.models import Notification

        db.add(
            Notification(
                tenant_id=tenant_id,
                user_id=None,
                kind="handoff",
                title="Caller asked for a human",
                body=_s(args, "reason", 300),
                link=f"/calling-agent/calls/{call_id}" if call_id else f"/calling-agent/contacts/{contact.id}",
            )
        )
        return {"status": "requested", "message": "A team member has been notified and will follow up."}

    return {"status": "error", "message": "Unknown action"}


def run_external_tool(db: Session, tenant_id: uuid.UUID, tool: str, phone: str, args: dict, *, source: str, interaction_id: str | None = None) -> dict:
    """A tool call from a conversation Kokila does not carry itself (Sarvam agents, public API). `phone` is normalised."""
    from app.contacts.service import get_or_create_contact

    if tool == "record_opt_out":
        # Suppress the number itself, whether or not Kokila has seen it before.
        suppress(db, tenant_id, phone, "opt_out", source)
    contact = None if tool in ("check_availability", "record_opt_out") else get_or_create_contact(db, tenant_id, phone, source=source)
    ctx = ToolContext(
        tenant_id,
        contact,
        lead_source=source,
        idem_scope=f"agent:{interaction_id or phone}",
        note=f"Details captured by external agent ({source}{', ' + interaction_id if interaction_id else ''})",
    )
    return run_tool(db, ctx, tool, args)
