"""Transactional email. SMTP when configured; in development without SMTP the message is logged instead.

Production refuses to start without SMTP_HOST and a real SMTP_FROM (see Settings._validate_production), so a reset
link is never silently dropped there.
"""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.core.config import get_settings

log = logging.getLogger("kokila.email")


def email_configured() -> bool:
    return bool(get_settings().smtp_host)


def send_email(to: str, subject: str, text: str) -> None:
    s = get_settings()
    if not s.smtp_host:
        # Development / testing only: no SMTP keys yet, so show the message in the API log.
        log.warning("SMTP not configured; email not sent. To: %s | Subject: %s\n%s", to, subject, text)
        return
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from, to, subject
    msg.set_content(text)
    context = ssl.create_default_context()
    try:
        if s.smtp_port == 465:
            with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=context, timeout=15) as smtp:
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
                smtp.starttls(context=context)
                if s.smtp_user:
                    smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
    except (OSError, smtplib.SMTPException):
        log.exception("email delivery failed (subject=%s)", subject)
