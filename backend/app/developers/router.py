"""Developers: tenant API keys, API activity, and the public server-to-server API (/api/v1/public/*)."""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

from app.agents.models import Agent
from app.audit.service import audit_ctx
from app.auth.deps import TenantContext, require, require_capability
from app.campaigns.models import CallAttempt, Campaign, CampaignContact
from app.campaigns.service import compliance_problems, contact_eligibility, within_window
from app.contacts.models import ContactConsent
from app.contacts.service import get_or_create_contact, suppress
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden, NotFound, Unauthorized
from app.core.phone import try_normalize
from app.core.ratelimit import check_rate_limit
from app.db.session import SessionLocal, get_db
from app.developers.models import API_SCOPES, ApiKey, ApiRequestLog
from app.integrations.models import IntegrationConnection
from app.platform.entitlements import has as has_capability
from app.platform.registry import PRODUCT_CALLING_AGENT
from app.schemas.common import ORM, paginate
from app.telephony.models import Call, PhoneNumber
from app.tenants.models import Tenant
from app.voice.registry import get_provider

KEY_PREFIX = "kk_live_"
PUBLIC_PREFIX = "/api/v1/public"
router = APIRouter(prefix="/developers", tags=["developers"], dependencies=[Depends(require_capability(PRODUCT_CALLING_AGENT, "voice.agents"))])
public = APIRouter(prefix="/public", tags=["public-api"])


# --- Key management ------------------------------------------------------------------------------------------


class KeyIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: list(API_SCOPES))


class KeyOut(ORM):
    id: uuid.UUID
    name: str
    prefix: str
    scopes: list
    status: str
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class LogOut(ORM):
    id: uuid.UUID
    api_key_id: uuid.UUID | None
    method: str
    path: str
    status_code: int
    duration_ms: int
    error_code: str | None
    created_at: datetime


def _hash(plain: str) -> str:
    return hashlib.sha256(plain.encode()).hexdigest()


@router.get("/overview")
def overview(ctx: TenantContext = Depends(require("integrations:read")), db: Session = Depends(get_db)) -> dict:
    since = datetime.now(UTC) - timedelta(days=30)
    keys = db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.tenant_id == ctx.tenant_id, ApiKey.status == "active")) or 0
    hooks = db.scalar(select(func.count()).select_from(IntegrationConnection).where(IntegrationConnection.tenant_id == ctx.tenant_id)) or 0
    reqs, errs = db.execute(
        select(func.count(), func.count().filter(ApiRequestLog.status_code >= 400)).where(
            ApiRequestLog.tenant_id == ctx.tenant_id, ApiRequestLog.created_at >= since
        )
    ).one()
    base = get_settings().public_base_url.rstrip("/")
    return {
        "base_url": f"{base}{PUBLIC_PREFIX}",
        "api_keys": keys,
        "webhook_endpoints": hooks,
        "requests_30d": reqs,
        "errors_30d": errs,
        "scopes": list(API_SCOPES),
    }


@router.get("/keys", response_model=list[KeyOut])
def list_keys(ctx: TenantContext = Depends(require("integrations:read")), db: Session = Depends(get_db)):
    return db.scalars(select(ApiKey).where(ApiKey.tenant_id == ctx.tenant_id).order_by(ApiKey.created_at.desc())).all()


@router.post("/keys", status_code=201)
def create_key(body: KeyIn, ctx: TenantContext = Depends(require("integrations:write")), db: Session = Depends(get_db)) -> dict:
    bad = [s for s in body.scopes if s not in API_SCOPES]
    if bad or not body.scopes:
        raise AppError(f"Unknown or empty scopes: {bad}", code="validation_error", status_code=422)
    plain = KEY_PREFIX + secrets.token_urlsafe(32)
    key = ApiKey(tenant_id=ctx.tenant_id, name=body.name, prefix=plain[:14], key_hash=_hash(plain), scopes=sorted(set(body.scopes)), created_by=ctx.user.id)
    db.add(key)
    db.flush()
    audit_ctx(db, ctx, "developers.key_created", "api_key", key.id, scopes=key.scopes)
    db.commit()
    return {**KeyOut.model_validate(key).model_dump(mode="json"), "secret": plain}


@router.post("/keys/{key_id}/revoke", response_model=KeyOut)
def revoke_key(key_id: uuid.UUID, ctx: TenantContext = Depends(require("integrations:write")), db: Session = Depends(get_db)):
    key = db.get(ApiKey, key_id)
    if key is None or key.tenant_id != ctx.tenant_id:
        raise NotFound("API key not found")
    if key.status != "revoked":
        key.status, key.revoked_at = "revoked", datetime.now(UTC)
        audit_ctx(db, ctx, "developers.key_revoked", "api_key", key.id)
        db.commit()
    return key


