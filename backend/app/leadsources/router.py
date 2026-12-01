"""Lead sources (tenant admin), public lead intake API, and Meta Lead Ads webhook."""

import json
import secrets
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.models import Agent
from app.audit.service import audit_ctx
from app.auth.deps import TenantContext, get_owned, require, require_capability
from app.campaigns.models import Campaign, CampaignContact
from app.campaigns.service import compliance_problems
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, Unauthorized
from app.core.ratelimit import check_rate_limit, client_ip
from app.core.security import encrypt_secret
from app.db.session import SessionLocal, get_db
from app.leadsources.models import SOURCE_KINDS, LeadIntake, LeadSource
from app.leadsources.service import (
    LeadPayload,
    ingest,
    ingest_meta_change,
    meta_secrets,
    new_key,
    source_for_key,
    trigger_dispatch,
    verify_meta_signature,
)
from app.platform.registry import PRODUCT_CALLING_AGENT
from app.schemas.common import ORM, paginate
from app.telephony.models import PhoneNumber
from app.tenants.models import Tenant
from app.voice.registry import get_provider

router = APIRouter(prefix="/lead-sources", tags=["instant-leads"], dependencies=[Depends(require_capability(PRODUCT_CALLING_AGENT, "voice.outbound"))])
intake_router = APIRouter(prefix="/intake", tags=["instant-leads"])
meta_router = APIRouter(prefix="/webhooks/meta", tags=["webhooks"])
HM = r"^([01]\d|2[0-3]):[0-5]\d$"


class LeadSourceIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: str = "api"
    purpose: str = Field(default="sales", min_length=2, max_length=60)
    consent_text: str = Field(min_length=20, max_length=2000, description="The consent wording shown to the customer on your form")
    instant_call: bool = True
    agent_id: uuid.UUID | None = None
    from_phone_number_id: uuid.UUID | None = None
    window_start: str = Field(default="09:00", pattern=HM)
    window_end: str = Field(default="21:00", pattern=HM)
    max_attempts: int = Field(default=3, ge=1, le=5)
    retry_delay_minutes: int = Field(default=30, ge=15, le=10080)
    max_concurrency: int = Field(default=2, ge=1, le=100)
    meta_page_id: str | None = Field(default=None, max_length=64)
    meta_form_ids: list[str] = Field(default_factory=list, max_length=50)
    meta_app_secret: str | None = Field(default=None, max_length=200)
    meta_page_access_token: str | None = Field(default=None, max_length=1000)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in SOURCE_KINDS:
            raise ValueError(f"kind must be one of {list(SOURCE_KINDS)}")
        return v


class LeadSourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    consent_text: str | None = Field(default=None, min_length=20, max_length=2000)
    meta_form_ids: list[str] | None = Field(default=None, max_length=50)
    meta_app_secret: str | None = Field(default=None, max_length=200)
    meta_page_access_token: str | None = Field(default=None, max_length=1000)


class LeadSourceOut(ORM):
    id: uuid.UUID
    name: str
    kind: str
    status: str
    key_prefix: str
    purpose: str
    consent_text: str
    instant_call: bool
    campaign_id: uuid.UUID | None
    last_received_at: datetime | None
    created_at: datetime


class IntakeOut(ORM):
    id: uuid.UUID
    external_id: str | None
    phone_e164: str | None
    name: str | None
    status: str
    reason: str | None
    consent_given: bool
    contact_id: uuid.UUID | None
    lead_id: uuid.UUID | None
    campaign_contact_id: uuid.UUID | None
    created_at: datetime


def _out(db: Session, src: LeadSource) -> dict:
    base = get_settings().public_base_url.rstrip("/")
    data = LeadSourceOut.model_validate(src).model_dump(mode="json")
    data["intake_url"] = f"{base}/api/v1/intake/leads"
    if src.kind == "meta_lead_ads":
        sec = meta_secrets(src)
        data["meta"] = {
            "webhook_url": f"{base}/api/v1/webhooks/meta/{src.id}",
            "verify_token": src.config.get("verify_token"),
            "page_id": src.config.get("page_id"),
            "form_ids": src.config.get("form_ids") or [],
            "app_secret_set": bool(sec.get("app_secret")),
            "page_access_token_set": bool(sec.get("page_access_token")),
        }
    if src.campaign_id:
        c = db.get(Campaign, src.campaign_id)
        data["campaign_status"] = c.status if c else None
        data["campaign_pause_reason"] = c.pause_reason if c else None
    return data


def _store_meta_secrets(src: LeadSource, app_secret: str | None, page_token: str | None) -> None:
    current = meta_secrets(src)
    if app_secret:
        current["app_secret"] = app_secret
    if page_token:
        current["page_access_token"] = page_token
    src.encrypted_secret = encrypt_secret(json.dumps(current)) if current else None


@router.get("")
def list_sources(ctx: TenantContext = Depends(require("campaigns:read")), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(LeadSource).where(LeadSource.tenant_id == ctx.tenant_id).order_by(LeadSource.created_at.desc())).all()
    return [_out(db, s) for s in rows]


