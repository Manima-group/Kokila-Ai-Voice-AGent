"""Demo deployments: payment, provider and server errors become a 'this is a demo, contact us' message."""

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.core.errors import AppError, PaymentRequired, ServiceUnavailable
from app.main import app
from app.voice.base import ProviderError, customer_error

_probe = APIRouter(prefix="/api/v1")


@_probe.get("/billing/_demo_probe")
def _billing_probe():
    raise ServiceUnavailable("Payments are not configured (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET)")


@_probe.get("/billing/_demo_bad_input")
def _billing_bad_input():
    raise AppError("Amount must be at least Rs 1", code="validation_error", status_code=422)


@_probe.get("/_demo_minutes")
def _minutes_probe():
    raise PaymentRequired("Included minutes exhausted", code="minutes_exhausted")


@_probe.get("/_demo_crash")
def _crash_probe():
    raise RuntimeError("database exploded with secret detail")


@_probe.get("/_demo_user_error")
def _user_error_probe():
    raise AppError("Phone number is invalid", code="invalid_phone", status_code=422)


@_probe.get("/public/_demo_tool")
def _public_probe():
    raise PaymentRequired("Included minutes exhausted", code="minutes_exhausted")


app.include_router(_probe)


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    yield get_settings()


def _client():
    return TestClient(app, raise_server_exceptions=False)


def test_payment_error_shows_demo_contact(demo):
    r = _client().get("/api/v1/billing/_demo_probe")
    assert r.status_code == 503
    err = r.json()["error"]
    assert "demo" in err["message"] and "business@manima.co.in" in err["message"] and "93912 67369" in err["message"]
    assert "RAZORPAY" not in err["message"]
    assert err["demo"] == {"email": "business@manima.co.in", "phone": "+91 93912 67369"}


def test_minutes_and_crash_show_demo_contact_without_internals(demo):
    c = _client()
    assert "demo" in c.get("/api/v1/_demo_minutes").json()["error"]["message"]
    r = c.get("/api/v1/_demo_crash")
    assert r.status_code == 500 and "demo" in r.json()["error"]["message"]
    assert "exploded" not in r.text


def test_input_errors_and_machine_routes_keep_their_message(demo):
    c = _client()
    assert c.get("/api/v1/_demo_user_error").json()["error"]["message"] == "Phone number is invalid"
    assert c.get("/api/v1/billing/_demo_bad_input").json()["error"]["message"] == "Amount must be at least Rs 1"
    tool = c.get("/api/v1/public/_demo_tool").json()["error"]
    assert tool["message"] == "Included minutes exhausted" and "demo" not in tool


def test_without_demo_mode_errors_are_unchanged():
    assert get_settings().demo_mode is False
    c = _client()
    assert c.get("/api/v1/billing/_demo_probe").json()["error"]["message"].startswith("Payments are not configured")
    r = c.get("/api/v1/_demo_crash")
    assert r.status_code == 500 and "exploded" not in r.text and "demo" not in r.json()["error"]


def test_provider_error_text_is_the_demo_message(demo):
    msg = customer_error(ProviderError("Sarvam API error 402 insufficient balance"), "place this call")
    assert "demo" in msg and "Sarvam" not in msg and "(ref KK-" in msg


def test_demo_info_endpoint(demo):
    body = _client().get("/api/v1/demo").json()
    assert body["demo_mode"] is True and body["demo_public"] is False
    assert body["contact"] == {"email": "business@manima.co.in", "phone": "+91 93912 67369"}


def test_forgot_password_without_email_on_demo(demo, monkeypatch):
    monkeypatch.setattr(demo, "smtp_host", "")
    r = _client().post("/api/v1/auth/password/forgot", json={"email": "someone@example.com"})
    assert r.status_code == 503 and "demo" in r.json()["error"]["message"]


def test_production_demo_starts_without_live_payment_or_smtp():
    from cryptography.fernet import Fernet

    base = dict(
        environment="production",
        jwt_secret="x" * 40,
        encryption_key=Fernet.generate_key().decode(),  # throwaway key for this test only
        voice_provider="retell",
        retell_api_key="key",
        cookie_secure=True,
    )
    s = Settings(**base, demo_mode=True, razorpay_key_id="rzp_test_x", razorpay_key_secret="s", razorpay_webhook_secret="w")
    assert s.demo_mode
    with pytest.raises(ValueError, match="RAZORPAY|SMTP"):
        Settings(**base)
