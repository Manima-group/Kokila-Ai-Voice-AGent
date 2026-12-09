"""Sarvam hosted voice agents: Kokila is the product, Sarvam carries and speaks the call.

How it fits together
* Workspaces never see Sarvam. Manima owns one Sarvam workspace and one "Kokila runtime" agent in it
  (SARVAM_RUNTIME_APP_ID/VERSION) whose instructions are filled per call from Kokila: the workspace's published
  agent prompt, greeting and language travel as agent variables, so publishing in Kokila takes effect on the next call.
* Outbound calls (test calls, instant leads, campaigns) are placed by Kokila through Sarvam's instant-outbound
  API, so Kokila's consent, DNC, pacing and credit checks still decide who gets called.
* Inbound: numbers come from Kokila's number store (``PlatformNumber``). Kokila creates, pauses and resumes the
  Sarvam inbound deployment for each rented number itself. The line's Sarvam agent pulls the workspace's prompt
  from Kokila at call start (``/webhooks/sarvam/context``, an on_start tool authenticated per line).
* Agent tools (capture lead, booking, opt-out...) call ``/webhooks/sarvam/tools/{tool}`` with the platform tool
  key and a signed per-call token; no workspace ever creates a Sarvam or Kokila API key for this.
* After every call Sarvam POSTs a webhook to Kokila. It goes through the same durable store, dedupe and call
  state machine as every other provider, so calls, transcripts, outcomes, leads and credits all land in Kokila.
* Recordings stay in Sarvam and are streamed through Kokila on demand (``GET /calls/{id}/recording``).

Webhook authentication
* Saved Sarvam webhooks (Settings > Webhooks, chosen by ``webhook_id``) are signed: ``Sarvam-Signature`` is
  ``sha256=<hex HMAC-SHA256 of "<Sarvam-Timestamp>.<raw body>">`` with the webhook's signing secret.
* Inline-URL deliveries (including every instant-outbound webhook) are not signed by Sarvam, so Kokila only
  hands Sarvam a URL carrying a token derived from the same secret (``?token=...``) and rejects anything else.

API reference: https://docs.sarvam.ai/voice-agents (instant outbound, deployments webhook payload, analytics).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.agents.templates import OUTCOMES
from app.core.config import get_settings
from app.voice.base import AgentSpec, NormalizedEvent, OutboundRequest, ProviderAgentRef, ProviderError, UnsupportedCapability, VoiceProvider

# Sarvam speaks 11 Indian languages and English; these are the ones Kokila offers (code -> Sarvam language name).
LANG_NAMES = {"en": "English", "hi": "Hindi", "te": "Telugu", "ta": "Tamil", "kn": "Kannada", "ml": "Malayalam", "mr": "Marathi"}
SARVAM_LANGS = set(LANG_NAMES)
TOOL_TOKEN_TTL = 24 * 3600
SIGNATURE_TOLERANCE_SECONDS = 300
IDEM_TTL = 24 * 3600

# Sarvam attempt status -> Kokila disconnection reason (mapped to call status/outcome by calls.service.DISCONNECT_MAP)
STATUS_REASON = {"no_answer": "dial_no_answer", "busy": "dial_busy", "failed": "dial_failed"}
# Agent variables a Sarvam agent can set to tell Kokila how the call went (first match wins).
OUTCOME_VARS = ("outcome", "call_outcome", "disposition", "call_disposition")
SUMMARY_VARS = ("summary", "call_summary")
SENTIMENT_VARS = ("sentiment", "call_sentiment")
# Variables Kokila feeds the runtime agent (prompt, greeting, tool token, caller memory). Sarvam echoes every agent
# variable back after the call; these must never land in a lead or call record.
RUNTIME_INPUT_VARS = frozenset({"user_name", "company_name", "previous_call_summary", "previous_call_outcome"})


def agent_ref(app_id: str, app_version: int | str, suffix: str | None = None) -> str:
    """Kokila's provider_agent_id for a Sarvam agent: "<app_id>@<version>#<suffix>" (suffix keeps it unique per Kokila agent)."""
    return f"{app_id}@{app_version}#{suffix or secrets.token_hex(6)}"


