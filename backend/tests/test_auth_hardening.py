"""Auth hardening: rate limiter behaviour without Redis, password reset, two-factor login."""

import redis

from app.core import ratelimit
from app.core.config import get_settings


class _DownRedis:
    def incr(self, *_a, **_k):
        raise redis.ConnectionError("down")


def test_rate_limiter_fails_open_in_development_and_closed_in_production(client, monkeypatch):
    monkeypatch.setattr(ratelimit, "get_redis", lambda: _DownRedis())
    body = {"email": "nobody@example.com", "password": "wrong-password-1"}
    assert client.post("/api/v1/auth/login", json=body).status_code == 401  # dev: request goes through
    monkeypatch.setattr(get_settings(), "environment", "production")
    r = client.post("/api/v1/auth/login", json=body)
    assert r.status_code == 503 and r.json()["error"]["code"] == "service_unavailable"


# ---- Password reset -------------------------------------------------------------------------------------------
import re  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from app.core import totp  # noqa: E402
from tests.conftest import register  # noqa: E402

PW = "Sup3rSecret99"


@pytest.fixture
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr("app.auth.account.send_email", lambda to, subject, text: sent.append({"to": to, "subject": subject, "text": text}))
    return sent


def _token(mail: dict) -> str:
    return re.search(r"reset-password\?token=([\w-]+)", mail["text"]).group(1)


