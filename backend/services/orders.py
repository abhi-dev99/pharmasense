"""Purchase-order lifecycle + WhatsApp notification (provider-agnostic)."""
from __future__ import annotations

import datetime as dt

from backend import repo
from backend.config import get_settings
from backend.whatsapp import get_provider
from backend.whatsapp.base import digits

STATUS_BY_MODE = {"autonomous": "AUTO_APPROVED", "oversight": "PENDING_APPROVAL", "manual": "DRAFT"}
NOTE_BY_MODE = {
    "autonomous": "Order auto-approved and dispatched to vendor.",
    "oversight": "WhatsApp alert sent. Reply APPROVE or REJECT (or react 👍), or decide here on the dashboard.",
    "manual": "Draft order created. Review and approve manually.",
}
_FAIL_NOTE = {
    "outside_window": "WhatsApp could not deliver: the pharmacist must message the number first (24-hour window). Decide here on the dashboard.",
    "not_allowed": "WhatsApp not sent: this number is not on the allow-list. Decide here on the dashboard.",
    "not_configured": "WhatsApp is not configured for this deployment. Decide here on the dashboard.",
    "undeliverable": "WhatsApp could not reach this number. Decide here on the dashboard.",
}


def alert_text(order: dict, hospital_name: str) -> str:
    return (
        f"🏥 *Pharmasense PO alert — {hospital_name}*\n\n"
        f"📦 {order['drug_name']}\n🔢 Qty: {order['quantity']:,} units\n💰 ₹{order['total_cost_inr']:,.0f}\n"
        f"📋 {order.get('reason') or '-'}\n\nOrder *#{order['id']}*\n\n"
        "Reply to this message:\n✅ *approve*  or  ❌ *reject*\n(or react 👍 to approve)"
    )


def create_order(*, hospital_id: str, drug_id: str, drug_name: str, quantity: int, unit_cost_inr: float, reason: str,
                 mode: str, phone_number: str | None, created_by: str | None, trigger_source: str = "manual") -> dict:
    status = STATUS_BY_MODE[mode]
    order = {
        "id": repo.new_order_id(), "hospital_id": hospital_id, "drug_id": drug_id, "drug_name": drug_name, "quantity": int(quantity),
        "unit_cost_inr": float(unit_cost_inr), "total_cost_inr": round(quantity * unit_cost_inr, 2), "reason": reason, "mode": mode,
        "status": status, "note": NOTE_BY_MODE[mode], "trigger_source": trigger_source, "created_by": created_by,
        "actioned_at": dt.datetime.now(dt.timezone.utc).isoformat() if status == "AUTO_APPROVED" else None,
    }
    repo.insert_order(order)

    if mode == "oversight" and phone_number:
        h = repo.get_hospital(hospital_id)
        provider = get_provider()
        res = provider.send_text(phone_number, alert_text(order, h["name"] if h else "your hospital"), ref_type="order", ref_id=order["id"])
        if res.ok and res.wamid:
            repo.record_wa_message(wamid=res.wamid, direction="out", provider=provider.name, peer=digits(phone_number), kind="po_alert",
                                   ref_type="order", ref_id=order["id"])
            repo.set_order_wamid(order["id"], res.wamid)
            order["wa_message_id"] = res.wamid
        else:
            order["note"] = _FAIL_NOTE.get(res.reason or "", f"WhatsApp send failed ({res.reason}). Decide here on the dashboard.")
            repo.set_order_status(order["id"], status, order["note"])
    return repo.get_order(order["id"]) or order


def phone_allowed(phone: str) -> bool:
    return digits(phone) in get_settings().allowed_numbers
