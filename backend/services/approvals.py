"""
Inbound WhatsApp -> order decisions. Provider-agnostic: both the Meta webhook and the Munim relay feed ``process_inbound``.

Authorisation rule: a message can only act on an order whose alert WAS SENT TO THAT SAME NUMBER. Knowing an order id,
or a wamid, is never enough.
"""
from __future__ import annotations

import logging
import re

from backend import repo
from backend.whatsapp import InboundMessage, get_provider

log = logging.getLogger("pharmasense.approvals")

APPROVE_EMOJI = {"👍", "👍🏻", "👍🏽", "👍🏾", "👍🏿", "✅", "👏", "🤙"}
REJECT_EMOJI = {"👎", "❌"}
_CMD = re.compile(r"^\s*(approve|approved|yes|y|ok|reject|rejected|no|n|decline)\b\s*(all|#?[A-Za-z0-9]{8})?\s*[.!]*\s*$", re.I)
_APPROVE_WORDS = {"approve", "approved", "yes", "y", "ok"}


def _decision(word: str) -> bool:
    return word.lower() in _APPROVE_WORDS


def _apply(order: dict, approve: bool, via: str) -> bool:
    status = "APPROVED" if approve else "REJECTED"
    return repo.set_order_status(order["id"], status, f"{'Approved' if approve else 'Rejected'} via WhatsApp {via}.", only_from=("PENDING_APPROVAL",))


def _order_for_reply(sender: str, wamid: str | None) -> dict | None:
    """The order behind one of OUR alert messages - only if that alert went to ``sender``."""
    if not wamid:
        return None
    m = repo.find_wa_message(wamid)
    if not m or m["direction"] != "out" or m["peer"] != sender or m["ref_type"] != "order":
        return None
    return repo.get_order(m["ref_id"])


def process_inbound(msg: InboundMessage) -> dict:
    """Returns a small result dict (also useful in tests)."""
    if not msg.wamid or not msg.sender:
        return {"handled": False, "reason": "malformed"}
    # Meta re-delivers webhooks it did not get a quick 200 for: act exactly once.
    if not repo.record_wa_message(wamid=msg.wamid, direction="in", provider=msg.provider, peer=msg.sender, kind=msg.kind):
        return {"handled": False, "reason": "duplicate"}

    provider = get_provider()
    approve: bool | None = None
    order: dict | None = None
    via = "reply"
    apply_to_all = False

    if msg.kind == "reaction":
        via = "reaction"
        approve = True if msg.reaction_emoji in APPROVE_EMOJI else False if msg.reaction_emoji in REJECT_EMOJI else None
        order = _order_for_reply(msg.sender, msg.reaction_to) if approve is not None else None
    elif msg.kind == "text" and msg.text:
        m = _CMD.match(msg.text)
        if m:
            approve = _decision(m.group(1))
            arg = (m.group(2) or "").lstrip("#")
            if arg.lower() == "all":
                apply_to_all = True
            elif arg:
                cand = repo.get_order(arg.upper())
                m_out = repo.find_wa_message(cand["wa_message_id"]) if cand and cand.get("wa_message_id") else None
                order = cand if cand and m_out and m_out["peer"] == msg.sender else None
            else:
                order = _order_for_reply(msg.sender, msg.reply_to) or repo.latest_open_order_for_peer(msg.sender)

    if approve is None:
        return {"handled": False, "reason": "not_a_decision"}

    if apply_to_all:
        done = 0
        while True:
            o = repo.latest_open_order_for_peer(msg.sender)
            if not o or not _apply(o, approve, via):
                break
            done += 1
        provider.send_text(msg.sender, f"{'✅ Approved' if approve else '❌ Rejected'} {done} pending order(s).")
        return {"handled": True, "count": done, "approved": approve}

    if order is None:
        provider.send_text(msg.sender, "I couldn't match that to a pending Pharmasense order. Reply directly to an alert message, or include the order id (e.g. APPROVE 1A2B3C4D).")
        return {"handled": False, "reason": "no_matching_order"}

    ok = _apply(order, approve, via)
    if ok:
        provider.send_text(msg.sender, f"{'✅ Approved' if approve else '❌ Rejected'} order #{order['id']} ({order['drug_name']}, {order['quantity']:,} units).")
    else:
        provider.send_text(msg.sender, f"Order #{order['id']} was already {order['status'].replace('_', ' ').lower()}; nothing changed.")
    return {"handled": ok, "order_id": order["id"], "approved": approve}
