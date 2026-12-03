"""Kokila Voice (India): Plivo carries the call, the `voice` service talks (Pipecat + Sarvam).

Agents live in Kokila's own database, so "creating" one only validates that the engine can run it; the voice
service loads the published version when a call starts. Events are Retell-shaped and signed with
VOICE_ENGINE_SECRET, so they go through the same webhook pipeline as every other provider.
"""

import json
import secrets
import time

from retell.lib.webhook_auth import symmetric

from app.core.config import get_settings
from app.voice.base import AgentSpec, NormalizedEvent, OutboundRequest, ProviderAgentRef, ProviderError, UnsupportedCapability, VoiceProvider
from app.voice.providers.retell import normalize_retell_payload
from app.voice_engine import state
from app.voice_engine.plivo import PlivoClient

# Kokila language code -> Sarvam / Pipecat locale. All seven are supported by Saaras v4 (STT) and Bulbul v3 (TTS).
ENGINE_LANGS = {"en": "en-IN", "hi": "hi-IN", "te": "te-IN", "ta": "ta-IN", "kn": "kn-IN", "ml": "ml-IN", "mr": "mr-IN"}
DEFAULT_SPEAKER = "priya"
# Sarvam Bulbul v3 speakers (matches pipecat's SarvamTTSSpeakerV3). Set an agent's Voice ID to one of these.
SARVAM_SPEAKERS = frozenset(
    "aditya ritu priya neha rahul pooja rohan simran kavya amit dev ishita shreya ratan varun manan sumit roopa kabir aayan shubh "
    "ashutosh advait amelia sophia".split()
)


def engine_urls() -> dict[str, str]:
    base = get_settings().public_base_url.rstrip("/") + "/api/v1/voice-engine/plivo"
    return {"answer": f"{base}/answer", "hangup": f"{base}/hangup", "transfer": f"{base}/transfer"}


class KokilaVoiceProvider(VoiceProvider):
    name = "kokila"
    capabilities = frozenset({"create_agent", "update_agent", "outbound", "inbound_route", "terminate", "fetch_call", "webhook_verify", "transfer"})
    supported_languages = frozenset(ENGINE_LANGS)

    def __init__(self, plivo: PlivoClient | None = None):
        self._secret = get_settings().voice_engine_secret
        self._plivo = plivo

    @staticmethod
    def require_configured() -> None:
        missing = get_settings().voice_engine_missing()
        if missing:
            raise ProviderError(f"Kokila Voice is not configured: set {', '.join(missing)}", retryable=False)

    @property
    def plivo(self) -> PlivoClient:
        if self._plivo is None:
            s = get_settings()
            self._plivo = PlivoClient(s.plivo_auth_id, s.plivo_auth_token, s.plivo_api_base)
        return self._plivo

    # ---- agents ----------------------------------------------------------------------------------------------
    def _validate(self, spec: AgentSpec) -> None:
        self.require_configured()
        if spec.language not in ENGINE_LANGS:
            raise UnsupportedCapability(self.name, f"language:{spec.language}")

    def create_agent(self, spec: AgentSpec) -> ProviderAgentRef:
        self._validate(spec)
        return ProviderAgentRef(agent_id=f"kva_{secrets.token_hex(10)}")

    def update_agent(self, ref: ProviderAgentRef, spec: AgentSpec) -> ProviderAgentRef:
        self._validate(spec)
        return ref

    # ---- calls -----------------------------------------------------------------------------------------------
    def initiate_outbound_call(self, req: OutboundRequest) -> str:
        self.require_configured()
        call_id = state.new_call_id()
        held = state.claim_idempotency(req.idempotency_key, call_id)
        if held:
            return held  # same request already dialled (crash/retry): never ring the person twice
        state.save(
            call_id,
            {
                "direction": "outbound",
                "agent": req.provider_agent_id,
                "from": req.from_number,
                "to": req.to_number,
                "metadata": req.metadata,
                "variables": req.dynamic_variables,
            },
        )
        urls = engine_urls()
        try:
            request_uuid = self.plivo.make_call(
                from_e164=req.from_number,
                to_e164=req.to_number,
                answer_url=f"{urls['answer']}?cid={call_id}",
                hangup_url=f"{urls['hangup']}?cid={call_id}",
                time_limit=3600,
            )
        except ProviderError:
            state.release_idempotency(req.idempotency_key)  # nothing rang; a retry may dial again
            raise
        state.update(call_id, plivo_request_uuid=request_uuid)
        return call_id

    def configure_inbound_route(self, phone_e164: str, provider_agent_id: str | None, inbound_webhook_url: str) -> None:
        self.require_configured()
        urls = engine_urls()
        app_id = self.plivo.ensure_application(urls["answer"], urls["hangup"])
        self.plivo.assign_number(phone_e164, app_id)

    def terminate_call(self, provider_call_id: str) -> None:
        ctx = state.load(provider_call_id) or {}
        if not ctx.get("plivo_call_uuid"):
            raise ProviderError("Call is not connected yet", retryable=False)
        self.plivo.hangup(ctx["plivo_call_uuid"])

    def fetch_call(self, provider_call_id: str) -> NormalizedEvent:
        ctx = state.load(provider_call_id) or {}
        return NormalizedEvent(
            event_type="call_fetched",
            provider_call_id=provider_call_id,
            dedupe_key=f"fetch:{provider_call_id}",
            provider_agent_id=ctx.get("agent"),
            direction=ctx.get("direction"),
            from_number=ctx.get("from"),
            to_number=ctx.get("to"),
        )

    # ---- events ----------------------------------------------------------------------------------------------
    def sign(self, raw_body: str) -> str:
        if not self._secret:
            raise ProviderError("VOICE_ENGINE_SECRET not configured", retryable=False)
        return symmetric["sign"](raw_body, self._secret, int(time.time() * 1000))

    def signed(self, payload: dict) -> tuple[str, str]:
        body = json.dumps(payload, separators=(",", ":"))
        return body, self.sign(body)

    def verify_webhook(self, raw_body: str, signature: str | None) -> bool:
        return bool(self._secret) and bool(signature) and bool(symmetric["verify"](raw_body, self._secret, signature))

    def normalize_event(self, payload: dict) -> NormalizedEvent:
        return normalize_retell_payload(payload, self.name)
