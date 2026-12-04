"""Sarvam hosted voice agents: Kokila is the product, Sarvam carries and speaks the call.

How it fits together
* The voice agent itself (prompt, voice, languages, tools) is built in Sarvam's Voice Agents platform
  (dashboard or Sarvam's MCP server). A Kokila agent is *linked* to it with the Sarvam agent ID and version.
* Outbound calls (test calls, instant leads, campaigns) are placed by Kokila through Sarvam's instant-outbound
  API, so Kokila's consent, DNC, pacing and credit checks still decide who gets called.
* Inbound calls are answered by a Sarvam inbound deployment on the business number.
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
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from app.agents.templates import OUTCOMES
from app.core.config import get_settings
from app.voice.base import AgentSpec, NormalizedEvent, OutboundRequest, ProviderAgentRef, ProviderError, UnsupportedCapability, VoiceProvider

# Sarvam speaks 11 Indian languages and English; these are the ones Kokila offers.
SARVAM_LANGS = {"en", "hi", "te", "ta", "kn", "ml", "mr"}
SIGNATURE_TOLERANCE_SECONDS = 300
IDEM_TTL = 24 * 3600

# Sarvam attempt status -> Kokila disconnection reason (mapped to call status/outcome by calls.service.DISCONNECT_MAP)
STATUS_REASON = {"no_answer": "dial_no_answer", "busy": "dial_busy", "failed": "dial_failed"}
# Agent variables a Sarvam agent can set to tell Kokila how the call went (first match wins).
OUTCOME_VARS = ("outcome", "call_outcome", "disposition", "call_disposition")
SUMMARY_VARS = ("summary", "call_summary")
SENTIMENT_VARS = ("sentiment", "call_sentiment")


def agent_ref(app_id: str, app_version: int | str) -> str:
    return f"{app_id}@{app_version}"


def split_agent_ref(ref: str) -> tuple[str, int]:
    app_id, sep, version = (ref or "").rpartition("@")
    if not sep or not app_id or not version.isdigit():
        raise ProviderError("This agent is not linked to a Sarvam agent. Set the Sarvam agent ID and version, then publish again.", retryable=False)
    return app_id, int(version)


def url_token(secret: str | None = None) -> str:
    """Token Kokila puts in the webhook URL it gives Sarvam (for unsigned inline-URL deliveries)."""
    secret = secret if secret is not None else get_settings().sarvam_webhook_secret
    if not secret:
        raise ProviderError("SARVAM_WEBHOOK_SECRET not configured", retryable=False)
    return hmac.new(secret.encode(), b"kokila-sarvam-webhook-url", hashlib.sha256).hexdigest()[:40]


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

    # ---- agents: built in Sarvam, linked in Kokila ---------------------------------------------------------------
    def _link(self, spec: AgentSpec) -> ProviderAgentRef:
        self.require_configured()
        if spec.language not in SARVAM_LANGS:
            raise UnsupportedCapability(self.name, f"language:{spec.language}")
        app_id = (spec.external or {}).get("sarvam_app_id")
        version = (spec.external or {}).get("sarvam_app_version")
        if not app_id or not version:
            raise ProviderError(
                "Link this agent to your Sarvam agent first: enter the Sarvam agent ID and version (Sarvam > Voice Agents > your agent), then publish.",
                retryable=False,
            )
        return ProviderAgentRef(agent_id=agent_ref(str(app_id).strip(), int(version)))

    def create_agent(self, spec: AgentSpec) -> ProviderAgentRef:
        return self._link(spec)

    def update_agent(self, ref: ProviderAgentRef, spec: AgentSpec) -> ProviderAgentRef:
        return self._link(spec)  # the linked Sarvam agent/version may have changed

    # ---- calls -----------------------------------------------------------------------------------------------
    def initiate_outbound_call(self, req: OutboundRequest) -> str:
        self.require_configured()
        app_id, version = split_agent_ref(req.provider_agent_id)
        from app.core.ratelimit import get_redis

        r = get_redis()
        idem = f"sv:idem:{req.idempotency_key}"
        if not r.set(idem, "pending", nx=True, ex=IDEM_TTL):
            held = r.get(idem)
            held = held.decode() if isinstance(held, bytes) else held
            if held and held != "pending":
                return held  # this request already rang the person: never ring twice
            raise ProviderError("This call is already being placed", retryable=True)
        app_config: dict[str, Any] = {
            "app_id": app_id,
            "app_version": version,
            "connection_config": {"connection_id": get_settings().sarvam_connection_id, "agent_phone_number": req.from_number},
        }
        if req.dynamic_variables:
            app_config["agent_variables"] = {k: v for k, v in req.dynamic_variables.items() if v not in (None, "")}
        metadata = {**req.metadata, "kokila_from": req.from_number, "kokila_to": req.to_number, "kokila_agent": req.provider_agent_id}
        body = {"app_config": app_config, "user_config": {"user_phone_number": req.to_number}, "webhook_config": {"url": webhook_url(), "metadata": metadata}}
        try:
            attempt_id = self.client.start_outbound(body)
        except ProviderError:
            r.delete(idem)  # nothing rang; a retry may dial again
            raise
        r.set(idem, attempt_id, ex=IDEM_TTL)
        return attempt_id

    def configure_inbound_route(self, phone_e164: str, provider_agent_id: str | None, inbound_webhook_url: str) -> None:
        # Sarvam answers the number through an inbound deployment created in Sarvam (number -> agent). Kokila only
        # needs the number registered so incoming-call webhooks resolve to the right workspace.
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
        analysis: dict[str, Any] = {k: v for k, v in variables.items() if isinstance(v, str | int | float | bool) and not str(k).startswith("_")}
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
            provider_agent_id=agent_ref(payload["app_id"], payload["app_version"]) if payload.get("app_id") and payload.get("app_version") else None,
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
