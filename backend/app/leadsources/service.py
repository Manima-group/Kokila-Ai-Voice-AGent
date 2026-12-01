"""Instant leads (speed-to-lead): keyed intake -> contact + consent + lead -> always-on instant campaign -> call.

Every enquiry is checked by the same gates as bulk campaigns (consent for the source's purpose, suppression,
09:00-21:00 IST, never-call-twice, plan and kill switches) before it is dialled.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.campaigns.models import Campaign, CampaignContact
from app.campaigns.service import contact_eligibility, within_window
from app.contacts.models import Contact, ContactConsent, Lead, LeadActivity
from app.contacts.service import get_or_create_contact
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.phone import try_normalize
from app.core.security import decrypt_secret
from app.integrations.outbox import emit
from app.leadsources.models import LeadIntake, LeadSource

log = logging.getLogger("kokila.leadsources")
KEY_PREFIX = "kkl_"
INELIGIBLE_TO_INTAKE = {"suppressed": "suppressed", "no_valid_consent": "no_consent", "called_recently": "called_recently"}


class InvalidLeadKey(AppError):
    status_code = 401
    code = "invalid_lead_key"


def new_key() -> tuple[str, str, str]:
    """Return (plaintext, prefix, sha256). Only the hash is stored."""
    plain = KEY_PREFIX + secrets.token_urlsafe(32)
    return plain, plain[:12], hash_key(plain)


def hash_key(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


def source_for_key(db: Session, plain: str | None) -> LeadSource:
    if not plain or not plain.startswith(KEY_PREFIX):
        raise InvalidLeadKey("Missing or invalid lead source key")
    src = db.scalar(select(LeadSource).where(LeadSource.key_hash == hash_key(plain)))
    if src is None or src.status != "active":
        raise InvalidLeadKey("Missing or invalid lead source key")
    return src


@dataclass
class LeadPayload:
    phone: str
    name: str | None = None
    email: str | None = None
    consent: bool = False
    external_id: str | None = None
    fields: dict[str, Any] | None = None
    language: str | None = None


def _dedupe_key(p: LeadPayload, idem: str | None, phone: str | None, now: datetime) -> str:
    if p.external_id:
        return f"ext:{p.external_id}"[:200]
    if idem:
        return f"idem:{idem}"[:200]
    # Without an id, the same number from the same source on the same day is one enquiry.
    return f"phone:{phone or p.phone}:{now.date().isoformat()}"[:200]


def ingest(db: Session, source: LeadSource, p: LeadPayload, *, idem: str | None = None, remote_ip: str | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    phone = try_normalize(p.phone)
    intake = LeadIntake(
        tenant_id=source.tenant_id,
        source_id=source.id,
        dedupe_key=_dedupe_key(p, idem, phone, now),
        external_id=p.external_id,
        phone_e164=phone,
        name=(p.name or None),
        email=(p.email or None),
        fields=p.fields or {},
        consent_given=bool(p.consent),
        status="received",
        remote_ip=remote_ip,
    )
    db.add(intake)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(LeadIntake).where(LeadIntake.source_id == source.id, LeadIntake.dedupe_key == intake.dedupe_key))
        return {"intake_id": str(existing.id) if existing else None, "status": "duplicate", "call": "not_called", "reason": "duplicate_enquiry"}
    source.last_received_at = now
    if phone is None:
        intake.status, intake.reason = "invalid", "invalid_phone"
        db.commit()
        return _result(intake, "not_called")

    contact = get_or_create_contact(db, source.tenant_id, phone, name=p.name, source="lead_source")
    if p.email and not contact.email:
        contact.email = p.email
    if p.language and not contact.language:
        contact.language = p.language[:10]
    intake.contact_id = contact.id
    if p.consent:
        db.add(
            ContactConsent(
                tenant_id=source.tenant_id,
                contact_id=contact.id,
                purpose=source.purpose,
                channel="voice",
                status="granted",
                source=f"lead_form:{source.kind}"[:60],
                evidence=json.dumps(
                    {
                        "lead_source": source.name,
                        "consent_text": source.consent_text,
                        "external_id": p.external_id,
                        "received_at": now.isoformat(),
                        "remote_ip": remote_ip,
                    },
                    ensure_ascii=False,
                ),
                granted_at=now,
                recording_consent=False,
            )
        )
    lead = db.scalar(select(Lead).where(Lead.tenant_id == source.tenant_id, Lead.contact_id == contact.id).order_by(Lead.created_at.desc()))
    if lead is None:
        lead = Lead(tenant_id=source.tenant_id, contact_id=contact.id, source="instant_lead", status="new", qualification={})
        db.add(lead)
        db.flush()
    if p.fields:
        lead.qualification = {**(lead.qualification or {}), **p.fields}
    db.add(LeadActivity(tenant_id=source.tenant_id, lead_id=lead.id, kind="note", body=f"New enquiry via {source.name}"))
    intake.lead_id = lead.id
    db.flush()

    call_state = "not_called"
    if not p.consent:
        # The enquiry is kept, but nobody is called without a recorded consent for this purpose.
        intake.status, intake.reason = "no_consent", "consent_not_given"
    elif not source.instant_call or source.campaign_id is None:
        intake.status = "received"
    else:
        call_state = _queue_for_call(db, source, contact, intake, now)
    emit(
        db,
        source.tenant_id,
        "lead.received",
        {"intake_id": str(intake.id), "lead_id": str(lead.id), "source": source.name, "status": intake.status, "external_id": p.external_id},
    )
    db.commit()
    return _result(intake, call_state)


def _queue_for_call(db: Session, source: LeadSource, contact: Contact, intake: LeadIntake, now: datetime) -> str:
    campaign = db.get(Campaign, source.campaign_id)
    if campaign is None or campaign.status in ("completed", "cancelled"):
        intake.status, intake.reason = "failed", "instant_campaign_missing"
        return "not_called"
    row = db.execute(
        insert(CampaignContact)
        .values(id=uuid.uuid4(), tenant_id=source.tenant_id, campaign_id=campaign.id, contact_id=contact.id, status="pending", attempts=0, callbacks=0)
        .on_conflict_do_nothing(index_elements=["campaign_id", "contact_id"])
        .returning(CampaignContact.id)
    ).scalar_one_or_none()
    if row is None:
        # Already in this instant queue: never call the same person twice for the same source.
        intake.status, intake.reason = "duplicate", "already_queued_or_called"
        return "not_called"
    cc = db.get(CampaignContact, row)
    assert cc is not None
    intake.campaign_contact_id = cc.id
    reason = contact_eligibility(db, campaign, contact, now)
    if reason:
        cc.status, cc.ineligible_reason = "ineligible", reason
        intake.status, intake.reason = INELIGIBLE_TO_INTAKE.get(reason, "failed"), reason
        return "not_called"
    cc.status, cc.next_attempt_at = "eligible", None
    intake.status = "queued"
    if campaign.status != "running":
        intake.reason = f"campaign_{campaign.status}:{campaign.pause_reason or ''}".rstrip(":")
        return "waiting_campaign_paused"
    ok, why = within_window(campaign, now)
    if not ok:
        intake.reason = why
        return "scheduled_next_window"
    return "queued_now"


def _result(intake: LeadIntake, call_state: str) -> dict:
    return {"intake_id": str(intake.id), "status": intake.status, "call": call_state, "reason": intake.reason}


def trigger_dispatch(campaign_id: uuid.UUID) -> None:
    """Ask a worker to dial now. If the broker is unavailable, the 15-second scheduler tick still picks it up."""
    try:
        from app.workers.tasks import dispatch_campaign_now

        dispatch_campaign_now.apply_async(args=[str(campaign_id)], ignore_result=True, retry=False)
    except Exception:  # noqa: BLE001 - never fail the intake because the broker is down
        log.warning("could not enqueue instant dispatch; scheduler will pick it up")


# --- Meta (Facebook/Instagram) Lead Ads ---------------------------------------------------------------------


def meta_secrets(source: LeadSource) -> dict:
    if not source.encrypted_secret:
        return {}
    try:
        return json.loads(decrypt_secret(source.encrypted_secret))
    except Exception:  # noqa: BLE001
        return {}


def verify_meta_signature(app_secret: str, raw: bytes, header: str | None) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def graph_get(url: str, params: dict) -> dict:
    with httpx.Client(timeout=10.0) as http:
        r = http.get(url, params=params)
        r.raise_for_status()
        return r.json()


def fetch_meta_lead(leadgen_id: str, page_token: str) -> LeadPayload:
    data = graph_get(f"https://graph.facebook.com/{get_settings().meta_graph_version}/{leadgen_id}", {"access_token": page_token})
    values: dict[str, str] = {}
    for f in data.get("field_data") or []:
        if isinstance(f, dict) and f.get("name") and f.get("values"):
            values[str(f["name"])] = str(f["values"][0])
    phone = values.pop("phone_number", None) or values.pop("phone", "")
    name = values.pop("full_name", None) or " ".join(x for x in (values.pop("first_name", ""), values.pop("last_name", "")) if x) or None
    email = values.pop("email", None)
    return LeadPayload(phone=phone, name=name, email=email, consent=True, external_id=f"meta:{leadgen_id}", fields=values)


def ingest_meta_change(db: Session, source: LeadSource, value: dict, *, now: datetime | None = None) -> dict:
    leadgen_id = str(value.get("leadgen_id") or "")
    if not leadgen_id:
        return {"status": "ignored"}
    allowed_forms = source.config.get("form_ids") or []
    if allowed_forms and str(value.get("form_id")) not in [str(x) for x in allowed_forms]:
        return {"status": "ignored", "reason": "form_not_configured"}
    token = meta_secrets(source).get("page_access_token")
    if not token:
        intake = LeadIntake(
            tenant_id=source.tenant_id,
            source_id=source.id,
            dedupe_key=f"ext:meta:{leadgen_id}",
            external_id=f"meta:{leadgen_id}",
            fields={"form_id": value.get("form_id"), "page_id": value.get("page_id")},
            status="pending_fetch",
            reason="meta_page_access_token_missing",
        )
        db.add(intake)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {"status": "duplicate"}
        return {"status": "pending_fetch"}
    try:
        payload = fetch_meta_lead(leadgen_id, token)
    except httpx.HTTPError as exc:
        log.warning("meta lead fetch failed: %s", exc.__class__.__name__)
        return {"status": "fetch_failed"}
    # Meta forms carry the tenant's own consent disclaimer (recorded as source.consent_text).
    payload.fields = {**(payload.fields or {}), "meta_form_id": str(value.get("form_id") or "")}
    return ingest(db, source, payload, now=now)
