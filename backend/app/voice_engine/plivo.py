"""Plivo Voice API client, XML responses and V3 request-signature validation (no Plivo SDK needed)."""

import base64
import hashlib
import hmac
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse, urlunparse
from xml.sax.saxutils import escape, quoteattr

import httpx

from app.voice.base import ProviderError

APP_NAME = "kokila_voice"


# ---- Signature V3 ----------------------------------------------------------------------------------------------
# Ported from plivo-python (plivo/utils/signature_v3.py); tests check it against the official SDK.
def _sorted_query(params: dict[str, Any]) -> str:
    parts = []
    for key in sorted(params):
        value = params[key]
        if isinstance(value, list):
            value = value[0]  # Plivo signs only the first value of a repeated query key
        parts.append(f"{key}={value}")
    return "&".join(parts)


def _sorted_params(params: dict[str, Any]) -> str:
    out = []
    for key in sorted(params):
        value = params[key]
        if isinstance(value, list):
            out.append("".join(f"{key}{v}" for v in sorted(str(x) for x in value)))
        elif isinstance(value, dict):
            out.append(f"{key}{_sorted_params(value)}")
        else:
            out.append(f"{key}{value}")
    return "".join(out)


def _base_url(uri: str, post_params: dict[str, Any] | None) -> str:
    parsed = urlparse(uri)
    base = urlunparse((parsed.scheme, parsed.netloc, unquote(parsed.path), "", "", ""))
    query = {k: v for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
    q = _sorted_query(query)
    if post_params:
        base += f"?{q}." if q else "?"  # SDK: empty_post_params=False adds "?" and "." around the query
        return base + _sorted_params(post_params)
    return base + (f"?{q}" if q else "")


def signature_v3(auth_token: str, uri: str, nonce: str, post_params: dict[str, Any] | None = None) -> str:
    message = f"{_base_url(uri, post_params)}.{nonce}".encode()
    return base64.b64encode(hmac.new(auth_token.encode(), message, hashlib.sha256).digest()).decode()


def valid_signature_v3(auth_token: str, uri: str, nonce: str | None, header: str | None, post_params: dict[str, Any] | None = None) -> bool:
    if not (auth_token and nonce and header):
        return False
    expected = signature_v3(auth_token, uri, nonce, post_params)
    return any(hmac.compare_digest(expected, s.strip()) for s in header.split(","))


# ---- XML --------------------------------------------------------------------------------------------------------
def stream_xml(ws_url: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Response>'
        '<Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-mulaw;rate=8000" streamTimeout="3600">'
        f"{escape(ws_url)}</Stream></Response>"
    )


def dial_xml(number_e164: str, caller_id: str | None = None) -> str:
    attr = f" callerId={quoteattr(caller_id)}" if caller_id else ""
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Dial{attr}><Number>{escape(number_e164)}</Number></Dial></Response>'


def hangup_xml(reason: str = "rejected") -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Hangup reason={quoteattr(reason)}/></Response>'


def disconnection_reason(params: dict[str, str]) -> str:
    """Map a Plivo hangup callback to a Retell-style disconnection reason (drives call status and outcome)."""
    cause = (params.get("HangupCauseName") or params.get("HangupCause") or "").lower()
    if not params.get("AnswerTime"):
        if "busy" in cause:
            return "dial_busy"
        if "no answer" in cause or "timeout" in cause or "cancel" in cause or not cause:
            return "dial_no_answer"
        return "dial_failed"
    if "machine" in cause or "voicemail" in cause:
        return "voicemail_reached"
    return "user_hangup"


# ---- REST client ------------------------------------------------------------------------------------------------
def _digits(e164: str) -> str:
    return e164.lstrip("+")


class PlivoClient:
    def __init__(self, auth_id: str, auth_token: str, api_base: str = "https://api.plivo.com/v1", transport: httpx.BaseTransport | None = None):
        if not (auth_id and auth_token):
            raise ProviderError("PLIVO_AUTH_ID / PLIVO_AUTH_TOKEN not configured", retryable=False)
        self.auth_token = auth_token
        self._http = httpx.Client(base_url=f"{api_base.rstrip('/')}/Account/{auth_id}/", auth=(auth_id, auth_token), timeout=15.0, transport=transport)

    def _request(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict:
        try:
            r = self._http.request(method, path, json=json, params=params)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Plivo connection error: {exc.__class__.__name__}") from exc
        if r.status_code >= 400:
            try:
                detail = str(r.json().get("error") or "")[:200]
            except ValueError:
                detail = ""
            raise ProviderError(f"Plivo API error {r.status_code}" + (f": {detail}" if detail else ""), retryable=r.status_code >= 500)
        return r.json() if r.content else {}

    def make_call(self, *, from_e164: str, to_e164: str, answer_url: str, hangup_url: str, time_limit: int, ring_timeout: int = 45) -> str:
        data = self._request(
            "POST",
            "Call/",
            json={
                "from": _digits(from_e164),
                "to": _digits(to_e164),
                "answer_url": answer_url,
                "answer_method": "POST",
                "hangup_url": hangup_url,
                "hangup_method": "POST",
                "time_limit": time_limit,
                "ring_timeout": ring_timeout,
            },
        )
        request_uuid = data.get("request_uuid")
        if not request_uuid:
            raise ProviderError("Plivo did not accept the call")
        return str(request_uuid[0] if isinstance(request_uuid, list) else request_uuid)

    def hangup(self, call_uuid: str) -> None:
        if not call_uuid:  # an empty uuid would hang up every call on the account
            raise ProviderError("missing Plivo call uuid", retryable=False)
        self._request("DELETE", f"Call/{call_uuid}/")

    def transfer(self, call_uuid: str, aleg_url: str) -> None:
        if not call_uuid:
            raise ProviderError("missing Plivo call uuid", retryable=False)
        self._request("POST", f"Call/{call_uuid}/", json={"legs": "aleg", "aleg_url": aleg_url, "aleg_method": "POST"})

    def ensure_application(self, answer_url: str, hangup_url: str) -> str:
        """Return the id of Kokila's Plivo application, creating or updating it so its URLs are current."""
        offset = 0
        while offset < 500:
            page = self._request("GET", "Application/", params={"limit": 20, "offset": offset})
            for app in page.get("objects") or []:
                if app.get("app_name") == APP_NAME:
                    app_id = str(app["app_id"])
                    if app.get("answer_url") != answer_url or app.get("hangup_url") != hangup_url:
                        self._request(
                            "POST",
                            f"Application/{app_id}/",
                            json={"answer_url": answer_url, "answer_method": "POST", "hangup_url": hangup_url, "hangup_method": "POST"},
                        )
                    return app_id
            if not (page.get("meta") or {}).get("next"):
                break
            offset += 20
        created = self._request(
            "POST",
            "Application/",
            json={"app_name": APP_NAME, "answer_url": answer_url, "answer_method": "POST", "hangup_url": hangup_url, "hangup_method": "POST"},
        )
        return str(created["app_id"])

    def assign_number(self, e164: str, app_id: str) -> None:
        self._request("POST", f"Number/{_digits(e164)}/", json={"app_id": app_id})