@router.get("/activity")
def activity(
    ctx: TenantContext = Depends(require("integrations:read")),
    db: Session = Depends(get_db),
    result: str = Query("all", pattern="^(all|succeeded|errors)$"),
    limit: int = Query(50, le=200),
    offset: int = 0,
):
    stmt = select(ApiRequestLog).where(ApiRequestLog.tenant_id == ctx.tenant_id)
    if result == "succeeded":
        stmt = stmt.where(ApiRequestLog.status_code < 400)
    elif result == "errors":
        stmt = stmt.where(ApiRequestLog.status_code >= 400)
    return paginate(db, stmt.order_by(ApiRequestLog.created_at.desc()), limit, offset, LogOut)


# --- Public API auth + logging -------------------------------------------------------------------------------


class ApiPrincipal:
    def __init__(self, key: ApiKey, tenant: Tenant):
        self.key, self.tenant = key, tenant

    @property
    def tenant_id(self) -> uuid.UUID:
        return self.tenant.id

    def need(self, scope: str) -> None:
        if scope not in (self.key.scopes or []):
            raise Forbidden(f"This API key lacks the '{scope}' scope", code="insufficient_scope")


def api_principal(request: Request, authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> ApiPrincipal:
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    if not token or not token.startswith(KEY_PREFIX):
        raise Unauthorized("Missing or invalid API key", code="invalid_api_key")
    key = db.scalar(select(ApiKey).where(ApiKey.key_hash == _hash(token)))
    tenant = db.get(Tenant, key.tenant_id) if key else None
    if key is None or key.status != "active" or tenant is None or tenant.status != "active":
        raise Unauthorized("Missing or invalid API key", code="invalid_api_key")
    check_rate_limit(f"api:{key.id}", get_settings().rate_limit_webhook_per_minute)
    key.last_used_at = datetime.now(UTC)
    db.commit()
    request.state.api_key_id, request.state.api_tenant_id = key.id, tenant.id
    return ApiPrincipal(key, tenant)


class ApiActivityMiddleware(BaseHTTPMiddleware):
    """Records method/path/status/latency for every authenticated public API request. Bodies are never stored."""

    async def dispatch(self, request: Request, call_next):
        if not request.url.path.startswith(PUBLIC_PREFIX):
            return await call_next(request)
        started = time.perf_counter()
        response = await call_next(request)
        tenant_id = getattr(request.state, "api_tenant_id", None)
        if tenant_id is not None:
            await run_in_threadpool(
                _log_request,
                tenant_id,
                getattr(request.state, "api_key_id", None),
                request.method,
                request.url.path,
                response.status_code,
                int((time.perf_counter() - started) * 1000),
                response.headers.get("x-kokila-error-code"),
                request.headers.get("idempotency-key"),
                getattr(request.state, "api_result_ref", None),
            )
        return response


def _log_request(tenant_id, key_id, method, path, status, ms, error_code, idem, ref) -> None:
    with SessionLocal() as db:
        db.add(
            ApiRequestLog(
                tenant_id=tenant_id,
                api_key_id=key_id,
                method=method,
                path=path[:300],
                status_code=status,
                duration_ms=ms,
                error_code=error_code,
                idempotency_key=(idem or None) and idem[:180],
                result_ref=ref,
            )
        )
        db.commit()


# --- Public API endpoints ------------------------------------------------------------------------------------


@public.get("/me")
def me(p: ApiPrincipal = Depends(api_principal)) -> dict:
    return {
        "organization": {"id": str(p.tenant.id), "name": p.tenant.name},
        "api_key": {"id": str(p.key.id), "name": p.key.name, "scopes": p.key.scopes},
        "billing": {"mode": p.tenant.billing_mode, "credit_balance_minor": int(p.tenant.credit_balance_minor or 0)},
    }


@public.get("/agents")
def public_agents(p: ApiPrincipal = Depends(api_principal), db: Session = Depends(get_db)) -> list[dict]:
    p.need("calls:read")
    rows = db.scalars(select(Agent).where(Agent.tenant_id == p.tenant_id, Agent.status == "published").order_by(Agent.name)).all()
    return [{"id": str(a.id), "name": a.name, "channel": a.channel, "voice_tier": a.voice_tier} for a in rows]


class ConsentIn(BaseModel):
    source: str = Field(min_length=2, max_length=60, description="Where the customer agreed, e.g. web_form, ivr, written")
    evidence: str = Field(min_length=3, max_length=2000, description="Proof: form id, timestamp, recording reference…")


class PublicCallIn(BaseModel):
    agent_id: uuid.UUID
    phone: str = Field(min_length=6, max_length=32)
    name: str | None = Field(default=None, max_length=200)
    from_phone_number_id: uuid.UUID | None = None
    purpose: str = Field(default="sales", min_length=2, max_length=60)
    consent: ConsentIn | None = None
    variables: dict[str, str | int | float | bool] = Field(default_factory=dict)
    dry_run: bool = False


def _api_campaign(db: Session, tenant_id: uuid.UUID, agent: Agent, number: PhoneNumber, purpose: str) -> Campaign:
    camp = db.scalar(
        select(Campaign).where(
            Campaign.tenant_id == tenant_id,
            Campaign.kind == "api",
            Campaign.agent_id == agent.id,
            Campaign.from_phone_number_id == number.id,
            Campaign.purpose == purpose,
        )
    )
    if camp is None:
        camp = Campaign(
            tenant_id=tenant_id,
            name=f"API: {agent.name} · {number.e164} · {purpose}"[:200],
            purpose=purpose,
            agent_id=agent.id,
            from_phone_number_id=number.id,
            status="running",
            kind="api",
            window_start="09:00",
            window_end="21:00",
            timezone="Asia/Kolkata",
            days_of_week=[0, 1, 2, 3, 4, 5, 6],
            max_concurrency=5,
            max_attempts=1,  # the API caller decides about retries
            retry_delay_minutes=30,
            max_calls_per_minute=30,
            dedupe_days=0,
            description="Single calls placed through the public API",
        )
        db.add(camp)
        db.flush()
    return camp


@public.post("/calls", status_code=202)
def place_call(
    body: PublicCallIn,
    request: Request,
    p: ApiPrincipal = Depends(api_principal),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, max_length=180),
) -> dict:
    """Queue one outbound call. Same rules as campaigns: consent for the purpose, do-not-call list, 9 AM-9 PM IST, plan/credits.

    `dry_run: true` runs every check and dials nobody.
    """
    p.need("calls:write")
    if idempotency_key and not body.dry_run:
        prior = db.scalar(
            select(ApiRequestLog)
            .where(
                ApiRequestLog.api_key_id == p.key.id,
                ApiRequestLog.idempotency_key == idempotency_key,
                ApiRequestLog.status_code < 300,
                ApiRequestLog.result_ref.is_not(None),
            )
            .limit(1)
        )
        if prior is not None:
            request.state.api_result_ref = prior.result_ref
            return {**_request_status(db, p.tenant_id, uuid.UUID(prior.result_ref)), "replayed": True}
    agent = db.get(Agent, body.agent_id)
    if agent is None or agent.tenant_id != p.tenant_id:
        raise NotFound("Agent not found")
    number = (
        db.get(PhoneNumber, body.from_phone_number_id)
        if body.from_phone_number_id
        else db.scalar(
            select(PhoneNumber)
            .where(PhoneNumber.tenant_id == p.tenant_id, PhoneNumber.status == "active", PhoneNumber.outbound_enabled.is_(True))
            .order_by(PhoneNumber.created_at)
        )
    )
    if number is None or number.tenant_id != p.tenant_id:
        raise NotFound("No outbound-enabled caller ID number")
    phone = try_normalize(body.phone)
    if phone is None:
        raise AppError("Invalid phone number", code="invalid_phone", status_code=422)
    now = datetime.now(UTC)
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str | None = None) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    check("outbound_enabled_for_plan", has_capability(db, p.tenant_id, "voice.outbound"))
    from app.billing.service import check_call_allowed

    try:
        check_call_allowed(db, p.tenant_id)
        check("plan_or_credits", True)
    except AppError as exc:
        check("plan_or_credits", False, exc.code)
    contact = get_or_create_contact(db, p.tenant_id, phone, name=body.name, source="api")
    if body.consent:
        db.add(
            ContactConsent(
                tenant_id=p.tenant_id,
                contact_id=contact.id,
                purpose=body.purpose,
                channel="voice",
                status="granted",
                source=f"api:{body.consent.source}"[:60],
                evidence=body.consent.evidence,
                granted_at=now,
            )
        )
        db.flush()
    camp = _api_campaign(db, p.tenant_id, agent, number, body.purpose)
    problems = compliance_problems(db, camp, p.tenant, get_provider().name)
    check("agent_and_number_ready", not problems, ",".join(problems) or None)
    reason = contact_eligibility(db, camp, contact, now)
    check("consent_and_do_not_call", reason is None, reason)
    in_window, why = within_window(camp, now)
    check("calling_hours", in_window, why)
    blocking = [c for c in checks if not c["ok"] and c["check"] != "calling_hours"]
    if body.dry_run:
        db.rollback()
        return {"dry_run": True, "would_dial": not blocking and in_window, "would_queue": not blocking, "checks": checks}
    if blocking:
        db.rollback()
        first = blocking[0]
        raise AppError(f"Call not allowed: {first['check']}" + (f" ({first['detail']})" if first["detail"] else ""), code="call_not_allowed", status_code=409)
    cc_id = db.execute(
        insert(CampaignContact)
        .values(
            id=uuid.uuid4(),
            tenant_id=p.tenant_id,
            campaign_id=camp.id,
            contact_id=contact.id,
            status="eligible",
            attempts=0,
            callbacks=0,
            variables=body.variables,
        )
        .on_conflict_do_update(
            index_elements=["campaign_id", "contact_id"],
            set_={"status": "eligible", "next_attempt_at": None, "variables": body.variables, "ineligible_reason": None},
        )
        .returning(CampaignContact.id)
    ).scalar_one()
    db.commit()
    request.state.api_result_ref = str(cc_id)
    if in_window:
        from app.leadsources.service import trigger_dispatch

        trigger_dispatch(camp.id)
    return {**_request_status(db, p.tenant_id, cc_id), "call": "queued_now" if in_window else "scheduled_next_window", "replayed": False}


