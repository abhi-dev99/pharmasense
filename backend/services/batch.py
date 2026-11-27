"""
Scheduled batch (EventBridge -> Lambda). Replaces the old Kafka "outbreak event -> PO generator" pipeline with
something that actually runs: for each hospital, create DRAFT purchase orders for HIGH-urgency items that do not
already have an open order. Idempotent - safe to run any number of times.
"""
from __future__ import annotations

import logging

from backend.db import db
from backend.services import forecast as forecast_svc, orders as orders_svc

log = logging.getLogger("pharmasense.batch")


def run_daily_batch() -> dict:
    created = skipped = 0
    for h in db.fetch_all("SELECT id FROM hospitals"):
        fc = forecast_svc.hospital_forecast(h["id"]) or {}
        for o in fc.get("orders", []):
            if o["urgency"] != "HIGH":
                continue
            open_order = db.fetch_one(
                "SELECT id FROM purchase_orders WHERE hospital_id = :h AND drug_id = :d AND status IN ('DRAFT', 'PENDING_APPROVAL')",
                {"h": h["id"], "d": o["drug_id"]})
            if open_order:
                skipped += 1
                continue
            orders_svc.create_order(hospital_id=h["id"], drug_id=o["drug_id"], drug_name=o["drug_name"], quantity=o["order_quantity"],
                                    unit_cost_inr=o["order_cost_inr"] / o["order_quantity"], reason=o["reason"], mode="manual",
                                    phone_number=None, created_by=None, trigger_source="ml_alert")
            created += 1
    log.info("daily batch: created=%s skipped_existing=%s", created, skipped)
    return {"created": created, "skipped_existing": skipped}
