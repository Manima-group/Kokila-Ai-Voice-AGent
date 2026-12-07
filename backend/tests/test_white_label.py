"""Workspace users never see the voice vendor's name or raw API errors."""

import re

from app.voice.base import ProviderError, UnsupportedCapability, customer_error
from tests.conftest import make_published_agent, register

_VENDOR = re.compile(r"sarvam|retell|plivo|exotel|openai|anthropic|\{|402|insufficient", re.I)
_REF = re.compile(r"\(ref KK-[0-9A-F]{6}\)")


class _Leak:
    """Vendor/raw-error check that ignores the random support reference (it can contain digits like 402)."""

    def search(self, text: str):
        return _VENDOR.search(_REF.sub("", text))


VENDOR = _Leak()


def test_customer_error_hides_vendor_and_raw_body():
    raw = 'Sarvam API error 402: {"error": {"message": "(402) Insufficient Balance"}}'
    msg = customer_error(ProviderError(raw), "place this call")
    assert not VENDOR.search(msg) and msg.startswith("Kokila calling is temporarily unavailable") and "(ref KK-" in msg
    bad = customer_error(ProviderError('Sarvam API error 422: {"details": "webhook_config.url: Field required"}'), "place this call")
    assert not VENDOR.search(bad) and bad.startswith("Kokila could not place this call. Please check")
    assert not VENDOR.search(customer_error(ProviderError("Retell timeout"), "place this call"))
    assert not VENDOR.search(customer_error(UnsupportedCapability("sarvam", "terminate"), "end this call"))


def test_test_call_error_is_branded(client, monkeypatch):
    h, _, _ = register(client)
    agent = make_published_agent(client, h)

    class Failing:
        name = "sarvam"

        def initiate_outbound_call(self, req):
            raise ProviderError('Sarvam API error 402: {"error": {"message": "(402) Insufficient Balance"}}')

    monkeypatch.setattr("app.calls.router.get_provider", lambda *a, **k: Failing())
    r = client.post("/api/v1/calls/test", json={"agent_id": agent["id"], "to_number": "+919845011111", "from_number": "+918041230000"}, headers=h)
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert err["code"] == "provider_error" and not VENDOR.search(err["message"]), err