def test_password_reset_flow(client, outbox):
    _, _, email = register(client)
    same = {"status": "sent_if_account_exists"}
    assert client.post("/api/v1/auth/password/forgot", json={"email": "nobody@example.com"}).json() == same
    assert outbox == []  # unknown email: same answer, nothing sent
    r = client.post("/api/v1/auth/password/forgot", json={"email": email.upper()})
    assert r.status_code == 202 and r.json() == same and outbox[0]["to"] == email
    old_token = _token(outbox[0])
    client.post("/api/v1/auth/password/forgot", json={"email": email})
    token = _token(outbox[1])
    assert client.post("/api/v1/auth/password/reset", json={"token": old_token, "password": "NewPassw0rd1"}).json()["error"]["code"] == "reset_link_invalid"
    weak = client.post("/api/v1/auth/password/reset", json={"token": token, "password": "allletters"})
    assert weak.status_code == 422
    assert client.post("/api/v1/auth/password/reset", json={"token": token, "password": "NewPassw0rd1"}).status_code == 204
    assert client.post("/api/v1/auth/password/reset", json={"token": token, "password": "Another1pass"}).status_code == 400  # single use
    assert client.post("/api/v1/auth/login", json={"email": email, "password": PW}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": email, "password": "NewPassw0rd1"}).status_code == 200


def test_reset_revokes_existing_sessions(client, outbox):
    h, _, email = register(client)  # the client holds this user's refresh cookie and access token
    assert client.get("/api/v1/auth/me", headers=h).status_code == 200
    time.sleep(1.1)  # access tokens carry whole-second issue times
    client.post("/api/v1/auth/password/forgot", json={"email": email})
    client.post("/api/v1/auth/password/reset", json={"token": _token(outbox[0]), "password": "NewPassw0rd1"})
    assert client.post("/api/v1/auth/refresh").status_code == 401
    r = client.get("/api/v1/auth/me", headers=h)
    assert r.status_code == 401 and r.json()["error"]["code"] == "token_revoked"
    fresh = client.post("/api/v1/auth/login", json={"email": email, "password": "NewPassw0rd1"}).json()["access_token"]
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200


def test_production_requires_smtp():
    from cryptography.fernet import Fernet

    from app.core.config import Settings

    base = dict(
        environment="production",
        jwt_secret="x" * 40,
        encryption_key=Fernet.generate_key().decode(),  # throwaway key for this test only
        voice_provider="retell",
        retell_api_key="key_x",
        cookie_secure=True,
        razorpay_key_id="rzp_live_placeholder",
        razorpay_key_secret="placeholder",
        razorpay_webhook_secret="placeholder",
    )
    with pytest.raises(ValueError, match="SMTP_HOST"):
        Settings(**base, smtp_host="")
    with pytest.raises(ValueError, match="SMTP_FROM"):
        Settings(**base, smtp_host="smtp.example.com", smtp_from="no-reply@kokila.local")
    assert Settings(**base, smtp_host="smtp.example.com", smtp_from="no-reply@manima.co.in").smtp_host


# ---- Two-factor login -----------------------------------------------------------------------------------------
def _enable_mfa(client, h):
    setup = client.post("/api/v1/auth/mfa/setup", headers=h).json()
    assert setup["otpauth_uri"].startswith("otpauth://totp/Kokila:")
    assert client.post("/api/v1/auth/mfa/enable", json={"code": "000000"}, headers=h).json()["error"]["code"] == "mfa_invalid_code"
    now = time.time()
    r = client.post("/api/v1/auth/mfa/enable", json={"code": totp.code_at(setup["secret"], now)}, headers=h).json()
    assert r["enabled"] and len(r["recovery_codes"]) == 10
    return setup["secret"], r["recovery_codes"], now


def test_mfa_login_needs_code_and_codes_are_single_use(client):
    h, _, email = register(client)
    secret, recovery, enabled_at = _enable_mfa(client, h)
    assert client.get("/api/v1/auth/me", headers=h).json()["mfa_enabled"] is True
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()
    assert r["mfa_required"] and "access_token" not in r
    mfa = r["mfa_token"]
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": "123456"}).json()["error"]["code"] == "mfa_invalid_code"
    # the code used to switch MFA on can't be replayed
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": totp.code_at(secret, enabled_at)}).status_code == 401
    ok = client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": totp.code_at(secret, enabled_at + 30)})
    assert ok.status_code == 200 and ok.json()["access_token"]
    # recovery code works once
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": recovery[0]}).status_code == 200
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": recovery[0]}).status_code == 401
    assert client.get("/api/v1/auth/mfa", headers=h).json()["recovery_codes_left"] == 9
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": "garbage", "code": "123456"}).json()["error"]["code"] == "mfa_token_invalid"


def test_mfa_failures_lock_the_account(client):
    h, _, email = register(client)
    _enable_mfa(client, h)
    mfa = client.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()["mfa_token"]
    for _ in range(5):
        client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": "111111"})
    assert client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": "111111"}).json()["error"]["code"] == "account_locked"


def test_mfa_disable_needs_password_and_code(client):
    h, _, email = register(client)
    secret, recovery, _ = _enable_mfa(client, h)
    assert client.post("/api/v1/auth/mfa/disable", json={"password": "wrong-pass-1", "code": recovery[1]}, headers=h).status_code == 400
    assert client.post("/api/v1/auth/mfa/disable", json={"password": PW, "code": recovery[2]}, headers=h).json() == {"enabled": False}
    assert "access_token" in client.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()


def test_superadmin_needs_mfa_in_production(client, db, monkeypatch):
    from sqlalchemy import select

    from app.tenants.models import User

    h, _, email = register(client)
    user = db.scalar(select(User).where(User.email == email))
    user.is_superadmin = True
    db.commit()
    assert client.get("/api/v1/admin/plans", headers=h).status_code == 200
    monkeypatch.setattr(get_settings(), "environment", "production")
    r = client.get("/api/v1/admin/plans", headers=h)
    assert r.status_code == 403 and r.json()["error"]["code"] == "mfa_required"
    assert client.get("/api/v1/auth/mfa", headers=h).json()["required"] is True


def test_a_recovery_code_is_spent_once_with_parallel_requests(client):
    import threading

    h, _, email = register(client)
    _, recovery, _ = _enable_mfa(client, h)
    mfa = client.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()["mfa_token"]
    codes: list[int] = []

    def go():
        codes.append(client.post("/api/v1/auth/mfa/verify", json={"mfa_token": mfa, "code": recovery[0]}).status_code)

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes.count(200) == 1 and codes.count(401) == 5


def test_second_factor_checks_lock_the_user_row(client, db):
    """While one request is checking a code, another can't read the same user for update (so can't spend it too)."""
    import pytest as _pytest
    from sqlalchemy import select, text
    from sqlalchemy.exc import OperationalError

    from app.auth.account import _locked_user
    from app.db.session import SessionLocal
    from app.tenants.models import User

    _, _, email = register(client)
    uid = db.scalar(select(User.id).where(User.email == email))
    first, second = SessionLocal(), SessionLocal()
    try:
        assert _locked_user(first, uid) is not None  # holds the row lock until commit
        second.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with _pytest.raises(OperationalError):
            _locked_user(second, uid)
    finally:
        second.rollback()
        first.rollback()
        first.close()
        second.close()