def _request_status(db: Session, tenant_id: uuid.UUID, cc_id: uuid.UUID) -> dict:
    cc = db.get(CampaignContact, cc_id)
    if cc is None or cc.tenant_id != tenant_id:
        raise NotFound("Call request not found")
    attempt = db.scalar(select(CallAttempt).where(CallAttempt.campaign_contact_id == cc.id).order_by(CallAttempt.attempt_no.desc()).limit(1))
    call = db.get(Call, attempt.call_id) if attempt and attempt.call_id else None
    return {
        "request_id": str(cc.id),
        "status": cc.status,
        "attempts": cc.attempts,
        "last_outcome": cc.last_outcome,
        "call": (
            {
                "id": str(call.id),
                "status": call.status,
                "outcome": call.outcome,
                "duration_seconds": call.duration_seconds,
                "summary": call.summary,
                "extracted": {k: v for k, v in (call.extracted or {}).items() if not k.startswith("_")},
            }
            if call
            else None
        ),
    }


@public.get("/calls/{request_id}")
def call_status(request_id: uuid.UUID, p: ApiPrincipal = Depends(api_principal), db: Session = Depends(get_db)) -> dict:
    p.need("calls:read")
    return _request_status(db, p.tenant_id, request_id)


# --- Agent tools for external voice agents (Sarvam hosted agents, etc.) --------------------------------------

