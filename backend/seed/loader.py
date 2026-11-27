"""
Runtime seed loader (standard library only, so it ships inside the Lambda package).

Loads the files in ``backend/seed/data`` through the DB facade, so the SAME code seeds a local
Postgres and an Aurora cluster. Idempotent: safe to re-run.
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import random
from pathlib import Path

from backend.auth.passwords import hash_password
from backend.db import DB, db as default_db
from backend.seed.sources import DEMO_USERS, DRUGS

DATA = Path(__file__).with_name("data")


def _num(v: str, cast=float):
    return None if v in ("", None) else cast(v)


def _rows(name: str):
    path = DATA / name
    opener = gzip.open if name.endswith(".gz") else open
    with opener(path, "rt", newline="") as f:
        yield from csv.DictReader(f)


def seed_reference(database: DB) -> dict:
    n = {}
    n["districts"] = database.executemany(
        "INSERT INTO districts (id, name, state, centroid_lat, centroid_lon, population) "
        "VALUES (:id, :name, :state, :lat, :lon, :pop) "
        "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, state = EXCLUDED.state, "
        "centroid_lat = EXCLUDED.centroid_lat, centroid_lon = EXCLUDED.centroid_lon, population = EXCLUDED.population",
        [{"id": r["id"], "name": r["name"], "state": r["state"], "lat": _num(r["centroid_lat"]),
          "lon": _num(r["centroid_lon"]), "pop": _num(r["population"], lambda x: int(float(x)))} for r in _rows("districts.csv")],
    )
    n["drugs"] = database.executemany(
        "INSERT INTO drugs (id, icmr_key, name, generic_name, dose_mg, formulation_type, price_inr, icmr_diseases, baseline_per_bed_day) "
        "VALUES (:id, :key, :name, :generic, :dose, :form, :price, CAST(:dz AS jsonb), :base) "
        "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, price_inr = EXCLUDED.price_inr, "
        "icmr_diseases = EXCLUDED.icmr_diseases, baseline_per_bed_day = EXCLUDED.baseline_per_bed_day",
        [{"id": r["id"], "key": r["icmr_key"], "name": r["name"], "generic": r["generic_name"], "dose": _num(r["dose_mg"]),
          "form": r["formulation_type"], "price": float(r["price_inr"]), "dz": json.dumps(r["icmr_diseases"].split("|")),
          "base": float(r["baseline_per_bed_day"])} for r in _rows("drugs.csv")],
    )
    n["hospitals"] = database.executemany(
        "INSERT INTO hospitals (id, name, district_id, lat, lon, tier, bed_count) "
        "VALUES (:id, :name, :did, :lat, :lon, :tier, :beds) "
        "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, district_id = EXCLUDED.district_id, bed_count = EXCLUDED.bed_count",
        [{"id": r["id"], "name": r["name"], "did": r["district_id"], "lat": float(r["lat"]), "lon": float(r["lon"]),
          "tier": r["tier"], "beds": int(r["bed_count"])} for r in _rows("hospitals.csv")],
    )
    return n


EPID_BATCH = 1000


def seed_epid(database: DB, *, force: bool = False, budget_seconds: float | None = None, offset: int = 0) -> dict:
    """Resumable load of epid_weekly with an EXPLICIT cursor (no assumptions about what is already in the table).

    Each batch is atomic and idempotent (ON CONFLICT DO NOTHING). ``budget_seconds`` stops cleanly before a Lambda timeout and
    the result carries ``next_offset``: call again with ``offset=next_offset`` until ``remaining`` is 0. A fresh call at offset 0
    on an already-complete table returns immediately."""
    import time

    rows = [{"d": r["district_id"], "z": r["disease"], "w": r["week_start_date"], "c": int(r["cases"])} for r in _rows("epid_weekly.csv.gz")]
    total = len(rows)
    if offset == 0 and not force:
        have = int((database.fetch_one("SELECT count(*) AS n FROM epid_weekly") or {"n": 0})["n"])
        if have >= total:
            return {"loaded": 0, "remaining": 0, "next_offset": total, "total": total}
    t0, i = time.time(), max(0, offset)
    while i < total:
        chunk = rows[i : i + EPID_BATCH]
        database.executemany(
            "INSERT INTO epid_weekly (district_id, disease, week_start_date, cases) "
            "VALUES (:d, :z, CAST(:w AS date), :c) ON CONFLICT DO NOTHING", chunk)
        i += len(chunk)
        if budget_seconds is not None and time.time() - t0 > budget_seconds:
            break
    return {"loaded": i - max(0, offset), "remaining": total - i, "next_offset": i, "total": total}


def seed_inventory(database: DB) -> int:
    """Deterministic, varied stock so the demo shows a realistic spread of urgencies. SYNTHETIC."""
    hospitals = list(_rows("hospitals.csv"))
    drugs = list(_rows("drugs.csv"))
    rows = []
    for h in hospitals:
        beds = int(h["bed_count"])
        for d in drugs:
            daily = max(float(d["baseline_per_bed_day"]) * beds, 0.5)
            rng = random.Random(f"{h['id']}:{d['icmr_key']}")          # str seeds are stable across runs
            days_cover = rng.lognormvariate(math.log(40), 0.85)          # median ~40 days, long tail either way
            rows.append({"h": h["id"], "d": d["id"], "stock": max(int(daily * days_cover), 0), "reorder": int(daily * 14)})
    return database.executemany(
        "INSERT INTO inventory (hospital_id, drug_id, stock_units, reorder_point) VALUES (:h, :d, :stock, :reorder) "
        "ON CONFLICT (hospital_id, drug_id) DO NOTHING",
        rows,
    )


def seed_users(database: DB, password: str) -> int:
    if not password or len(password) < 8:
        raise ValueError("DEMO_PASSWORD must be set (min 8 chars) to seed demo accounts")
    pw = hash_password(password)
    return database.executemany(
        "INSERT INTO app_users (email, password_hash, facility, hospital_id, role) VALUES (:e, :p, :f, :h, 'pharmacist') "
        "ON CONFLICT (email) DO NOTHING",
        [{"e": e, "p": pw, "f": f, "h": h} for e, f, h in DEMO_USERS],
    )


def seed_all(*, demo_password: str = "", database: DB | None = None, force_epid: bool = False,
             budget_seconds: float | None = None, epid_offset: int = 0) -> dict:
    database = database or default_db
    out = seed_reference(database)
    epid = seed_epid(database, force=force_epid, budget_seconds=budget_seconds, offset=epid_offset)
    out["epid_weekly"], out["epid_remaining"], out["epid_next_offset"] = epid["loaded"], epid["remaining"], epid["next_offset"]
    out["inventory"] = seed_inventory(database)
    out["users"] = seed_users(database, demo_password) if demo_password else 0
    return out


def reset_demo_password(password: str, *, database: DB | None = None) -> int:
    """Rotate the shared demo password (e.g. after changing the DEMO_PASSWORD secret). Returns accounts updated."""
    if not password or len(password) < 8:
        raise ValueError("DEMO_PASSWORD must be at least 8 characters")
    database = database or default_db
    return database.execute("UPDATE app_users SET password_hash = :p", {"p": hash_password(password)})
