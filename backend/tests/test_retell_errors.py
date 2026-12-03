"""Retell API errors must reach the agent page with Retell's own reason, never the API key."""

import httpx
import pytest
import retell

from app.voice.base import ProviderError
from app.voice.providers.retell import RetellProvider


def _status_error(code: int, body):
    req = httpx.Request("POST", "https://api.retellai.com/create-retell-llm")
    resp = httpx.Response(code, request=req, json=body if isinstance(body, dict) else None, text=None if isinstance(body, dict) else body)
    return retell.APIStatusError("error", response=resp, body=body)


def _raise(exc):
    def fn(*a, **kw):
        raise exc

    return fn


@pytest.mark.parametrize(
    ("code", "body", "expected"),
    [
        (403, {"error": "Forbidden - perhaps check your credentials?"}, "Forbidden - perhaps check your credentials?"),
        (401, {"message": "API key is missing or invalid."}, "API key is missing or invalid."),
        (403, "<html><body><h1>Access denied</h1></body></html>", "Access denied"),
    ],
)
def test_error_carries_retell_reason_and_hint(code, body, expected):
    p = RetellProvider("key_test")
    with pytest.raises(ProviderError) as ei:
        p._wrap(_raise(_status_error(code, body)))
    msg = str(ei.value)
    assert msg.startswith(f"Retell API error {code}: ")
    assert expected in msg
    assert "<" not in msg
    assert "RETELL_API_KEY" in msg or "Retell refused" in msg


def test_error_never_echoes_an_api_key():
    p = RetellProvider("key_test")
    with pytest.raises(ProviderError) as ei:
        p._wrap(_raise(_status_error(403, {"message": "key key_abc123DEF is disabled"})))
    assert "abc123" not in str(ei.value)
    assert "key_***" in str(ei.value)


def test_server_errors_stay_retryable():
    p = RetellProvider("key_test")
    with pytest.raises(ProviderError) as ei:
        p._wrap(_raise(_status_error(503, {})))
    assert ei.value.retryable
    assert str(ei.value) == "Retell API error 503"
