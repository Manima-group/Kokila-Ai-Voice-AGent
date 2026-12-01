"""Outpero-parity features: performance, live activity, leads/conversations, workspace settings, inbound, drafting, public API."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.campaigns.models import Campaign
from app.campaigns.service import dispatch_campaign
from app.contacts.models import Contact, Lead
from app.developers.models import ApiRequestLog
from app.telephony.models import Call, PhoneNumber
from tests.conftest import grant_plan, make_published_agent, mock_provider, post_signed, register
from tests.test_campaigns import IN_HOURS

WH = "/api/v1/webhooks/mock"


def _tenant(client, db):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    agent = make_published_agent(client, h)
    num = client.post("/api/v1/phone-numbers", json={"e164": "+918041230000", "outbound_enabled": True, "number_type": "service"}, headers=h).json()
    return h, tid, agent, num


def _call(db, tid, agent_id, **kw):
    defaults = dict(
        tenant_id=uuid.UUID(tid),
        provider="mock",
        provider_call_id=f"c-{uuid.uuid4().hex[:10]}",
        direction="outbound",
        agent_id=uuid.UUID(agent_id),
        from_number="+918041230000",
        to_number="+919845011111",
        status="completed",
        outcome="interested",
        duration_seconds=60,
        is_mock=False,
        extracted={},
    )
    defaults.update(kw)
    c = Call(**defaults)
    db.add(c)
    db.commit()
    return c


# --- Performance & live ---------------------------------------------------------------------------------------


def test_performance_metrics_funnel_channels_hours(client, db):
    h, tid, agent, _ = _tenant(client, db)
    _call(db, tid, agent["id"], outcome="interested", duration_seconds=90)
    _call(db, tid, agent["id"], outcome="appointment_confirmed", duration_seconds=120)
    _call(db, tid, agent["id"], status="failed", outcome="no_answer", duration_seconds=0)
    _call(db, tid, agent["id"], status="failed", outcome="failed", duration_seconds=0)  # technical failure
    _call(db, tid, agent["id"], direction="inbound", outcome="not_interested", duration_seconds=20)
    _call(db, tid, agent["id"], is_mock=True)  # excluded by default
    p = client.get("/api/v1/insights/performance?days=7", headers=h).json()
    assert p["calls"] == 5 and p["connected"] == 3 and p["connect_rate"] == 0.6
    assert p["conversion"] == round(2 / 3, 4) and p["success_rate"] == 0.8 and p["avg_call_seconds"] == round((90 + 120 + 20) / 3)
    assert [f["count"] for f in p["funnel"]] == [5, 3, 2, 2, 1]
    ch = {c["channel"]: c for c in p["by_channel"]}
    assert ch["inbound"]["calls"] == 1 and ch["direct"]["calls"] == 4
    assert sum(x["calls"] for x in p["busiest_hours"]) == 5 and len(p["busiest_hours"]) == 24
    assert sum(d["calls"] for d in p["series"]) == 5
    only_inbound = client.get("/api/v1/insights/performance?channel=inbound", headers=h).json()
    assert only_inbound["calls"] == 1
    issues = client.get("/api/v1/insights/performance?issues_only=true", headers=h).json()
    assert issues["calls"] == 1
    assert client.get("/api/v1/insights/performance?min_duration=100", headers=h).json()["calls"] == 1
    assert client.get("/api/v1/insights/performance?include_mock=true", headers=h).json()["calls"] == 6


def test_live_activity(client, db):
    h, tid, agent, _ = _tenant(client, db)
    _call(db, tid, agent["id"], status="in_progress", outcome=None)
    _call(db, tid, agent["id"], status="ringing", outcome=None)
    _call(db, tid, agent["id"], status="completed", ended_at=datetime.now(UTC), outcome=None)
    live = client.get("/api/v1/insights/live", headers=h).json()
    assert live["on_calls_now"] == 2 and live["talking"] == 1 and live["ringing"] == 1
    assert live["calls_per_min"] == 0.6 and live["waiting_for_result"] == 1


# --- Leads & conversations ------------------------------------------------------------------------------------


def test_leads_summary_filters_and_export(client, db):
    h, tid, _, _ = _tenant(client, db)
    t = uuid.UUID(tid)
    for i, (status, score, outcome, follow) in enumerate(
        [("qualified", 80, "interested", None), ("new", 10, "callback_requested", datetime.now(UTC)), ("contacted", 30, "not_interested", None)]
    ):
        c = Contact(tenant_id=t, phone_e164=f"+9198450000{i:02d}", name=f"Lead {i}", tags=[], attributes={}, source="manual")
        db.add(c)
        db.flush()
        db.add(
            Lead(
                tenant_id=t,
                contact_id=c.id,
                status=status,
                score=score,
                last_outcome=outcome,
                next_follow_up_at=follow,
                source="campaign",
                qualification={"budget": "=HYPERLINK(1)"} if i == 0 else {},
            )
        )
    db.commit()
    r = client.get("/api/v1/insights/leads", headers=h).json()
    assert r["summary"]["total"] == 3 and r["summary"]["qualified"] == 1 and r["summary"]["pending_callback"] == 1 and r["summary"]["hot"] == 1
    assert r["summary"]["by_status"] == {"qualified": 1, "new": 1, "contacted": 1}
    assert client.get("/api/v1/insights/leads?hot_only=true", headers=h).json()["items"][0]["name"] == "Lead 0"
    assert client.get("/api/v1/insights/leads?q=Lead 2", headers=h).json()["total"] == 1
    assert client.get("/api/v1/insights/leads?q=HYPERLINK", headers=h).json()["total"] == 1  # searches captured info
    assert client.get("/api/v1/insights/leads?sort=score", headers=h).json()["items"][0]["score"] == 80
    csv_text = client.get("/api/v1/insights/leads.csv", headers=h).text
    lines = csv_text.splitlines()
    assert lines[0].startswith("name,phone,status") and "budget" in lines[0] and len(lines) == 4
    assert "'=HYPERLINK(1)" in csv_text  # spreadsheet formula injection neutralised


def test_conversations_summary_and_export_masking(client, db):
    from tests.conftest import add_member

    h, tid, agent, _ = _tenant(client, db)
    _call(db, tid, agent["id"], summary="Wants 2BHK")
    _call(db, tid, agent["id"], status="failed", outcome="no_answer", duration_seconds=0)
    s = client.get("/api/v1/insights/conversations", headers=h).json()
    assert s["calls"] == 2 and s["qualified_people"] == 1
    admin_csv = client.get("/api/v1/insights/conversations.csv", headers=h).text
    assert "+919845011111" in admin_csv and "Wants 2BHK" in admin_csv
    viewer_h, _ = add_member(client, h, "VIEWER")
    viewer_csv = client.get("/api/v1/insights/conversations.csv", headers=viewer_h).text
    assert "+919845011111" not in viewer_csv  # viewers get masked numbers


# --- Workspace ------------------------------------------------------------------------------------------------


def test_smart_followups_toggle_and_forget_caller(client, db):
    h, tid, agent, num = _tenant(client, db)
    contact = client.post("/api/v1/contacts", json={"phone": "9845012345", "name": "Anita"}, headers=h).json()
    _call(db, tid, agent["id"], contact_id=uuid.UUID(contact["id"]), summary="Asked for a Saturday visit", to_number="+919845012345")
    rc = client.get("/api/v1/workspace/remembered-callers", headers=h).json()
    assert rc["total"] == 1 and rc["items"][0]["last_summary"] == "Asked for a Saturday visit"

    from app.campaigns.service import caller_memory

    db.expire_all()
    c = db.get(Contact, uuid.UUID(contact["id"]))
    assert "Saturday" in caller_memory(db, uuid.UUID(tid), c)["previous_call_summary"]
    assert client.patch("/api/v1/workspace/calling-settings", json={"smart_followups": False}, headers=h).json()["smart_followups"] is False
    db.expire_all()
    assert caller_memory(db, uuid.UUID(tid), db.get(Contact, c.id))["previous_call_summary"] == ""
    client.patch("/api/v1/workspace/calling-settings", json={"smart_followups": True}, headers=h)
    assert client.post(f"/api/v1/workspace/remembered-callers/{contact['id']}/forget", headers=h).json()["status"] == "forgotten"
    db.expire_all()
    assert caller_memory(db, uuid.UUID(tid), db.get(Contact, c.id))["previous_call_summary"] == ""
    assert client.get("/api/v1/workspace/remembered-callers", headers=h).json()["total"] == 0


def test_getting_started_checklist(client, db):
    h, tid, _ = register(client)
    grant_plan(db, tid)
    g = client.get("/api/v1/workspace/getting-started", headers=h).json()
    assert g["total"] == 6 and g["next"]["key"] == "agent"
    make_published_agent(client, h)
    client.post("/api/v1/phone-numbers", json={"e164": "+918041230000", "outbound_enabled": True}, headers=h)
    g = client.get("/api/v1/workspace/getting-started", headers=h).json()
    assert {s["key"] for s in g["steps"] if s["done"]} == {"business", "agent", "number", "funds"} and g["next"]["key"] == "test"


def test_inbound_overview_missed_and_callback_routing(client, db):
    h, tid, agent, num = _tenant(client, db)
    ov = client.get("/api/v1/workspace/inbound", headers=h).json()
    assert ov["answering"] is False and [c["done"] for c in ov["checklist"]] == [True, False, False]
    # A lead the agent called rings the number back: same agent answers (smart follow-ups on by default)
    lead = client.post("/api/v1/contacts", json={"phone": "9845077777", "name": "Kiran"}, headers=h).json()
    _call(
        db, tid, agent["id"], phone_number_id=uuid.UUID(num["id"]), to_number="+919845077777", contact_id=uuid.UUID(lead["id"]), summary="Interested in plots"
    )
    r = post_signed(client, WH, {"event": "call_inbound", "call_inbound": {"from_number": "+919845077777", "to_number": "+918041230000"}}).json()[
        "call_inbound"
    ]
    assert r["override_agent_id"] == agent["provider_agent_id"] and r["metadata"]["kokila_callback"] == "1"
    assert "plots" in r["dynamic_variables"]["previous_call_summary"]
    # A stranger calling a number with no receptionist is not answered
    r = post_signed(client, WH, {"event": "call_inbound", "call_inbound": {"from_number": "+919845088888", "to_number": "+918041230000"}}).json()
    assert r == {"call_inbound": {}}
    # Receptionist attached -> answering
    rec = make_published_agent(client, h, name="Front desk", template="receptionist")
    client.patch(f"/api/v1/agents/{rec['id']}", json={"channel": "inbound"}, headers=h)
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": rec["id"]}, headers=h)
    ov = client.get("/api/v1/workspace/inbound", headers=h).json()
    assert ov["answering"] is True and all(c["done"] for c in ov["checklist"])
    _call(
        db,
        tid,
        agent["id"],
        direction="inbound",
        from_number="+919845099999",
        to_number="+918041230000",
        status="failed",
        outcome="no_answer",
        duration_seconds=0,
    )
    missed = client.get("/api/v1/workspace/inbound/missed", headers=h).json()["items"]
    assert missed[0]["phone"] == "+919845099999" and missed[0]["missed_calls"] == 1 and missed[0]["called_back"] is False


def test_overdue_number_stops_answering(client, db):
    h, tid, agent, num = _tenant(client, db)
    client.patch(f"/api/v1/phone-numbers/{num['id']}", json={"inbound_agent_id": agent["id"]}, headers=h)
    n = db.get(PhoneNumber, uuid.UUID(num["id"]))
    n.rental_status = "overdue"
    db.commit()
    r = post_signed(client, WH, {"event": "call_inbound", "call_inbound": {"from_number": "+919845012345", "to_number": "+918041230000"}}).json()
    assert r == {"call_inbound": {}}


# --- Agent drafting -------------------------------------------------------------------------------------------


def test_draft_without_llm_uses_nearest_template(client, db):
    h, _, _ = register(client, "Bright Futures Academy")
    r = client.post(
        "/api/v1/agents/draft",
        json={
            "description": "Call every new admission enquiry from my Instagram ad and book a demo class for the weekend batch",
            "channel": "instant",
            "language": "te",
        },
        headers=h,
    ).json()
    assert r["generated_by"] == "template_match" and r["template"] == "coaching_enquiry" and r["channel"] == "instant"
    assert r["languages"] == ["te", "en"] and "Bright Futures Academy" in r["greeting"] and "Instagram" in r["instructions"]
    assert client.post("/api/v1/agents/draft", json={"description": "short", "channel": "bulk"}, headers=h).status_code == 422
    assert client.post("/api/v1/agents/draft", json={"description": "Answer calls for my clinic", "language": "fr"}, headers=h).status_code == 422


def test_draft_with_llm_is_validated(client, db):
    from app.assistant.llm import LLMReply, ToolCall, set_provider_override

    class FakeLLM:
        name, model = "fake", "fake-1"

        def chat(self, system, messages, tools):
            assert tools[0].name == "save_draft" and "inbound" in system
            return LLMReply(
                text="",
                tool_calls=[
                    ToolCall(
                        id="1",
                        name="save_draft",
                        args={
                            "name": "Clinic Receptionist",
                            "template": "hospital_appointments",
                            "greeting": "Hello, this is the AI assistant for City Clinic.",
                            "instructions": "Book consultations and answer timing questions.",
                            "call_flow": ["Greet", "Ask which doctor", "Offer slots", "Confirm"],
                            "outcome_fields": ["Doctor Name", "preferred-time"],
                            "allowed_tools": ["book_appointment", "not_a_tool"],
                        },
                    )
                ],
            )

    set_provider_override(FakeLLM())
    try:
        h, _, _ = register(client, "City Clinic")
        r = client.post(
            "/api/v1/agents/draft", json={"description": "Answer calls for my clinic and book doctor appointments", "channel": "inbound"}, headers=h
        ).json()
    finally:
        set_provider_override(None)
    assert r["generated_by"] == "llm:fake:fake-1" and r["name"] == "Clinic Receptionist"
    assert r["allowed_tools"] == ["book_appointment", "record_opt_out"]  # unknown tool dropped, opt-out enforced
    assert r["outcome_fields"] == ["doctor_name", "preferred_time"] and "CALL FLOW:\n1. Greet" in r["instructions"]


def test_agent_channel_and_natural_speech(client, db):
    from app.agents.templates import build_system_prompt

    h, _, _ = register(client)
    grant_plan(db, register(client)[1], code="x")  # unrelated tenant, ensures isolation of names
    r = client.post("/api/v1/agents", json={"name": "Instant caller", "template": "real_estate", "channel": "instant", "voice_tier": "premium"}, headers=h)
    assert r.status_code == 201 and r.json()["channel"] == "instant" and r.json()["voice_tier"] == "premium"
    assert client.patch(f"/api/v1/agents/{r.json()['id']}", json={"channel": "phone"}, headers=h).status_code == 422
    assert "SPEAKING STYLE" in build_system_prompt("Acme", {"instructions": "x", "natural_spoken": True}, [])
    assert "SPEAKING STYLE" not in build_system_prompt("Acme", {"instructions": "x", "natural_spoken": False}, [])


# --- Public API -----------------------------------------------------------------------------------------------


@pytest.fixture
def no_dispatch(monkeypatch):
    calls = []
    monkeypatch.setattr("app.leadsources.service.trigger_dispatch", lambda cid: calls.append(cid))
    return calls


def _key(client, h, scopes=None):
    r = client.post("/api/v1/developers/keys", json={"name": "CRM", **({"scopes": scopes} if scopes else {})}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def test_api_keys_auth_scopes_and_activity(client, db):
    h, tid, agent, num = _tenant(client, db)
    k = _key(client, h, scopes=["calls:read"])
    assert k["secret"].startswith("kk_live_") and "secret" not in client.get("/api/v1/developers/keys", headers=h).json()[0]
    auth = {"Authorization": f"Bearer {k['secret']}"}
    me = client.get("/api/v1/public/me", headers=auth).json()
    assert me["organization"]["id"] == tid and me["api_key"]["scopes"] == ["calls:read"]
    assert client.get("/api/v1/public/agents", headers=auth).json()[0]["id"] == agent["id"]
    r = client.post("/api/v1/public/calls", json={"agent_id": agent["id"], "phone": "9845011111"}, headers=auth)
    assert r.status_code == 403 and r.json()["error"]["code"] == "insufficient_scope"
    assert client.get("/api/v1/public/me", headers={"Authorization": "Bearer kk_live_nope"}).status_code == 401
    assert client.get("/api/v1/public/me").status_code == 401
    client.post(f"/api/v1/developers/keys/{k['id']}/revoke", headers=h)
    assert client.get("/api/v1/public/me", headers=auth).status_code == 401
    logs = client.get("/api/v1/developers/activity", headers=h).json()
    assert logs["total"] == 3  # requests with an unknown or revoked key are not attributable to a tenant
    assert client.get("/api/v1/developers/activity?result=errors", headers=h).json()["items"][0]["error_code"] == "insufficient_scope"
    ov = client.get("/api/v1/developers/overview", headers=h).json()
    assert ov["requests_30d"] == 3 and ov["errors_30d"] == 1 and ov["base_url"].endswith("/api/v1/public")


def test_public_call_dry_run_consent_idempotency_and_status(client, db, no_dispatch):
    h, tid, agent, num = _tenant(client, db)
    auth = {"Authorization": f"Bearer {_key(client, h)['secret']}"}
    body = {"agent_id": agent["id"], "phone": "9845011111", "name": "Ravi", "variables": {"course": "MBA"}}
    dry = client.post("/api/v1/public/calls", json={**body, "dry_run": True}, headers=auth).json()
    assert dry["dry_run"] is True and dry["would_queue"] is False
    assert {c["check"]: c["ok"] for c in dry["checks"]}["consent_and_do_not_call"] is False
    assert db.scalar(select(Contact).where(Contact.tenant_id == uuid.UUID(tid))) is None  # dry run changed nothing
    r = client.post("/api/v1/public/calls", json=body, headers=auth)
    assert r.status_code == 409 and r.json()["error"]["code"] == "call_not_allowed"
    consented = {**body, "consent": {"source": "web_form", "evidence": "Form #42 at 10:02"}}
    first = client.post("/api/v1/public/calls", json=consented, headers={**auth, "Idempotency-Key": "order-1042"})
    assert first.status_code == 202, first.text
    req = first.json()
    assert req["status"] == "eligible" and req["replayed"] is False
    assert no_dispatch == ([] if req["call"] == "scheduled_next_window" else [no_dispatch[0]])
    again = client.post("/api/v1/public/calls", json=consented, headers={**auth, "Idempotency-Key": "order-1042"}).json()
    assert again["replayed"] is True and again["request_id"] == req["request_id"]
    camp = db.scalar(select(Campaign).where(Campaign.tenant_id == uuid.UUID(tid), Campaign.kind == "api"))
    assert dispatch_campaign(db, camp, now=IN_HOURS)["dispatched"] == 1
    placed = mock_provider().placed[-1]
    assert placed.dynamic_variables["course"] == "MBA" and placed.dynamic_variables["customer_name"] == "Ravi"
    st = client.get(f"/api/v1/public/calls/{req['request_id']}", headers=auth).json()
    assert st["attempts"] == 1 and st["call"]["status"] == "provider_accepted"
    logs = db.scalars(select(ApiRequestLog).where(ApiRequestLog.tenant_id == uuid.UUID(tid))).all()
    assert all(not hasattr(x, "body") for x in logs) and any(x.idempotency_key == "order-1042" for x in logs)
    # Another tenant cannot read this request
    other_h, other_tid, _ = register(client, "Other")
    grant_plan(db, other_tid, code="other")
    other_auth = {"Authorization": f"Bearer {_key(client, other_h)['secret']}"}
    assert client.get(f"/api/v1/public/calls/{req['request_id']}", headers=other_auth).status_code == 404


def test_api_call_respects_suppression(client, db, no_dispatch):
    h, tid, agent, num = _tenant(client, db)
    auth = {"Authorization": f"Bearer {_key(client, h)['secret']}"}
    client.post("/api/v1/suppression", json={"phone": "9845011111", "reason": "dnd"}, headers=h)
    r = client.post(
        "/api/v1/public/calls", json={"agent_id": agent["id"], "phone": "9845011111", "consent": {"source": "web_form", "evidence": "x123"}}, headers=auth
    )
    assert r.status_code == 409 and "suppressed" in r.json()["error"]["message"]


def test_api_campaign_channel_is_direct(client, db, no_dispatch):
    h, tid, agent, num = _tenant(client, db)
    auth = {"Authorization": f"Bearer {_key(client, h)['secret']}"}
    client.post(
        "/api/v1/public/calls", json={"agent_id": agent["id"], "phone": "9845011111", "consent": {"source": "web_form", "evidence": "x123"}}, headers=auth
    )
    camp = db.scalar(select(Campaign).where(Campaign.kind == "api"))
    dispatch_campaign(db, camp, now=IN_HOURS)
    call = db.scalar(select(Call).where(Call.campaign_id == camp.id))
    call.is_mock = False
    call.created_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    by = {c["channel"]: c["calls"] for c in client.get("/api/v1/insights/performance", headers=h).json()["by_channel"]}
    assert by["direct"] == 1 and by["bulk"] == 0