def split_agent_ref(ref: str) -> tuple[str, int]:
    app_id, sep, version = (ref or "").split("#", 1)[0].rpartition("@")
    if not sep or not app_id or not version.isdigit():
        raise ProviderError("This agent is not ready for calls yet. Publish it again.", retryable=False)
    return app_id, int(version)


def _derive(label: str, secret: str | None = None, length: int = 40) -> str:
    secret = secret if secret is not None else get_settings().sarvam_webhook_secret
    if not secret:
        raise ProviderError("SARVAM_WEBHOOK_SECRET not configured", retryable=False)
    return hmac.new(secret.encode(), label.encode(), hashlib.sha256).hexdigest()[:length]


def tool_key(secret: str | None = None) -> str:
    """Platform key Sarvam tools send in X-Kokila-Tool-Key (stored once as a Sarvam workspace secret by Manima)."""
    return _derive("kokila-sarvam-tools", secret)


def line_token(e164: str, secret: str | None = None) -> str:
    """Per-number token baked into that line's Sarvam agent, so its on_start tool can fetch the workspace's prompt."""
    return _derive(f"kokila-sarvam-line:{e164}", secret, 32)


def make_tool_token(tenant_id: str, agent_id: str, now: float | None = None) -> str:
    """Signed, expiring token for one workspace + agent, passed to Sarvam as the kokila_tool_token agent variable."""
    exp = int((now or time.time()) + TOOL_TOKEN_TTL)
    body = f"{tenant_id}.{agent_id}.{exp}"
    return f"{body}.{_derive('kokila-sarvam-tool-token:' + body, length=32)}"


def read_tool_token(token: str | None, now: float | None = None) -> tuple[str, str] | None:
    """(tenant_id, agent_id) for a valid, unexpired token, else None."""
    parts = (token or "").split(".")
    if len(parts) != 4 or not parts[2].isdigit():
        return None
    tenant_id, agent_id, exp, sig = parts
    if int(exp) < (now or time.time()):
        return None
    expected = _derive(f"kokila-sarvam-tool-token:{tenant_id}.{agent_id}.{exp}", length=32)
    return (tenant_id, agent_id) if hmac.compare_digest(sig, expected) else None


def url_token(secret: str | None = None) -> str:
    """Token Kokila puts in the webhook URL it gives Sarvam (for unsigned inline-URL deliveries)."""
    return _derive("kokila-sarvam-webhook-url", secret)


def webhook_config(metadata: dict[str, Any]) -> dict[str, Any]:
    """Webhook for an instant-outbound call. Sarvam requires an inline ``url`` here (a saved ``webhook_id`` alone is
    refused with 422 "webhook_config.url: Field required"), so it is always Kokila's tokened URL. SARVAM_WEBHOOK_ID
    only applies to saved webhooks configured in Sarvam's console, which arrive signed."""
    return {"url": webhook_url(), "metadata": metadata}


def webhook_url() -> str:
    """The URL to paste into Sarvam (Settings > Webhooks, or an inbound deployment's webhook)."""
    return f"{get_settings().public_base_url.rstrip('/')}/api/v1/webhooks/sarvam?token={url_token()}"


def _secrets(secret: str) -> list[bytes]:
    # Sarvam's docs disagree on whether the "whsec_" prefix is part of the HMAC key; accept both forms.
    keys = [secret]
    if secret.startswith("whsec_"):
        keys.append(secret.removeprefix("whsec_"))
    return [k.encode() for k in keys]


def sign(secret: str, timestamp: str, raw_body: str) -> str:
    """Sarvam-Signature value for a body (used by tests and local replays)."""
    return "sha256=" + hmac.new(secret.encode(), f"{timestamp}.{raw_body}".encode(), hashlib.sha256).hexdigest()


