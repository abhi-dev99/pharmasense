"""
The three interchangeable providers + the factory. Flip ``WHATSAPP_PROVIDER`` (pharmasense | munim | mock | wassap);
no other code changes. ``wassap`` follows the router's switch (see ``switch.py``), so one flip moves everything.

  pharmasense  Pharmasense's OWN Meta Cloud API number/app. Inbound arrives at POST /api/v1/whatsapp/webhook.
  munim        Delegates to Munim's WhatsApp Lambda (the account's shared implementation). Outbound is a direct
               Lambda invoke; inbound replies are forwarded to POST /api/v1/whatsapp/relay. See docs/whatsapp.md
               for the exact contract (Munim's side is NOT modified by this repo).
  mock         Records messages in memory and logs them. Never touches the network. Default for dev/tests.

Safety rule shared by the real providers (same spirit as Munim's "only registered numbers" gate): messages go ONLY to
numbers on WHATSAPP_ALLOWED_NUMBERS. An empty list means nothing is sent - the system fails closed, not open.
"""
from __future__ import annotations

import json
import logging
import uuid

from backend.config import Settings, get_settings

from . import meta_cloud, switch
from .base import SendResult, WhatsAppProvider, digits

log = logging.getLogger("pharmasense.whatsapp")


def _gate(settings: Settings, to: str) -> SendResult | None:
    n = digits(to)
    if not n:
        return SendResult(False, reason="undeliverable")
    if n not in settings.allowed_numbers:
        log.warning("blocked WhatsApp send to a number that is not on the allow-list")
        return SendResult(False, reason="not_allowed")
    return None


class PharmasenseProvider:
    name = "pharmasense"

    def __init__(self, settings: Settings):
        self.s = settings

    def send_text(self, to: str, text: str, *, ref_type: str | None = None, ref_id: str | None = None) -> SendResult:
        blocked = _gate(self.s, to)
        if blocked:
            return blocked
        return meta_cloud.send_text(api_version=self.s.meta_api_version, phone_number_id=self.s.meta_phone_number_id,
                                    token=self.s.meta_whatsapp_token, to=to, text=text)


class MunimProvider:
    """Adapter for Munim's WhatsApp Lambda. Contract (documented in docs/whatsapp.md):

        invoke  {"munim_app_message": {"app": "pharmasense", "to": "<digits>", "text": "...", "ref": "<order id>"}}
        reply   {"ok": true|false, "reason": null|"outside_window"|..., "wamid": "wamid...."}

    Munim does not implement this event yet, so until it does the adapter reports ``munim_contract_not_implemented``
    instead of pretending to send. That is deliberate: no message is ever claimed as sent when it was not.
    """

    name = "munim"

    def __init__(self, settings: Settings, client=None):
        self.s = settings
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("lambda", region_name=self.s.munim_region)
        return self._client

    def send_text(self, to: str, text: str, *, ref_type: str | None = None, ref_id: str | None = None) -> SendResult:
        blocked = _gate(self.s, to)
        if blocked:
            return blocked
        payload = {"munim_app_message": {"app": "pharmasense", "to": digits(to), "text": text, "ref": ref_id}}
        try:
            resp = self.client.invoke(FunctionName=self.s.munim_function_name, Payload=json.dumps(payload).encode())
            body = json.loads(resp["Payload"].read() or b"null")
        except Exception as exc:  # AccessDenied, ResourceNotFound, throttling...
            log.error("munim invoke failed: %s", exc)
            return SendResult(False, reason="munim_unreachable")
        if isinstance(body, dict) and "ok" in body:
            return SendResult(bool(body["ok"]), wamid=body.get("wamid"), reason=body.get("reason"))
        # Munim's handler answers an unknown event with an HTTP-style {"statusCode": 405, ...}
        return SendResult(False, reason="munim_contract_not_implemented")


class MockProvider:
    name = "mock"

    def __init__(self) -> None:
        self.outbox: list[dict] = []

    def send_text(self, to: str, text: str, *, ref_type: str | None = None, ref_id: str | None = None) -> SendResult:
        wamid = f"mock.{uuid.uuid4().hex[:16]}"
        self.outbox.append({"to": digits(to), "text": text, "ref_type": ref_type, "ref_id": ref_id, "wamid": wamid})
        log.info("[mock whatsapp] -> %s: %s", digits(to), text.replace("\n", " | ")[:120])
        return SendResult(True, wamid=wamid)


_mock = MockProvider()


CHOICES = ("pharmasense", "munim", "mock", "wassap")


def effective_provider_name(settings: Settings | None = None) -> str:
    """The provider actually in force right now: the configured one, or - for ``wassap`` - the router's current mode
    (``mock`` when that cannot be determined, so a broken switch never sends anything)."""
    s = settings or get_settings()
    choice = (s.whatsapp_provider or "mock").lower()
    if choice == "wassap":
        return switch.read_mode(s.wassap_mode_param) or "mock"
    return choice


def get_provider(settings: Settings | None = None) -> WhatsAppProvider:
    s = settings or get_settings()
    choice = effective_provider_name(s)
    if choice == "pharmasense":
        return PharmasenseProvider(s)
    if choice == "munim":
        return MunimProvider(s)
    if choice == "mock":
        return _mock
    raise ValueError(f"unknown WHATSAPP_PROVIDER {choice!r} (expected {' | '.join(CHOICES)})")


def mock_provider() -> MockProvider:
    return _mock
