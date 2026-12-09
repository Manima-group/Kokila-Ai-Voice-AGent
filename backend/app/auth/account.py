"""Account security: password reset by email and two-factor login (authenticator app + recovery codes)."""

import re
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.audit.service import audit
from app.auth.deps import Principal, current_principal
from app.auth.router import MAX_FAILED, TokenOut, _issue
from app.core import totp
from app.core.config import get_settings
from app.core.email import send_email
from app.core.errors import AppError, ServiceUnavailable, Unauthorized
from app.core.ratelimit import auth_rate_limit, check_rate_limit, client_ip
from app.core.security import decode_mfa_token, decrypt_secret, encrypt_secret, hash_password, sha256_hex, verify_password
from app.db.session import get_db
from app.tenants.models import PasswordResetToken, RefreshToken, User

router = APIRouter(prefix="/auth", tags=["auth"])
RESET_TTL = timedelta(minutes=30)


# ---- Password reset -----------------------------------------------------------------------------------------
class ForgotIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class ResetIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=10, max_length=128)

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if not (re.search(r"[A-Za-z]", v) and re.search(r"\d", v)):
            raise ValueError("Password must contain letters and digits")
        return v


@router.post("/password/forgot", status_code=202, dependencies=[Depends(auth_rate_limit)])
def forgot_password(body: ForgotIn, request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db)) -> dict:
    """Always the same answer, so the form cannot be used to find out which emails have accounts."""
    settings = get_settings()
    if settings.demo_mode and not settings.smtp_host:
        # A demo deployment without email must not mint reset links that would only land in the server log.
        raise ServiceUnavailable("Password reset email is not configured")
    email = body.email.strip().lower()
    check_rate_limit(f"pwreset:{sha256_hex(email)}", 3, window_seconds=900)
    user = db.scalar(select(User).where(User.email == email))
    if user and user.is_active:
        now = datetime.now(UTC)
        db.execute(update(PasswordResetToken).where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None)).values(used_at=now))
        raw = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(user_id=user.id, token_hash=sha256_hex(raw), expires_at=now + RESET_TTL))
        audit(db, "auth.password_reset_requested", actor_user_id=user.id, ip=client_ip(request))
        db.commit()
        link = f"{get_settings().frontend_url.rstrip('/')}/reset-password?token={raw}"
        text = (
            f"Hi {user.full_name},\n\nSomeone asked to reset the password for your Kokila account. "
            f"Open this link within 30 minutes to choose a new password:\n\n{link}\n\n"
            "If this wasn't you, ignore this email; your password stays the same.\n\nKokila"
        )
        tasks.add_task(send_email, user.email, "Reset your Kokila password", text)
    return {"status": "sent_if_account_exists"}