def verify_signature(secret: str, raw_body: str, signature: str | None, timestamp: str | None, now: float | None = None) -> bool:
    if not (secret and signature and timestamp):
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs((now or time.time()) - ts) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    provided = signature.strip().removeprefix("sha256=")
    msg = f"{timestamp}.{raw_body}".encode()
    return any(hmac.compare_digest(provided, hmac.new(k, msg, hashlib.sha256).hexdigest()) for k in _secrets(secret))


def _dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _first(variables: dict, names: tuple[str, ...]) -> Any:
    for n in names:
        v = variables.get(n)
        if v not in (None, ""):
            return v
    return None


class SarvamClient:
    """Minimal REST client for the Sarvam Voice Agents APIs Kokila uses (auth: X-API-Key)."""

    def __init__(self, api_key: str, base_url: str, org_id: str, workspace_id: str, transport: httpx.BaseTransport | None = None):
        self.org_id, self.workspace_id = org_id, workspace_id
        self._http = httpx.Client(base_url=base_url.rstrip("/"), headers={"X-API-Key": api_key}, timeout=20.0, transport=transport)

    def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            resp = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Sarvam connection error: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            detail = ""
            try:
                body = resp.json()
                detail = json.dumps(body.get("detail", body))[:300] if isinstance(body, dict) else ""
            except ValueError:
                detail = resp.text[:200]
            hint = {401: "check SARVAM_API_KEY", 403: "the API key cannot use this workspace", 404: "check the Sarvam org/workspace/agent IDs"}.get(
                resp.status_code
            )
            msg = f"Sarvam API error {resp.status_code}" + (f": {detail}" if detail else "") + (f" ({hint})" if hint else "")
            raise ProviderError(msg, retryable=resp.status_code >= 500 or resp.status_code == 429)
        return resp

    def start_outbound(self, body: dict) -> str:
        path = f"/outbounds/v1/orgs/{self.org_id}/workspaces/{self.workspace_id}/outbounds"
        attempt_id = self._request("POST", path, json=body).json().get("attempt_id")
        if not attempt_id:
            raise ProviderError("Sarvam accepted the call but returned no attempt_id", retryable=False)
        return str(attempt_id)

    def _deployments(self) -> str:
        return f"/app-authoring/v1/orgs/{self.org_id}/workspaces/{self.workspace_id}/deployments"

    def create_deployment(self, body: dict) -> dict:
        return self._request("POST", self._deployments(), json=body).json()

    def update_deployment(self, deployment_id: str, body: dict) -> dict:
        return self._request("PATCH", f"{self._deployments()}/{quote(deployment_id, safe='')}", json=body).json()

    def set_deployment_status(self, deployment_id: str, action: str) -> dict:
        return self._request("PUT", f"{self._deployments()}/{quote(deployment_id, safe='')}/status", json={"action": action}).json()

    def delete_deployment(self, deployment_id: str) -> None:
        self._request("DELETE", f"{self._deployments()}/{quote(deployment_id, safe='')}")

    def _analytics(self, app_id: str, kind: str, interaction_id: str) -> str:
        return f"/analytics/v1/{self.org_id}/{self.workspace_id}/{quote(app_id, safe='')}/{kind}/{quote(interaction_id, safe='')}"

    def transcript(self, app_id: str, interaction_id: str) -> list[dict]:
        return self._request("GET", self._analytics(app_id, "transcripts", interaction_id)).json().get("messages") or []

    def recording(self, app_id: str, interaction_id: str) -> tuple[bytes, str]:
        resp = self._request("GET", self._analytics(app_id, "recordings", interaction_id))
        return resp.content, resp.headers.get("content-type", "audio/wav")


