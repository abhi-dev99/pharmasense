"""
All SQL lives here. Functions take/return plain dicts and never branch on the DB driver.
(`db` is imported lazily-by-use so importing this module needs no database.)
"""
from __future__ import annotations

import json
import secrets
from typing import Any

from backend.db import db


def _json(v: Any):
    return json.loads(v) if isinstance(v, str) else v


# --------------------------------------------------------------------------- users
def get_user(email: str) -> dict | None:
    return db.fetch_one("SELECT * FROM app_users WHERE lower(email) = lower(:e)", {"e": email})


# --------------------------------------------------------------------------- places
def get_hospital(hospital_id: str) -> dict | None:
    return db.fetch_one(
        "SELECT h.id, h.name, h.district_id, h.tier, h.bed_count, h.lat, h.lon, "
        "d.name AS district_name, d.state AS state "
        "FROM hospitals h JOIN districts d ON d.id = h.district_id WHERE h.id = :id",
        {"id": hospital_id},
    )


def get_district(district_id: str) -> dict | None:
    return db.fetch_one("SELECT * FROM districts WHERE id = :id", {"id": district_id})


def list_hospital_inventory(hospital_id: str) -> list[dict]:
    rows = db.fetch_all(
        "SELECT i.stock_units, i.reorder_point, i.updated_at, "
        "g.id AS drug_id, g.icmr_key, g.name, g.generic_name, g.dose_mg, g.formulation_type, g.price_inr, "
        "g.icmr_diseases, g.baseline_per_bed_day "
        "FROM inventory i JOIN drugs g ON g.id = i.drug_id WHERE i.hospital_id = :h ORDER BY g.name",
        {"h": hospital_id},
    )
    for r in rows:
        r["icmr_diseases"] = _json(r["icmr_diseases"]) or []
    return rows


# --------------------------------------------------------------------------- epidemiology
def latest_week(disease: str) -> str | None:
    r = db.fetch_one("SELECT max(week_start_date) AS w FROM epid_weekly WHERE disease = :z", {"z": disease})
    return r["w"] if r and r["w"] else None


def weekly_series(district_id: str, disease: str, weeks: int) -> list[dict]:
    """Newest ``weeks`` rows for a district/disease, returned OLDEST first."""
    rows = db.fetch_all(
        "SELECT week_start_date AS week, cases FROM epid_weekly "
        "WHERE district_id = :d AND disease = :z ORDER BY week_start_date DESC LIMIT :n",
        {"d": district_id, "z": disease, "n": weeks},
    )
    return list(reversed(rows))


def national_totals(disease: str, since: str | None) -> list[dict]:
    return db.fetch_all(
        "SELECT d.id, d.name, d.state, d.centroid_lat AS lat, d.centroid_lon AS lon, COALESCE(SUM(e.cases), 0) AS cases "
        "FROM districts d LEFT JOIN epid_weekly e ON e.district_id = d.id AND e.disease = :z "
        "AND (CAST(:since AS date) IS NULL OR e.week_start_date >= CAST(:since AS date)) "
        "WHERE d.centroid_lat IS NOT NULL GROUP BY d.id, d.name, d.state, d.centroid_lat, d.centroid_lon",
        {"z": disease, "since": since},
    )


def seasonal_profile(state: str | None, disease: str) -> list[dict]:
    """Mean reported cases per record by calendar month, for one state or (state=None) nationally."""
    return db.fetch_all(
        "SELECT CAST(EXTRACT(MONTH FROM e.week_start_date) AS INT) AS month, CAST(AVG(e.cases) AS DOUBLE PRECISION) AS mean_cases, COUNT(*) AS n "
        "FROM epid_weekly e JOIN districts d ON d.id = e.district_id "
        "WHERE e.disease = :z AND (CAST(:s AS TEXT) IS NULL OR d.state = :s) GROUP BY 1 ORDER BY 1",
        {"s": state, "z": disease},
    )


def get_drug(drug_id: str) -> dict | None:
    return db.fetch_one("SELECT id, name, price_inr FROM drugs WHERE id = :id", {"id": drug_id})


# --------------------------------------------------------------------------- orders
def new_order_id() -> str:
    return secrets.token_hex(4).upper()


def insert_order(o: dict) -> None:
    db.execute(
        "INSERT INTO purchase_orders (id, hospital_id, drug_id, drug_name, quantity, unit_cost_inr, total_cost_inr, "
        "reason, mode, status, note, trigger_source, created_by, actioned_at) "
        "VALUES (:id, :hospital_id, :drug_id, :drug_name, :quantity, :unit_cost_inr, :total_cost_inr, :reason, :mode, "
        ":status, :note, :trigger_source, :created_by, CAST(:actioned_at AS timestamptz))",
        {**{"trigger_source": "manual", "created_by": None, "actioned_at": None, "note": None, "reason": None}, **o},
    )


def get_order(order_id: str) -> dict | None:
    return db.fetch_one("SELECT * FROM purchase_orders WHERE id = :id", {"id": order_id})


def list_orders(hospital_id: str, limit: int = 100) -> list[dict]:
    return db.fetch_all(
        "SELECT * FROM purchase_orders WHERE hospital_id = :h ORDER BY created_at DESC LIMIT :n", {"h": hospital_id, "n": limit}
    )


def set_order_status(order_id: str, status: str, note: str, *, only_from: tuple[str, ...] = ()) -> bool:
    """Move an order to a new status. ``only_from`` makes it a compare-and-set (returns False if no row changed)."""
    cond = ""
    params: dict[str, Any] = {"id": order_id, "s": status, "n": note}
    if only_from:
        cond = " AND status IN (" + ",".join(f":f{i}" for i in range(len(only_from))) + ")"
        params.update({f"f{i}": v for i, v in enumerate(only_from)})
    return db.execute(
        "UPDATE purchase_orders SET status = :s, note = :n, actioned_at = now() WHERE id = :id" + cond, params
    ) > 0


def set_order_wamid(order_id: str, wamid: str) -> None:
    db.execute("UPDATE purchase_orders SET wa_message_id = :w WHERE id = :id", {"w": wamid, "id": order_id})


# --------------------------------------------------------------------------- whatsapp ledger
def record_wa_message(*, wamid: str, direction: str, provider: str, peer: str | None, kind: str,
                      ref_type: str | None = None, ref_id: str | None = None, status: str = "sent", error: str | None = None) -> bool:
    """Insert once. Returns False if this wamid was already recorded (idempotency for inbound redeliveries)."""
    return db.execute(
        "INSERT INTO whatsapp_messages (wamid, direction, provider, peer, kind, ref_type, ref_id, status, error) "
        "VALUES (:w, :d, :p, :peer, :k, :rt, :ri, :s, :e) ON CONFLICT (wamid) DO NOTHING",
        {"w": wamid, "d": direction, "p": provider, "peer": peer, "k": kind, "rt": ref_type, "ri": ref_id, "s": status, "e": error},
    ) > 0


def find_wa_message(wamid: str) -> dict | None:
    return db.fetch_one("SELECT * FROM whatsapp_messages WHERE wamid = :w", {"w": wamid})


def latest_open_order_for_peer(peer: str) -> dict | None:
    """The most recent alert we sent to this number whose order is still awaiting a decision."""
    return db.fetch_one(
        "SELECT o.* FROM whatsapp_messages m JOIN purchase_orders o ON o.id = m.ref_id "
        "WHERE m.direction = 'out' AND m.ref_type = 'order' AND m.peer = :p AND o.status = 'PENDING_APPROVAL' "
        "ORDER BY m.created_at DESC LIMIT 1",
        {"p": peer},
    )
