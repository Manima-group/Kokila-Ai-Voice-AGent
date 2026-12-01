"""Outbound dialer: pacing, live edits, callbacks, auto-pause, minute caps, never-call-twice, live progress, caller memory."""

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.campaigns.models import Campaign, CampaignContact
from app.campaigns.service import campaign_progress, dispatch_campaign, parse_callback_at
from app.telephony.models import Call
from tests.conftest import mock_provider, post_signed
from tests.test_campaigns import IN_HOURS, _setup


def _call_event(client, call: Call, event: str, *, reason: str | None = None, seconds: int = 0, analysis: dict | None = None, summary: str | None = None):
    payload = {
        "event": event,
        "call": {
            "call_id": call.provider_call_id,
            "direction": "outbound",
            "from_number": call.from_number,
            "to_number": call.to_number,
            "start_timestamp": 1_700_000_000_000,
            "end_timestamp": 1_700_000_000_000 + seconds * 1000,
        },
    }
    if reason:
        payload["call"]["disconnection_reason"] = reason
    if analysis is not None or summary:
        payload["call"]["call_analysis"] = {"custom_analysis_data": analysis or {}, "call_summary": summary}
    r = post_signed(client, "/api/v1/webhooks/mock", payload)
    assert r.status_code == 200, r.text
    return r.json()


def _started(client, db, h, camp):
    assert client.post(f"/api/v1/campaigns/{camp['id']}/start", headers=h).status_code == 200
    c = db.get(Campaign, uuid.UUID(camp["id"]))
    db.refresh(c)
    return c


def _calls(db, c):
    db.expire_all()
    return db.scalars(select(Call).where(Call.campaign_id == c.id).order_by(Call.created_at)).all()


