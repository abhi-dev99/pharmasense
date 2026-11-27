"""
Hospital procurement forecast: expected cases -> expected drug units (ICMR) -> days of cover -> suggested orders.

    expected units over the horizon = background use  (beds x per-bed rate x seasonal factor)
                                    + outbreak use    (forecast malaria district cases x hospital share x ICMR units/case)

ASSUMPTIONS (surfaced in the response, tunable in backend/seed/sources.py): the hospital's share of district cases by
tier; per-bed background consumption; equal weighting of P. vivax / P. falciparum protocols.
"""
from __future__ import annotations

import datetime as dt
import math

from backend import repo
from backend.forecasting.model import forecast
from backend.seed.sources import HOSPITAL_CASE_SHARE
from backend.services import icmr

MAX_ORDERS = 8
DEFAULT_BUDGET_INR = 1_500_000
ORDER_BELOW_DAYS = 45
TARGET_COVER_DAYS = 60


def _seasonal_factor(state: str, diseases: list[str], month: int) -> float:
    """Mean over the drug's non-malaria diseases of (this month's mean / overall mean), clamped to [0.6, 1.6]."""
    factors = []
    for dz in diseases:
        if dz == "malaria":
            continue
        prof = [p for p in repo.seasonal_profile(state, dz) if p["n"] >= 3] or [p for p in repo.seasonal_profile(None, dz) if p["n"] >= 3]
        cur = next((p for p in prof if p["month"] == month), None)
        if prof and cur:
            factors.append(cur["mean_cases"] / (sum(p["mean_cases"] for p in prof) / len(prof)))
    return min(1.6, max(0.6, sum(factors) / len(factors))) if factors else 1.0


def hospital_forecast(hospital_id: str, horizon_weeks: int = 4, budget_inr: float | None = None) -> dict | None:
    h = repo.get_hospital(hospital_id)
    if h is None:
        return None
    horizon_weeks = max(1, min(int(horizon_weeks), 12))
    days = 7 * horizon_weeks
    beds = h["bed_count"] or 200
    share = HOSPITAL_CASE_SHARE.get(h["tier"], 0.2)
    month = dt.date.today().month

    rows = repo.weekly_series(h["district_id"], "malaria", 60)
    f = forecast([(dt.date.fromisoformat(r["week"]), r["cases"]) for r in rows], min(horizon_weeks, 4))
    district_cases = hosp_cases = 0.0
    if f:
        district_cases = sum(w["predicted"] for w in f["weeks"])
        if horizon_weeks > len(f["weeks"]):               # beyond the 4 modelled weeks: hold the last forecast level
            district_cases += f["weeks"][-1]["predicted"] * (horizon_weeks - len(f["weeks"]))
        hosp_cases = district_cases * share
    mal_units = icmr.units_per_case("malaria")

    orders = []
    for g in repo.list_hospital_inventory(hospital_id):
        background = g["baseline_per_bed_day"] * beds * _seasonal_factor(h["state"], g["icmr_diseases"], month) * days
        outbreak = hosp_cases * mal_units.get(g["icmr_key"], 0.0)
        demand = background + outbreak
        daily = demand / days
        cover = g["stock_units"] / daily if daily > 0 else 999.0
        if cover >= ORDER_BELOW_DAYS:
            continue
        qty = max(1, math.ceil(daily * TARGET_COVER_DAYS - g["stock_units"]))
        urgency = "HIGH" if cover < 14 else "MEDIUM" if cover < 30 else "LOW"
        why = [f"{cover:.0f}d of cover at {daily:,.0f}/day"]
        if outbreak >= 5:
            why.append(f"malaria forecast adds {outbreak:,.0f} units (~{hosp_cases:,.0f} hospital cases)")
        why.append(f"replenish to {TARGET_COVER_DAYS}d")
        orders.append({"drug_id": g["drug_id"], "drug_name": g["name"], "order_quantity": qty,
                       "order_cost_inr": round(qty * g["price_inr"], 2), "weeks_of_cover": round(cover / 7, 1),
                       "urgency": urgency, "reason": " · ".join(why), "_unit": g["price_inr"]})

    rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    orders.sort(key=lambda o: (rank[o["urgency"]], -o["order_cost_inr"]))
    orders = orders[:MAX_ORDERS]
    cap = DEFAULT_BUDGET_INR if budget_inr is None else float(budget_inr)
    total = sum(o["order_cost_inr"] for o in orders)
    status = "OPTIMAL" if orders else "NO_ACTION_REQUIRED"
    if total > cap > 0:
        scale = cap / total
        for o in orders:
            o["order_quantity"] = max(1, int(o["order_quantity"] * scale))
            o["order_cost_inr"] = round(o["order_quantity"] * o["_unit"], 2)
        status, total = "BUDGET_CONSTRAINED", sum(o["order_cost_inr"] for o in orders)
    for o in orders:
        o.pop("_unit")
    return {
        "hospital_id": hospital_id, "optimization_status": status, "orders": orders, "total_cost_inr": round(total, 2),
        "drugs_at_risk": [o["drug_name"] for o in orders if o["urgency"] == "HIGH"],
        "as_of": f["as_of"] if f else None,
        "outlook": {"horizon_weeks": horizon_weeks, "district_malaria_cases": round(district_cases), "hospital_malaria_cases": round(hosp_cases),
                    "model": f["model_version"] if f else "no_forecast (insufficient malaria history)"},
        "assumptions": {"hospital_case_share": share, "tier": h["tier"], "beds": beds, "order_below_days": ORDER_BELOW_DAYS,
                        "target_cover_days": TARGET_COVER_DAYS, "budget_inr": cap,
                        "note": "Stock levels are synthetic demo data; consumption rates and case share are assumptions."},
    }