class SarvamVoiceProvider(VoiceProvider):
    name = "sarvam"
    capabilities = frozenset({"create_agent", "update_agent", "outbound", "inbound_route", "fetch_call", "webhook_verify", "recording"})
    supported_languages = frozenset(SARVAM_LANGS)

    def __init__(self, client: SarvamClient | None = None):
        self._client = client

    @staticmethod
    def require_configured() -> None:
        missing = get_settings().sarvam_missing()
        if missing:
            raise ProviderError(f"Sarvam is not configured: set {', '.join(missing)}", retryable=False)

    @property
    def client(self) -> SarvamClient:
        if self._client is None:
            s = get_settings()
            self._client = SarvamClient(s.sarvam_api_key, s.sarvam_api_base, s.sarvam_org_id, s.sarvam_workspace_id)
        return self._client

    # ---- agents: the workspace's agent lives in Kokila; Manima's runtime agent in Sarvam speaks it ----------------
    def _ref(self, spec: AgentSpec, suffix: str | None = None) -> ProviderAgentRef:
        self.require_configured()
        if spec.language not in SARVAM_LANGS:
            raise UnsupportedCapability(self.name, f"language:{spec.language}")
        s = get_settings()
        return ProviderAgentRef(agent_id=agent_ref(s.sarvam_runtime_app_id, s.sarvam_runtime_app_version, suffix))

    def create_agent(self, spec: AgentSpec) -> ProviderAgentRef:
        return self._ref(spec)

    def update_agent(self, ref: ProviderAgentRef, spec: AgentSpec) -> ProviderAgentRef:
        suffix = ref.agent_id.split("#", 1)[1] if "#" in ref.agent_id else None
        return self._ref(spec, suffix)  # follows the current runtime agent version

    # ---- calls -----------------------------------------------------------------------------------------------
    def initiate_outbound_call(self, req: OutboundRequest) -> str:
        self.require_configured()
        split_agent_ref(req.provider_agent_id)  # a Kokila agent published for Sarvam
        s = get_settings()
        app_id, version = s.sarvam_runtime_app_id, s.sarvam_runtime_app_version  # always dial the current runtime version
        variables, overrides = call_context(req.provider_agent_id, req.from_number)  # checks before anything is reserved
        from app.core.ratelimit import get_redis

        r = get_redis()
        idem = f"sv:idem:{req.idempotency_key}"
        if not r.set(idem, "pending", nx=True, ex=IDEM_TTL):
            held = r.get(idem)
            held = held.decode() if isinstance(held, bytes) else held
            if held and held != "pending":
                return held  # this request already rang the person: never ring twice
            raise ProviderError("This call is already being placed", retryable=True)
        variables.update({k: v for k, v in req.dynamic_variables.items() if v not in (None, "")})
        app_config: dict[str, Any] = {
            "app_id": app_id,
            "app_version": version,
            "connection_config": {"connection_id": line_connection(req.from_number), "agent_phone_number": req.from_number},
            "agent_variables": variables,
        }
        if overrides:
            app_config["app_overrides"] = overrides
        metadata = {**req.metadata, "kokila_from": req.from_number, "kokila_to": req.to_number, "kokila_agent": req.provider_agent_id}
        body = {"app_config": app_config, "user_config": {"user_phone_number": req.to_number}, "webhook_config": webhook_config(metadata)}
        try:
            attempt_id = self.client.start_outbound(body)
        except ProviderError:
            r.delete(idem)  # nothing rang; a retry may dial again
            raise
        r.set(idem, attempt_id, ex=IDEM_TTL)
        return attempt_id

    def configure_inbound_route(self, phone_e164: str, provider_agent_id: str | None, inbound_webhook_url: str) -> None:
        # Inbound lines are managed by app.telephony.store.sync_line (Sarvam deployments per rented number).
        self.require_configured()

    def terminate_call(self, provider_call_id: str) -> None:
        raise ProviderError("Sarvam has no API to end a live call; end it from the Sarvam dashboard", retryable=False)

    def fetch_call(self, provider_call_id: str) -> NormalizedEvent:
        return NormalizedEvent(event_type="call_fetched", provider_call_id=provider_call_id, dedupe_key=f"fetch:{provider_call_id}")

    def fetch_recording(self, app_id: str, interaction_id: str) -> tuple[bytes, str]:
        self.require_configured()
        return self.client.recording(app_id, interaction_id)

    # ---- webhooks --------------------------------------------------------------------------------------------
    def signature_from(self, headers: dict[str, str], query: dict[str, str]) -> str | None:
        return json.dumps({"sig": headers.get("sarvam-signature"), "ts": headers.get("sarvam-timestamp"), "token": query.get("token")})

    def verify_webhook(self, raw_body: str, signature: str | None) -> bool:
        secret = get_settings().sarvam_webhook_secret
        if not secret or not signature:
            return False
        try:
            parts = json.loads(signature)
        except ValueError:
            return False
        if not isinstance(parts, dict):
            return False
        if verify_signature(secret, raw_body, parts.get("sig"), parts.get("ts")):
            return True
        token = parts.get("token")
        return isinstance(token, str) and hmac.compare_digest(token, url_token(secret))

    def normalize_event(self, payload: dict) -> NormalizedEvent:
        attempt_id = payload.get("attempt_id")
        interaction_id = payload.get("interaction_id")
        call_id = attempt_id or interaction_id
        if not call_id:
            raise ValueError("missing attempt_id/interaction_id")
        meta = (payload.get("webhook_config") or {}).get("metadata") or payload.get("metadata") or {}
        meta = meta if isinstance(meta, dict) else {}
        channel = payload.get("channel_info") or {}
        inbound = bool(payload.get("deployment_id")) and not attempt_id
        agent_number = payload.get("agent_phone_number") or channel.get("agent_phone_number") or meta.get("kokila_from")
        user_number = payload.get("user_phone_number") or meta.get("kokila_to")
        status = payload.get("status") or payload.get("connectivity_status") or ("connected" if inbound else None)
        connected = status == "connected" or (status is None and bool(interaction_id))

        turns = payload.get("interaction_transcript") or []
        segments = [
            {
                "role": "agent" if t.get("role") in ("agent", "assistant") else "user",
                "content": t.get("indic_text") or t.get("en_text") or "",
                "en": t.get("en_text"),
            }
            for t in turns
            if isinstance(t, dict)
        ]
        transcript = "\n".join(f"{'Agent' if s['role'] == 'agent' else 'User'}: {s['content']}" for s in segments) or None

        variables: dict[str, Any] = {}
        for key in ("final_agent_variables", "output_agent_variables"):
            if isinstance(payload.get(key), dict):
                variables.update(payload[key])
        analysis: dict[str, Any] = {
            k: v
            for k, v in variables.items()
            if isinstance(v, str | int | float | bool)
            and v != ""
            and not str(k).startswith(("_", "kokila_"))
            and k not in RUNTIME_INPUT_VARS
            and k not in SUMMARY_VARS + SENTIMENT_VARS + OUTCOME_VARS
        }
        outcome = _first(variables, OUTCOME_VARS)
        if isinstance(outcome, str) and outcome.lower() in OUTCOMES:
            analysis["outcome"] = outcome.lower()
        if payload.get("failure_reason"):
            analysis["failure_reason"] = str(payload["failure_reason"])[:300]
        if interaction_id:
            analysis["_sarvam_interaction_id"] = interaction_id
        if payload.get("app_id"):
            analysis["_sarvam_app_id"] = payload["app_id"]

        ended = _dt(payload.get("end_datetime")) or datetime.now(UTC)
        duration = payload.get("duration")
        summary = _first(variables, SUMMARY_VARS)
        sentiment = _first(variables, SENTIMENT_VARS)
        return NormalizedEvent(
            event_type="call_analyzed" if connected else "call_ended",
            provider_call_id=str(call_id),
            dedupe_key=f"sarvam:{call_id}:final",
            provider_agent_id=meta.get("kokila_agent") if not inbound else None,  # inbound: the number's agent
            direction="inbound" if inbound else "outbound",
            from_number=user_number if inbound else agent_number,
            to_number=agent_number if inbound else user_number,
            provider_status=status,
            started_at=_dt(payload.get("start_datetime")),
            ended_at=ended,
            duration_seconds=round(duration) if isinstance(duration, int | float) else None,
            transcript=transcript,
            segments=segments or None,
            summary=str(summary) if summary else None,
            sentiment=str(sentiment) if sentiment else None,
            analysis=analysis,
            disconnection_reason=STATUS_REASON.get(status or "", "call_completed" if connected else "dial_failed"),
            metadata=meta,
        )