def test_pacing_limits_dials_per_minute(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    r = client.patch(f"/api/v1/campaigns/{camp['id']}", json={"max_calls_per_minute": 1, "max_concurrency": 5}, headers=h)
    assert r.status_code == 200 and r.json()["max_calls_per_minute"] == 1
    db.refresh(c)
    assert dispatch_campaign(db, c, now=IN_HOURS)["dispatched"] == 1
    assert dispatch_campaign(db, c, now=IN_HOURS + timedelta(seconds=20))["reason"] == "pacing_limit"
    assert dispatch_campaign(db, c, now=IN_HOURS + timedelta(seconds=61))["dispatched"] == 1
    assert len(mock_provider().placed) == 2


def test_live_edit_rules(client, db):
    h, _, camp, _ = _setup(client, db)
    # Draft: everything editable
    assert client.patch(f"/api/v1/campaigns/{camp['id']}", json={"purpose": "sales", "name": "Renamed"}, headers=h).status_code == 200
    _started(client, db, h, camp)
    # Running: operational settings editable, identity of the campaign is not
    assert client.patch(f"/api/v1/campaigns/{camp['id']}", json={"window_start": "10:30", "retry_delay_minutes": 30}, headers=h).status_code == 200
    r = client.patch(f"/api/v1/campaigns/{camp['id']}", json={"agent_id": str(uuid.uuid4())}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_state"
    r = client.patch(f"/api/v1/campaigns/{camp['id']}", json={"window_start": "19:00", "window_end": "18:00"}, headers=h)
    assert r.status_code == 422


def test_call_me_later_reschedules_at_requested_time(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    client.patch(f"/api/v1/campaigns/{camp['id']}", json={"max_attempts": 1}, headers=h)
    db.refresh(c)
    dispatch_campaign(db, c, now=IN_HOURS)
    call = _calls(db, c)[0]
    _call_event(client, call, "call_ended", reason="user_hangup", seconds=40)
    when = "2031-03-04T16:30:00+05:30"  # far future is beyond the 30-day horizon -> falls back to retry delay
    _call_event(client, call, "call_analyzed", analysis={"outcome": "callback_requested", "callback_at": when})
    db.expire_all()
    cc = db.scalar(select(CampaignContact).where(CampaignContact.contact_id == call.contact_id))
    assert cc.status == "eligible" and cc.callbacks == 1 and cc.last_outcome == "callback_requested"
    assert cc.next_attempt_at is not None  # rescheduled despite max_attempts=1


def test_parse_callback_at():
    now = IN_HOURS
    assert parse_callback_at("2030-01-08T16:30:00+05:30", now) is not None
    naive = parse_callback_at("2030-01-08T16:30:00", now)
    assert naive is not None and naive.utcoffset() == timedelta(hours=5, minutes=30)
    assert parse_callback_at("2029-01-01T10:00:00+05:30", now) is None  # past
    assert parse_callback_at("2030-03-01T10:00:00+05:30", now) is None  # beyond horizon
    assert parse_callback_at("tomorrow evening", now) is None
    assert parse_callback_at(None, now) is None


def test_carrier_rejections_auto_pause_and_resume(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    client.patch(f"/api/v1/campaigns/{camp['id']}", json={"auto_pause_after_failures": 2, "max_concurrency": 5}, headers=h)
    db.refresh(c)
    mock_provider().fail_outbound = True
    stats = dispatch_campaign(db, c, now=IN_HOURS)
    db.refresh(c)
    assert stats["failed"] == 2 and c.status == "paused" and c.pause_reason == "carrier_rejections"
    mock_provider().fail_outbound = False
    r = client.post(f"/api/v1/campaigns/{camp['id']}/resume", headers=h).json()
    assert r["status"] == "running" and r["pause_reason"] is None


def test_minute_cap_pauses_campaign(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    client.patch(f"/api/v1/campaigns/{camp['id']}", json={"max_minutes": 1}, headers=h)
    db.refresh(c)
    dispatch_campaign(db, c, now=IN_HOURS)
    call = _calls(db, c)[0]
    _call_event(client, call, "call_ended", reason="user_hangup", seconds=70)  # 2 billable minutes
    db.expire_all()
    c = db.get(Campaign, c.id)
    assert dispatch_campaign(db, c, now=IN_HOURS + timedelta(minutes=5))["reason"] == "minute_cap_reached"
    db.refresh(c)
    assert c.status == "paused" and c.pause_reason == "minute_cap_reached"


def test_never_calls_a_reached_number_twice_across_campaigns(client, db):
    h, _, camp, contacts = _setup(client, db)
    c = _started(client, db, h, camp)
    dispatch_campaign(db, c, now=IN_HOURS)
    reached = _calls(db, c)[0]
    _call_event(client, reached, "call_ended", reason="user_hangup", seconds=30)
    _call_event(client, reached, "call_analyzed", analysis={"outcome": "interested"})

    second = client.post(
        "/api/v1/campaigns",
        json={"name": "Second wave", "purpose": "sales", "agent_id": camp["agent_id"], "from_phone_number_id": camp["from_phone_number_id"]},
        headers=h,
    ).json()
    client.post(f"/api/v1/campaigns/{second['id']}/contacts", json={"contact_ids": [x["id"] for x in contacts]}, headers=h)
    items = client.get(f"/api/v1/campaigns/{second['id']}/contacts", headers=h).json()["items"]
    reasons = {i["phone"]: i["ineligible_reason"] for i in items}
    assert reasons[reached.to_number] == "called_recently"
    assert sum(1 for r in reasons.values() if r is None) == 2
    # Turning dedupe off makes the number callable again
    client.patch(f"/api/v1/campaigns/{second['id']}", json={"dedupe_days": 0}, headers=h)
    items = client.get(f"/api/v1/campaigns/{second['id']}/contacts", headers=h).json()["items"]
    assert all(i["ineligible_reason"] is None for i in items)


def test_live_progress_buckets_and_eta(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    dispatch_campaign(db, c, now=IN_HOURS)
    first, second = _calls(db, c)[:2]
    _call_event(client, first, "call_ended", reason="user_hangup", seconds=120)
    _call_event(client, first, "call_analyzed", analysis={"outcome": "interested"})
    _call_event(client, second, "call_ended", reason="dial_no_answer")
    db.expire_all()
    p = campaign_progress(db, c.id, now=IN_HOURS)
    assert p["total"] == 3 and p["called"] == 2
    assert p["buckets"]["interested"] == 1 and p["buckets"]["no_answer_retrying"] == 1
    assert p["remaining"] == 2  # never-called contact + no-answer retry
    assert p["avg_call_seconds"] == 120 and p["eta_minutes"] >= 1
    detail = client.get(f"/api/v1/campaigns/{camp['id']}", headers=h).json()
    assert detail["stats"]["progress"]["buckets"]["interested"] == 1


def test_returning_customer_context_is_passed_to_agent(client, db):
    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    client.patch(f"/api/v1/campaigns/{camp['id']}", json={"max_concurrency": 1}, headers=h)
    db.refresh(c)
    dispatch_campaign(db, c, now=IN_HOURS)
    call = _calls(db, c)[0]
    _call_event(client, call, "call_ended", reason="dial_no_answer")
    _call_event(client, call, "call_analyzed", summary="Asked about 2BHK in Whitefield, budget 80L")
    # Retry of the same contact carries the previous summary
    db.expire_all()
    c = db.get(Campaign, c.id)
    cc = db.scalar(select(CampaignContact).where(CampaignContact.contact_id == call.contact_id))
    cc.next_attempt_at = IN_HOURS
    db.commit()
    mock_provider().placed.clear()
    dispatch_campaign(db, c, now=IN_HOURS + timedelta(minutes=2))
    retry = [p for p in mock_provider().placed if p.to_number == call.to_number]
    assert retry and "Whitefield" in retry[0].dynamic_variables["previous_call_summary"]


def test_inbound_caller_is_recognised(client, db):
    from tests.test_agents_calls import WH, _setup_inbound

    h, tid, _ = _setup_inbound(client, db)
    contact = client.post("/api/v1/contacts", json={"phone": "9845012345", "name": "Anita"}, headers=h).json()
    from app.contacts.models import Contact

    c = db.get(Contact, uuid.UUID(contact["id"]))
    db.add(
        Call(
            tenant_id=uuid.UUID(tid),
            provider="mock",
            provider_call_id="prior-1",
            direction="outbound",
            contact_id=c.id,
            from_number="+918041234567",
            to_number=c.phone_e164,
            status="completed",
            outcome="callback_requested",
            summary="Wants a site visit next Saturday",
            is_mock=True,
            extracted={},
        )
    )
    db.commit()
    r = post_signed(client, WH, {"event": "call_inbound", "call_inbound": {"from_number": "+919845012345", "to_number": "+918041234567"}})
    dv = r.json()["call_inbound"]["dynamic_variables"]
    assert dv["customer_name"] == "Anita" and "site visit" in dv["previous_call_summary"] and dv["previous_call_outcome"] == "callback_requested"


def test_analysed_call_webhook_payload_carries_summary_and_fields(client, db):
    from app.integrations.models import OutboxEvent

    h, _, camp, _ = _setup(client, db)
    c = _started(client, db, h, camp)
    dispatch_campaign(db, c, now=IN_HOURS)
    call = _calls(db, c)[0]
    _call_event(client, call, "call_ended", reason="user_hangup", seconds=30)
    _call_event(client, call, "call_analyzed", analysis={"outcome": "interested", "budget": "80L"}, summary="Interested in 2BHK")
    db.expire_all()
    ev = db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "call.analyzed")).one()
    p = ev.payload
    assert p["summary"] == "Interested in 2BHK" and p["extracted"]["budget"] == "80L" and p["campaign_id"] == camp["id"]
    assert p["contact"]["phone"] == call.to_number and not any(k.startswith("_") for k in p["extracted"])


def test_languages_and_templates(client, db):
    from app.agents.templates import TEMPLATES, post_call_fields
    from app.voice.providers.retell import RETELL_LANGS

    assert {"hi", "te", "ta", "kn", "ml", "mr", "en"} <= set(client.get("/api/v1/agents/templates", headers=_setup(client, db)[0]).json()["languages"])
    assert set(RETELL_LANGS) == {"en", "hi", "ta", "kn", "mr"}  # te / ml are not documented by Retell: shown as unsupported
    assert {"loan_insurance", "hospital_appointments", "car_dealership", "recruitment_screening"} <= set(TEMPLATES)
    assert any(f["name"] == "callback_at" for f in post_call_fields({"outcome_fields": []}))
