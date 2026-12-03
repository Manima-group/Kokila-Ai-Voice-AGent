"""Engine glue that does not need Pipecat: load the agent for a call, prompts, tools, transcript and analysis."""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.agents.models import Agent, AgentVersion
from app.agents.spec import build_agent_spec
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.tenants.models import Tenant
from app.voice.base import AgentSpec
from app.voice.providers.kokila import DEFAULT_SPEAKER, ENGINE_LANGS, SARVAM_SPEAKERS

SENTIMENTS = ("Positive", "Neutral", "Negative")
_VAR = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


@dataclass
class EngineSession:
    spec: AgentSpec
    locale: str  # e.g. hi-IN; "unknown" lets speech-to-text detect the language
    speaker: str
    transfer_number: str | None
    variables: dict[str, str] = field(default_factory=dict)

    @property
    def prompt(self) -> str:
        return render(self.spec.system_prompt, self.variables)

    @property
    def greeting(self) -> str:
        return render(self.spec.greeting, self.variables)


def render(text: str, variables: dict[str, str]) -> str:
    """Fill {{variable}} placeholders like Retell's dynamic variables; unknown ones become empty."""
    return _VAR.sub(lambda m: str(variables.get(m.group(1), "")), text or "")


def speaker_for(voice_id: str | None) -> str:
    """Sarvam speaker for an agent's Voice ID ("priya" or "sarvam-priya"); anything else uses the default voice."""
    name = (voice_id or "").strip().lower().removeprefix("sarvam-")
    return name if name in SARVAM_SPEAKERS else DEFAULT_SPEAKER


def load_session(ctx: dict[str, Any]) -> EngineSession | None:
    """The published agent that should handle this call, or None if it can no longer take calls."""
    from app.agents.router import AgentConfig

    with SessionLocal() as db:
        agent = db.scalar(select(Agent).where(Agent.provider == "kokila", Agent.provider_agent_id == ctx.get("agent")))
        if agent is None or agent.status != "published" or agent.published_version_id is None:
            return None
        tenant = db.get(Tenant, agent.tenant_id)
        version = db.get(AgentVersion, agent.published_version_id)
        if tenant is None or tenant.status != "active" or version is None:
            return None
        cfg = AgentConfig.model_validate(version.config).model_dump()
        spec = build_agent_spec(db, tenant, agent, cfg)
        langs = cfg.get("languages") or [spec.language]
        variables = {"company_name": tenant.name, **{str(k): str(v) for k, v in (ctx.get("variables") or {}).items()}}
        return EngineSession(
            spec=spec,
            locale=ENGINE_LANGS[spec.language] if len(langs) == 1 else "unknown",
            speaker=speaker_for(cfg.get("voice_id")),
            transfer_number=(cfg.get("escalation") or {}).get("transfer_number") or None,
            variables=variables,
        )


def function_tools(spec: AgentSpec) -> list[dict[str, Any]]:
    """Agent tools as plain function definitions: name, description, JSON-schema properties and required."""
    out = []
    for t in spec.tools:
        params = t.get("parameters") or {}
        out.append(
            {
                "name": t["name"],
                "kind": t.get("type", "custom"),
                "description": t.get("description", ""),
                "properties": params.get("properties") or {},
                "required": list(params.get("required") or []),
            }
        )
    return out


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def transcript(messages: list[Any]) -> tuple[str, list[dict[str, str]]]:
    """Retell-style transcript text and segments from LLM context messages (system and tool turns skipped)."""
    lines, segments = [], []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        text = _text(m.get("content")).strip()
        if not text:
            continue
        role = "agent" if m["role"] == "assistant" else "user"
        segments.append({"role": role, "content": text})
        lines.append(f"{'Agent' if role == 'agent' else 'User'}: {text}")
    return "\n".join(lines), segments


def analysis_instruction(spec: AgentSpec) -> str:
    fields = {f["name"]: (f.get("description", "") + (f" One of: {', '.join(f['choices'])}." if f.get("choices") else "")) for f in spec.post_call_fields}
    return (
        "You review a finished phone call between a business's voice agent and a customer. "
        "Reply with one JSON object only, no other text, with keys: "
        '"call_summary" (2-3 plain sentences in English), "user_sentiment" (Positive, Neutral or Negative), '
        f'"custom_analysis_data" (an object with exactly these keys: {json.dumps(fields, ensure_ascii=False)}). '
        "Use an empty string when the call does not say."
    )


def parse_analysis(raw: str | None, spec: AgentSpec) -> dict[str, Any]:
    """Validated analysis; anything malformed degrades to empty values rather than inventing data."""
    data: dict[str, Any] = {}
    if raw:
        m = re.search(r"\{.*\}", raw, re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                data = parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                data = {}
    raw_custom = data.get("custom_analysis_data")
    custom_in: dict[str, Any] = raw_custom if isinstance(raw_custom, dict) else {}
    custom: dict[str, str] = {}
    for f in spec.post_call_fields:
        v = custom_in.get(f["name"])
        v = "" if v is None else str(v).strip()[:500]
        if f.get("choices") and v not in f["choices"]:
            v = ""
        custom[f["name"]] = v
    sentiment = str(data.get("user_sentiment") or "").capitalize()
    return {
        "call_summary": str(data.get("call_summary") or "").strip()[:2000] or None,
        "user_sentiment": sentiment if sentiment in SENTIMENTS else "Unknown",
        "custom_analysis_data": {k: v for k, v in custom.items() if v},
    }


def llm_choice() -> tuple[str, str]:
    s = get_settings()
    model = s.voice_engine_llm_model or ("sarvam-105b-conversations" if s.voice_engine_llm == "sarvam" else "gpt-4.1-mini")
    return s.voice_engine_llm, model