@router.post("", status_code=201)
def create_source(body: LeadSourceIn, ctx: TenantContext = Depends(require("campaigns:write")), db: Session = Depends(get_db)) -> dict:
    if db.scalar(select(LeadSource.id).where(LeadSource.tenant_id == ctx.tenant_id, LeadSource.name == body.name)):
        raise AppError("A lead source with this name already exists", code="conflict", status_code=409)
    if body.window_end <= body.window_start:
        raise AppError("window_end must be after window_start", code="validation_error", status_code=422)
    plain, prefix, digest = new_key()
    src = LeadSource(
        tenant_id=ctx.tenant_id,
        name=body.name,
        kind=body.kind,
        status="active",
        key_prefix=prefix,
        key_hash=digest,
        purpose=body.purpose,
        consent_text=body.consent_text,
        instant_call=body.instant_call,
        config={},
    )
    if body.kind == "meta_lead_ads":
        src.config = {"verify_token": secrets.token_urlsafe(24), "page_id": body.meta_page_id, "form_ids": body.meta_form_ids}
        _store_meta_secrets(src, body.meta_app_secret, body.meta_page_access_token)
    if body.instant_call:
        if body.agent_id is None or body.from_phone_number_id is None:
            raise AppError("Instant calling needs an agent and a caller ID number", code="validation_error", status_code=422)
        get_owned(db, Agent, body.agent_id, ctx)
        get_owned(db, PhoneNumber, body.from_phone_number_id, ctx)
        campaign = Campaign(
            tenant_id=ctx.tenant_id,
            name=f"Instant: {body.name}"[:200],
            purpose=body.purpose,
            agent_id=body.agent_id,
            from_phone_number_id=body.from_phone_number_id,
            status="draft",
            kind="instant",
            window_start=body.window_start,
            window_end=body.window_end,
            timezone="Asia/Kolkata",
            days_of_week=[0, 1, 2, 3, 4, 5, 6],
            max_concurrency=body.max_concurrency,
            max_attempts=body.max_attempts,
            retry_delay_minutes=body.retry_delay_minutes,
            max_calls_per_minute=max(10, body.max_concurrency * 4),
            dedupe_days=0,  # an enquiry the customer just submitted is a fresh request to be called
            description=f"Always-on queue for lead source '{body.name}'",
        )
        db.add(campaign)
        db.flush()
        tenant = db.get(Tenant, ctx.tenant_id)
        assert tenant is not None
        problems = compliance_problems(db, campaign, tenant, get_provider().name)
        if problems:
            raise AppError("Compliance prerequisites not met: " + ", ".join(problems), code="compliance_blocked", status_code=409)
        campaign.status = "running"
        src.campaign_id = campaign.id
    db.add(src)
    db.flush()
    audit_ctx(db, ctx, "lead_source.created", "lead_source", src.id, kind=body.kind, instant_call=body.instant_call)
    db.commit()
    return {**_out(db, src), "intake_key": plain}


@router.patch("/{source_id}")
def update_source(
    source_id: uuid.UUID, body: LeadSourceUpdate, ctx: TenantContext = Depends(require("campaigns:write")), db: Session = Depends(get_db)
) -> dict:
    src = get_owned(db, LeadSource, source_id, ctx)
    changes = body.model_dump(exclude_unset=True)
    for k in ("name", "status", "consent_text"):
        if k in changes:
            setattr(src, k, changes[k])
    if "meta_form_ids" in changes:
        src.config = {**src.config, "form_ids": changes["meta_form_ids"]}
    if changes.get("meta_app_secret") or changes.get("meta_page_access_token"):
        _store_meta_secrets(src, changes.get("meta_app_secret"), changes.get("meta_page_access_token"))
    audit_ctx(db, ctx, "lead_source.updated", "lead_source", src.id, fields=sorted(k for k in changes if not k.startswith("meta_app") and "token" not in k))
    db.commit()
    return _out(db, src)


@router.post("/{source_id}/rotate-key")
def rotate_key(source_id: uuid.UUID, ctx: TenantContext = Depends(require("campaigns:write")), db: Session = Depends(get_db)) -> dict:
    src = get_owned(db, LeadSource, source_id, ctx)
    plain, prefix, digest = new_key()
    src.key_prefix, src.key_hash = prefix, digest
    audit_ctx(db, ctx, "lead_source.key_rotated", "lead_source", src.id)
    db.commit()
    return {**_out(db, src), "intake_key": plain}


