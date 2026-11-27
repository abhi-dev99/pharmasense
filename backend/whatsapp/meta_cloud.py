"""
Minimal Meta WhatsApp Cloud API client (standard library only).

Mirrors the proven behaviour of Munim's webhook Lambda on purpose, so both products read the same:
  * HMAC-SHA256 check on X-Hub-Signature-256 that FAILS CLOSED when the app secret is unset
  * failure codes -> small stable vocabulary (outside_window / undeliverable / rate_limited / error)
  * short retry for Meta's pair rate limit instead of dropping the message
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request

from .base import InboundMessage, SendResult, digits

log = logging.getLogger("pharmasense.whatsapp.meta")

_OUTSIDE_WINDOW = {131047}
_UNDELIVERABLE = {131026, 131030, 131021, 131049}
_RATE_LIMITED = {131056, 130429, 80007}
RETRY_PAUSES = (2, 4)


def failure_reason(error_body: str) -> str:
    try:
        code = int((json.loads(error_body).get("error") or {}).get("code"))
    except (ValueError, TypeError, AttributeError):
        return "error"
    if code in _OUTSIDE_WINDOW:
        return "outside_window"
    if code in _UNDELIVERABLE:
        return "undeliverable"
    if code in _RATE_LIMITED:
        return "rate_limited"
    return "error"


def verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool:
    """Fail CLOSED: an empty secret makes every signature forgeable, so refuse instead of accepting."""
    if not app_secret or not header:
        return False
    expected = "sha256=" + hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def send_text(*, api_version: str, phone_number_id: str, token: str, to: str, text: str) -> SendResult:
    if not (phone_number_id and token):
        return SendResult(False, reason="not_configured")
    body = json.dumps({"messaging_product": "whatsapp", "to": digits(to), "type": "text", "text": {"body": text[:4000]}}).encode()
    url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
    for attempt in range(len(RETRY_PAUSES) + 1):
        if attempt:
            time.sleep(RETRY_PAUSES[attempt - 1])
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read() or b"{}")
            return SendResult(True, wamid=(data.get("messages") or [{}])[0].get("id"))
        except urllib.error.HTTPError as e:
            try:
                err = e.read().decode("utf-8", "replace")
            except Exception:
                err = ""
            reason = failure_reason(err)
            if e.code in (500, 502, 503, 504) and reason == "error":
                reason = "rate_limited"
            log.error("whatsapp send failed: HTTP %s %s", e.code, err[:300])
            if reason != "rate_limited" or attempt == len(RETRY_PAUSES):
                return SendResult(False, reason=reason)
        except Exception:
            log.exception("whatsapp send error")
            return SendResult(False, reason="error")
    return SendResult(False, reason="rate_limited")


def parse_inbound(payload: dict, provider: str) -> list[InboundMessage]:
    """Meta webhook payload -> normalised messages (text, reactions, interactive button replies)."""
    out: list[InboundMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for m in (change.get("value") or {}).get("messages", []) or []:
                base = dict(wamid=m.get("id", ""), sender=digits(m.get("from")), provider=provider,
                            reply_to=(m.get("context") or {}).get("id"))
                kind = m.get("type")
                if kind == "text":
                    out.append(InboundMessage(kind="text", text=(m.get("text") or {}).get("body", ""), **base))
                elif kind == "reaction":
                    r = m.get("reaction") or {}
                    out.append(InboundMessage(kind="reaction", reaction_emoji=r.get("emoji"), reaction_to=r.get("message_id"), **base))
                elif kind == "interactive":
                    btn = (m.get("interactive") or {}).get("button_reply") or {}
                    out.append(InboundMessage(kind="text", text=btn.get("title") or btn.get("id") or "", **base))
                else:
                    out.append(InboundMessage(kind="other", **base))
    return out
