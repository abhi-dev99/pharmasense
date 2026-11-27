"""Provider-agnostic WhatsApp types. Everything above this layer (orders, approvals, API) only sees these."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


@dataclass
class SendResult:
    ok: bool
    wamid: str | None = None
    # not_configured | not_allowed | outside_window | undeliverable | rate_limited | error
    # | munim_contract_not_implemented | munim_unreachable
    reason: str | None = None


@dataclass
class InboundMessage:
    wamid: str
    sender: str                     # digits only (E.164 without '+')
    kind: str                       # text | reaction | other
    text: str | None = None
    reply_to: str | None = None     # wamid of the message this one replies to (WhatsApp "reply" context)
    reaction_emoji: str | None = None
    reaction_to: str | None = None  # wamid the reaction was placed on
    provider: str = ""


class WhatsAppProvider(Protocol):
    name: str

    def send_text(self, to: str, text: str, *, ref_type: str | None = None, ref_id: str | None = None) -> SendResult: ...


def digits(number: str | None) -> str:
    return re.sub(r"\D", "", number or "")