AGENT_TOOL_SCOPES = {
    "capture_lead": "leads:write",
    "check_availability": "leads:read",
    "book_appointment": "leads:write",
    "record_opt_out": "leads:write",
    "request_human_transfer": "leads:write",
}


class AgentToolIn(BaseModel):
    """Flat JSON, so an agent platform's HTTP tool can fill it directly. Tool arguments ride alongside `phone`."""

    model_config = {"extra": "allow"}
    phone: str = Field(min_length=6, max_length=32, description="Caller's number, e.g. Sarvam's @User Identifier")
    interaction_id: str | None = Field(default=None, max_length=120, description="The platform's conversation id")
    source: str = Field(default="external_agent", pattern=r"^[a-z0-9_]{2,30}$", description="Lead source label, e.g. sarvam_agent")


@public.post("/tools/{tool}")
def agent_tool(tool: str, body: AgentToolIn, p: ApiPrincipal = Depends(api_principal), db: Session = Depends(get_db)) -> dict:
    """Run one of Kokila's agent tools for a conversation Kokila does not carry. Same logic as Kokila's own calls."""
    from app.calls.tools import ToolContext, run_tool

    scope = AGENT_TOOL_SCOPES.get(tool)
    if scope is None:
        raise NotFound(f"Unknown tool '{tool}'", code="unknown_tool")
    p.need(scope)
    phone = try_normalize(body.phone)
    if phone is None:
        raise AppError("phone is not a valid phone number", code="invalid_phone", status_code=422)
    args = {k: v for k, v in (body.model_extra or {}).items() if isinstance(v, str | int | float)}
    if tool == "record_opt_out":
        # Suppress the number itself, whether or not Kokila has seen it before.
        suppress(db, p.tenant_id, phone, "opt_out", body.source)
    contact = None if tool in ("check_availability", "record_opt_out") else get_or_create_contact(db, p.tenant_id, phone, source=body.source)
    ref = body.interaction_id or phone
    ctx = ToolContext(
        p.tenant_id,
        contact,
        lead_source=body.source,
        idem_scope=f"agent:{ref}",
        note=f"Details captured by external agent ({body.source}{', ' + body.interaction_id if body.interaction_id else ''})",
    )
    result = run_tool(db, ctx, tool, args)
    db.commit()
    return result