@router.get("/{source_id}/intakes")
def list_intakes(
    source_id: uuid.UUID,
    ctx: TenantContext = Depends(require("campaigns:read")),
    db: Session = Depends(get_db),
    status: str | None = None,
    limit: int = Query(50, le=200),
    offset: int = 0,
) -> dict:
    get_owned(db, LeadSource, source_id, ctx)
    stmt = select(LeadIntake).where(LeadIntake.source_id == source_id, LeadIntake.tenant_id == ctx.tenant_id)
    if status:
        stmt = stmt.where(LeadIntake.status == status)
    page = paginate(db, stmt.order_by(LeadIntake.created_at.desc()), limit, offset, IntakeOut)
    items = [i.model_dump(mode="json") for i in page.items]
    # Show where each queued enquiry is in the call queue (dialling, done, retrying) and its last outcome.
    cc_ids = [uuid.UUID(i["campaign_contact_id"]) for i in items if i.get("campaign_contact_id")]
    states = {
        str(cc.id): (cc.status, cc.attempts, cc.last_outcome)
        for cc in (db.scalars(select(CampaignContact).where(CampaignContact.id.in_(cc_ids))).all() if cc_ids else [])
    }
    for i in items:
        i["call_status"], i["call_attempts"], i["last_outcome"] = states.get(str(i.get("campaign_contact_id")), (None, 0, None))
    return {"items": items, "total": page.total, "limit": page.limit, "offset": page.offset}


# --- Public intake -------------------------------------------------------------------------------------------


class IntakeIn(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    name: str | None = Field(default=None, max_length=200)
    email: EmailStr | None = None
    consent: bool = False
    external_id: str | None = Field(default=None, max_length=180)
    language: str | None = Field(default=None, max_length=10)
    fields: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @field_validator("fields")
    @classmethod
    def _fields(cls, v: dict) -> dict:
        if len(v) > 50:
            raise ValueError("At most 50 custom fields")
        out = {}
        for k, val in v.items():
            if len(k) > 60:
                raise ValueError("Field names are limited to 60 characters")
            out[k] = val[:1000] if isinstance(val, str) else val
        return out


def _intake(key: str | None, body: IntakeIn, idem: str | None, ip: str) -> dict:
    with SessionLocal() as db:
        src = source_for_key(db, key)
        check_rate_limit(f"intake:{src.id}", get_settings().rate_limit_intake_per_minute)
        result = ingest(
            db,
            src,
            LeadPayload(
                phone=body.phone,
                name=body.name,
                email=str(body.email) if body.email else None,
                consent=body.consent,
                external_id=body.external_id,
                fields=body.fields,
                language=body.language,
            ),
            idem=idem,
            remote_ip=ip,
        )
        if result["call"] == "queued_now" and src.campaign_id:
            trigger_dispatch(src.campaign_id)
        return result


@intake_router.post("/leads", status_code=202)
async def intake_lead(
    body: IntakeIn,
    request: Request,
    x_kokila_key: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, max_length=180),
) -> dict:
    """Send a new enquiry. Authenticate with the source's key in `X-Kokila-Key` (or `Authorization: Bearer`)."""
    key = x_kokila_key
    auth = request.headers.get("authorization", "")
    if not key and auth.lower().startswith("bearer "):
        key = auth[7:].strip()
    check_rate_limit(f"intake-ip:{client_ip(request)}", get_settings().rate_limit_intake_per_minute)
    return await run_in_threadpool(_intake, key, body, idempotency_key, client_ip(request))


# --- Meta Lead Ads webhook -----------------------------------------------------------------------------------


@meta_router.get("/{source_id}", response_class=PlainTextResponse)
def meta_verify(
    source_id: uuid.UUID,
    mode: str = Query(alias="hub.mode"),
    token: str = Query(alias="hub.verify_token"),
    challenge: str = Query(alias="hub.challenge", max_length=200),
    db: Session = Depends(get_db),
) -> str:
    src = db.get(LeadSource, source_id)
    expected = (src.config or {}).get("verify_token") if src and src.kind == "meta_lead_ads" else None
    if mode != "subscribe" or not expected or not secrets.compare_digest(str(expected), token):
        raise Unauthorized("Verification failed", code="invalid_verify_token")
    return challenge


def _meta_receive(source_id: uuid.UUID, raw: bytes, signature: str | None) -> dict:
    with SessionLocal() as db:
        src = db.get(LeadSource, source_id)
        if src is None or src.kind != "meta_lead_ads" or src.status != "active":
            raise NotFound("Unknown lead source")
        if not verify_meta_signature(meta_secrets(src).get("app_secret", ""), raw, signature):
            raise Unauthorized("Invalid webhook signature", code="invalid_signature")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise AppError("Malformed JSON", code="malformed_payload")
        results = []
        page_id = (src.config or {}).get("page_id")
        for entry in payload.get("entry") or []:
            if page_id and str(entry.get("id")) != str(page_id):
                continue
            for change in entry.get("changes") or []:
                if change.get("field") == "leadgen" and isinstance(change.get("value"), dict):
                    r = ingest_meta_change(db, src, change["value"])
                    results.append(r.get("status"))
                    if r.get("call") == "queued_now" and src.campaign_id:
                        trigger_dispatch(src.campaign_id)
        return {"received": len(results), "statuses": results}


@meta_router.post("/{source_id}")
async def meta_webhook(source_id: uuid.UUID, request: Request) -> dict:
    check_rate_limit(f"meta:{client_ip(request)}", get_settings().rate_limit_webhook_per_minute)
    raw = await request.body()
    return await run_in_threadpool(_meta_receive, source_id, raw, request.headers.get("x-hub-signature-256"))
