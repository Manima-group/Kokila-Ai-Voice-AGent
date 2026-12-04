"""Build the provider-neutral AgentSpec for a published agent version (used by publish and by Kokila Voice)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.models import Agent, KnowledgeDocument, KnowledgeSource
from app.agents.templates import TOOLS, build_system_prompt, post_call_fields
from app.core.config import get_settings
from app.tenants.models import Tenant
from app.voice.base import AgentSpec


def _tools_payload(config: dict, provider: str) -> list[dict]:
    base = get_settings().public_base_url.rstrip("/")
    tools: list[dict] = [{"type": "end_call", "name": "end_call", "description": "End the call politely."}]
    for name in config.get("allowed_tools", []):
        t = TOOLS[name]
        tools.append(
            {
                "type": "custom",
                "name": name,
                "description": t["description"],
                "parameters": t["parameters"],
                "url": f"{base}/api/v1/webhooks/{provider}/tools/{name}",
                "speak_during_execution": False,
                "speak_after_execution": True,
            }
        )
    transfer = (config.get("escalation") or {}).get("transfer_number")
    if transfer:
        tools.append(
            {
                "type": "transfer_call",
                "name": "transfer_to_human",
                "description": "Transfer to a human operator.",
                "transfer_destination": {"type": "predefined", "number": transfer},
            }
        )
    return tools


def build_agent_spec(db: Session, tenant: Tenant, agent: Agent, cfg: dict) -> AgentSpec:
    knowledge = [
        (d.title, d.content)
        for d in db.scalars(
            select(KnowledgeDocument)
            .join(KnowledgeSource, KnowledgeSource.id == KnowledgeDocument.source_id)
            .where(
                KnowledgeSource.agent_id == agent.id,
                KnowledgeDocument.tenant_id == tenant.id,
                KnowledgeDocument.status == "active",
                KnowledgeDocument.flagged_injection.is_(False),
            )
        )
    ]
    base = get_settings().public_base_url.rstrip("/")
    return AgentSpec(
        name=f"{tenant.slug}:{agent.name}",
        system_prompt=build_system_prompt(tenant.name, cfg, knowledge),
        greeting=cfg["greeting"],
        language=cfg["languages"][0],
        voice_id=cfg["voice_id"],
        tools=_tools_payload(cfg, agent.provider),
        webhook_url=f"{base}/api/v1/webhooks/{agent.provider}",
        post_call_fields=post_call_fields(cfg),
        max_call_seconds=cfg["max_call_seconds"],
        external={k: cfg.get(k) for k in ("sarvam_app_id", "sarvam_app_version") if cfg.get(k)},
    )