# ---- Kokila-side context for calls carried by Sarvam ------------------------------------------------------------------
def line_connection(e164: str) -> str:
    """Telephony connection a number belongs to (store override, else SARVAM_CONNECTION_ID)."""
    from sqlalchemy import select

    from app.db.session import SessionLocal
    from app.telephony.models import PlatformNumber

    with SessionLocal() as db:
        conn = db.scalar(select(PlatformNumber.connection_id).where(PlatformNumber.e164 == e164))
    return conn or get_settings().sarvam_connection_id


def agent_variables(db: Any, tenant: Any, agent: Any) -> tuple[dict[str, str], dict[str, Any]]:
    """Agent variables + app_overrides that make Manima's runtime agent speak as this workspace's published agent."""
    from app.agents.models import AgentVersion
    from app.agents.router import AgentConfig
    from app.agents.spec import build_agent_spec

    version = db.get(AgentVersion, agent.published_version_id) if agent.published_version_id else None
    if version is None:
        raise ProviderError("Publish the agent first", retryable=False)
    cfg = AgentConfig.model_validate(version.config).model_dump()
    spec = build_agent_spec(db, tenant, agent, cfg)
    variables = {
        "kokila_instructions": spec.system_prompt,
        "kokila_greeting": spec.greeting,
        "kokila_company": tenant.name,
        "kokila_language": LANG_NAMES.get(spec.language, "English"),
        "kokila_tools": ",".join(cfg.get("allowed_tools") or []),
        "kokila_transfer_number": (cfg.get("escalation") or {}).get("transfer_number") or "",
        "kokila_tool_token": make_tool_token(str(tenant.id), str(agent.id)),
    }  # exactly the runtime agent's variables: Sarvam rejects a call that sends any variable the agent lacks
    overrides = {"initial_bot_message": spec.greeting, "initial_language_name": LANG_NAMES.get(spec.language, "English")}
    return variables, overrides


def call_context(provider_agent_id: str, from_number: str | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    from sqlalchemy import select

    from app.agents.models import Agent
    from app.db.session import SessionLocal
    from app.tenants.models import Tenant

    with SessionLocal() as db:
        agent = db.scalar(select(Agent).where(Agent.provider == "sarvam", Agent.provider_agent_id == provider_agent_id))
        tenant = db.get(Tenant, agent.tenant_id) if agent else None
        if agent is None or tenant is None:
            raise ProviderError("Unknown agent; publish it again", retryable=False)
        if from_number is not None:
            from app.core.demo import is_public_demo
            from app.telephony.models import PhoneNumber

            conds = [PhoneNumber.tenant_id == tenant.id, PhoneNumber.e164 == from_number, PhoneNumber.status == "active"]
            if not is_public_demo():  # the public demo does not charge number rent (see charge_number_rentals)
                conds.append(PhoneNumber.rental_status != "overdue")
            own = db.scalar(select(PhoneNumber.id).where(*conds))
            if own is None:  # numbers are shared platform stock: only call from a number this workspace rents
                raise ProviderError("Call from one of your own active Kokila numbers", retryable=False)
        return agent_variables(db, tenant, agent)