@router.post("/password/reset", status_code=204, dependencies=[Depends(auth_rate_limit)])
def reset_password(body: ResetIn, request: Request, db: Session = Depends(get_db)) -> Response:
    now = datetime.now(UTC)
    row = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == sha256_hex(body.token)).with_for_update())
    if row is None or row.used_at is not None or row.expires_at < now:
        raise AppError("This reset link is invalid or has expired. Ask for a new one.", code="reset_link_invalid", status_code=400)
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise AppError("This reset link is invalid or has expired. Ask for a new one.", code="reset_link_invalid", status_code=400)
    row.used_at = now
    user.password_hash, user.password_changed_at = hash_password(body.password), now
    user.failed_logins, user.locked_until = 0, None
    # Sign out every device: a reset usually means the old password can't be trusted.
    db.execute(update(RefreshToken).where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
    audit(db, "auth.password_reset", actor_user_id=user.id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


# ---- Two-factor login -----------------------------------------------------------------------------------------
class VerifyIn(BaseModel):
    mfa_token: str = Field(max_length=2000)
    code: str = Field(min_length=6, max_length=20, description="6-digit authenticator code, or a recovery code like ab12-cd34")


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class DisableIn(BaseModel):
    password: str = Field(max_length=256)
    code: str = Field(min_length=6, max_length=20)


def _check_second_factor(user: User, code: str) -> str | None:
    """'totp' or 'recovery' when the code is valid (consuming it), else None."""
    if not user.mfa_secret_encrypted:
        return None
    step = totp.matching_step(decrypt_secret(user.mfa_secret_encrypted), code)
    if step is not None and (user.mfa_last_step is None or step > user.mfa_last_step):
        user.mfa_last_step = step  # each code works once
        return "totp"
    digest = sha256_hex(code.strip().lower())
    hashes = list(user.mfa_recovery_hashes or [])
    if digest in hashes:
        hashes.remove(digest)
        user.mfa_recovery_hashes = hashes
        return "recovery"
    return None


def _locked_user(db: Session, user_id) -> User | None:
    """The user row, locked until commit, so two requests can't both spend the same code."""
    return db.scalar(select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True))


def _new_recovery(user: User) -> list[str]:
    codes = totp.new_recovery_codes()
    user.mfa_recovery_hashes = [sha256_hex(c) for c in codes]
    return codes


@router.post("/mfa/verify", response_model=TokenOut, dependencies=[Depends(auth_rate_limit)])
def mfa_verify(body: VerifyIn, request: Request, response: Response, db: Session = Depends(get_db)) -> TokenOut:
    """Second step of login: exchange the challenge token plus a code for a session."""
    try:
        user_id = decode_mfa_token(body.mfa_token)
    except jwt.InvalidTokenError:
        raise Unauthorized("Sign-in step expired. Enter your password again.", code="mfa_token_invalid")
    user = _locked_user(db, user_id)
    now = datetime.now(UTC)
    if user is None or not user.is_active or not user.mfa_enabled_at:
        raise Unauthorized("Sign-in step expired. Enter your password again.", code="mfa_token_invalid")
    if user.locked_until and user.locked_until > now:
        raise Unauthorized("Account temporarily locked. Try again later.", code="account_locked")
    used = _check_second_factor(user, body.code)
    if used is None:
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED:
            user.locked_until, user.failed_logins = now + timedelta(minutes=15), 0
        audit(db, "auth.mfa_failed", actor_user_id=user.id, ip=client_ip(request))
        db.commit()
        raise Unauthorized("That code didn't work. Check your authenticator app.", code="mfa_invalid_code")
    user.failed_logins, user.last_login_at = 0, now
    audit(db, "auth.login", actor_user_id=user.id, ip=client_ip(request), details={"second_factor": used})
    out = _issue(db, response, user)
    db.commit()
    return out


@router.get("/mfa")
def mfa_status(principal: Principal = Depends(current_principal)) -> dict:
    u = principal.user
    return {
        "enabled": u.mfa_enabled_at is not None,
        "enabled_at": u.mfa_enabled_at.isoformat() if u.mfa_enabled_at else None,
        "recovery_codes_left": len(u.mfa_recovery_hashes or []),
        "required": u.is_superadmin and get_settings().environment == "production",
    }


@router.post("/mfa/setup")
def mfa_setup(principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    """Start (or restart) setup. The secret is shown once; MFA turns on only after a correct code."""
    u = _locked_user(db, principal.user.id)
    assert u is not None
    if u.mfa_enabled_at:
        raise AppError("Two-factor login is already on. Turn it off first to set up a new device.", code="mfa_already_enabled", status_code=409)
    secret = totp.new_secret()
    u.mfa_secret_encrypted, u.mfa_last_step = encrypt_secret(secret), None
    db.commit()
    return {"secret": secret, "otpauth_uri": totp.otpauth_uri(secret, u.email)}


@router.post("/mfa/enable")
def mfa_enable(body: CodeIn, request: Request, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    check_rate_limit(f"mfa-enable:{principal.user.id}", 10)
    u = _locked_user(db, principal.user.id)
    assert u is not None
    if u.mfa_enabled_at:
        raise AppError("Two-factor login is already on.", code="mfa_already_enabled", status_code=409)
    if not u.mfa_secret_encrypted:
        raise AppError("Start setup first.", code="mfa_setup_required", status_code=409)
    step = totp.matching_step(decrypt_secret(u.mfa_secret_encrypted), body.code)
    if step is None:
        raise AppError("That code didn't work. Check the time on your phone and try again.", code="mfa_invalid_code", status_code=400)
    u.mfa_last_step, u.mfa_enabled_at = step, datetime.now(UTC)
    codes = _new_recovery(u)
    audit(db, "auth.mfa_enabled", actor_user_id=u.id, ip=client_ip(request))
    db.commit()
    return {"enabled": True, "recovery_codes": codes}


@router.post("/mfa/recovery-codes")
def mfa_new_recovery_codes(body: CodeIn, request: Request, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    check_rate_limit(f"mfa-codes:{principal.user.id}", 10)
    u = _locked_user(db, principal.user.id)
    assert u is not None
    if not u.mfa_enabled_at or _check_second_factor(u, body.code) != "totp":
        raise AppError("Enter a current code from your authenticator app.", code="mfa_invalid_code", status_code=400)
    codes = _new_recovery(u)
    audit(db, "auth.mfa_recovery_codes_regenerated", actor_user_id=u.id, ip=client_ip(request))
    db.commit()
    return {"recovery_codes": codes}


@router.post("/mfa/disable")
def mfa_disable(body: DisableIn, request: Request, principal: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> dict:
    check_rate_limit(f"mfa-disable:{principal.user.id}", 10)
    u = _locked_user(db, principal.user.id)
    assert u is not None
    if not u.mfa_enabled_at:
        return {"enabled": False}
    if not verify_password(body.password, u.password_hash) or _check_second_factor(u, body.code) is None:
        db.commit()  # a used recovery code stays used
        raise AppError("Password or code is wrong.", code="mfa_invalid_code", status_code=400)
    u.mfa_secret_encrypted, u.mfa_enabled_at, u.mfa_recovery_hashes, u.mfa_last_step = None, None, [], None
    audit(db, "auth.mfa_disabled", actor_user_id=u.id, ip=client_ip(request))
    db.commit()
    return {"enabled": False}
