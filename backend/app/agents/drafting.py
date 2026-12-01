"""Draft an agent ("AI employee") from a plain-language job description.

With an LLM configured (LLM_PROVIDER + LLM_MODEL) the draft is written by the model through a strict tool schema and
validated. Without one, the nearest industry template is used and the draft says so (``generated_by``); nothing is
presented as AI-written when it is not.
"""

from __future__ import annotations

import logging
import re

from app.agents.templates import LANGUAGES, TEMPLATES, TOOLS

log = logging.getLogger("kokila.agents.drafting")
CHANNELS = ("instant", "bulk", "inbound")

KEYWORDS: dict[str, tuple[str, ...]] = {
    "loan_insurance": ("loan", "emi", "insurance", "policy", "kyc", "renewal", "credit card", "bfsi", "premium due"),
    "real_estate": ("site visit", "flat", "plot", "villa", "property", "apartment", "real estate", "bhk", "builder"),
    "college_admissions": ("admission", "college", "university", "student", "course"),
    "coaching_enquiry": ("coaching", "tuition", "demo class", "batch", "classes", "institute"),
    "hospital_appointments": ("hospital", "clinic", "doctor", "patient", "consultation", "opd"),
    "car_dealership": ("car", "bike", "test drive", "dealership", "showroom", "vehicle"),
    "ecommerce_orders": ("order", "cod", "delivery", "e-commerce", "ecommerce", "cart"),
    "restaurant_reservations": ("restaurant", "table", "reservation", "dine"),
    "recruitment_screening": ("candidate", "job", "hiring", "recruit", "interview", "resume"),
    "interiors_construction": ("interior", "modular kitchen", "renovation", "construction", "contractor", "wardrobe"),
    "appointment_booking": ("appointment", "book a slot", "booking", "salon", "spa"),
    "customer_support": ("support", "complaint", "ticket", "issue", "refund"),
    "receptionist": ("receptionist", "answer calls", "front desk", "take messages"),
}
DEFAULT_BY_CHANNEL = {"instant": "sales_followup", "bulk": "sales_followup", "inbound": "receptionist"}


def match_template(description: str, channel: str) -> str:
    text = description.lower()
    best, score = DEFAULT_BY_CHANNEL[channel], 0
    for tpl, words in KEYWORDS.items():
        s = sum(1 for w in words if w in text)
        if s > score and tpl in TEMPLATES:
            best, score = tpl, s
    return best


def _name_for(template: str, channel: str) -> str:
    label = TEMPLATES[template]["label"]
    return {"instant": f"{label} · Instant", "bulk": f"{label} · Campaign", "inbound": f"{label} · Receptionist"}[channel][:120]


def template_draft(description: str, channel: str, language: str, company: str, natural_spoken: bool) -> dict:
    tpl_key = match_template(description, channel)
    tpl = TEMPLATES[tpl_key]
    job = re.sub(r"\s+", " ", description.strip())
    instructions = f"YOUR JOB (from the business owner): {job}\n\n{tpl['instructions']}"
    return {
        "generated_by": "template_match",
        "template": tpl_key,
        "name": _name_for(tpl_key, channel),
        "channel": channel,
        "languages": [language] if language == "en" else [language, "en"],
        "natural_spoken": natural_spoken,
        "greeting": tpl["greeting"].format(company=company),
        "instructions": instructions[:8000],
        "allowed_tools": list(tpl["tools"]),
        "outcome_fields": list(tpl["outcome_fields"]),
        "call_flow": [],
    }


DRAFT_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Short role name for the agent, e.g. 'Admissions Caller'"},
        "template": {"type": "string", "enum": list(TEMPLATES)},
        "greeting": {"type": "string", "description": "Opening line. Must say it is an AI assistant calling on behalf of the company."},
        "instructions": {"type": "string", "description": "What the agent must do, in second person, concise"},
        "call_flow": {"type": "array", "items": {"type": "string"}, "description": "3-8 ordered steps of the call"},
        "outcome_fields": {"type": "array", "items": {"type": "string"}, "description": "snake_case details to capture, max 8"},
        "allowed_tools": {"type": "array", "items": {"type": "string", "enum": list(TOOLS)}},
    },
    "required": ["name", "template", "greeting", "instructions", "call_flow", "outcome_fields", "allowed_tools"],
}


def llm_draft(provider, description: str, channel: str, language: str, company: str, natural_spoken: bool) -> dict | None:
    from app.assistant.llm import LLMError, Tool

    system = (
        "You configure AI phone agents for Indian businesses. Draft one agent for the job described by the owner. "
        f"Company: {company}. Channel: {channel} (instant = calls brand-new leads within seconds; bulk = works through an "
        f"uploaded list; inbound = answers the business number). Primary language: {LANGUAGES.get(language, 'English')}. "
        "Never promise prices or facts you were not given; the agent must disclose it is an AI assistant. "
        "Respond only by calling save_draft."
    )
    try:
        reply = provider.chat(system, [{"role": "user", "content": description[:2000]}], [Tool("save_draft", "Save the agent draft", DRAFT_TOOL_SCHEMA)])
    except LLMError as exc:
        log.warning("LLM draft failed: %s", exc)
        return None
    call = next((c for c in reply.tool_calls if c.name == "save_draft"), None)
    if call is None:
        return None
    a = call.args
    tpl = a.get("template") if a.get("template") in TEMPLATES else match_template(description, channel)
    tools = [t for t in (a.get("allowed_tools") or []) if t in TOOLS] or list(TEMPLATES[tpl]["tools"])
    if "record_opt_out" not in tools:
        tools.append("record_opt_out")  # opt-out handling is mandatory
    fields = [re.sub(r"[^a-z0-9_]", "_", str(f).lower())[:40] for f in (a.get("outcome_fields") or [])][:8]
    flow = [str(s)[:300] for s in (a.get("call_flow") or [])][:8]
    instructions = str(a.get("instructions") or "")[:6000]
    if flow:
        instructions += "\n\nCALL FLOW:\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(flow))
    greeting = str(a.get("greeting") or TEMPLATES[tpl]["greeting"].format(company=company))[:500]
    if len(instructions) < 10:
        return None
    return {
        "generated_by": f"llm:{provider.name}:{provider.model}",
        "template": tpl,
        "name": str(a.get("name") or _name_for(tpl, channel))[:120],
        "channel": channel,
        "languages": [language] if language == "en" else [language, "en"],
        "natural_spoken": natural_spoken,
        "greeting": greeting,
        "instructions": instructions[:8000],
        "allowed_tools": tools,
        "outcome_fields": fields,
        "call_flow": flow,
    }


def draft_agent(description: str, channel: str, language: str, company: str, natural_spoken: bool = True) -> dict:
    from app.assistant.llm import configured_provider

    provider = configured_provider()
    if provider is not None:
        d = llm_draft(provider, description, channel, language, company, natural_spoken)
        if d is not None:
            return d
    return template_draft(description, channel, language, company, natural_spoken)
