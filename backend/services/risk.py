"""
Risk scoring. Two different, honestly-labelled methods:

* malaria  - a REAL forecast (gradient-boosted trees, see ml/regression/train.py). ``score`` is the percentile of the
             predicted weekly cases within the district's own training-years distribution; HIGH >= 90th, MEDIUM >= 75th.
* dengue / cholera / acute_diarrhoeal_disease - the public data is a sparse list of outbreak REPORTS, not a weekly
             series, so there is nothing to forecast from. We report a DESCRIPTIVE seasonal-climatology index
             (how active this calendar month usually is in the state) and label it as such.
"""
from __future__ import annotations

import datetime as dt
import math

from backend import repo
from backend.forecasting.model import forecast, load_artifact, percentile_rank

DISEASES = ("malaria", "dengue", "cholera", "acute_diarrhoeal_disease")
HORIZON_WEEKS = 2
HIGH_Q, MEDIUM_Q = 0.90, 0.75


def level(score: float | None) -> str:
    if score is None:
        return "UNKNOWN"
    return "HIGH" if score >= HIGH_Q else "MEDIUM" if score >= MEDIUM_Q else "LOW"


def _series_quantiles(values: list[float]) -> dict[str, float]:
    s = sorted(values)
    return {str(q): s[min(len(s) - 1, int(q / 100 * len(s)))] for q in (10, 25, 50, 75, 90, 95)}


def malaria_score(district: dict) -> dict:
    rows = repo.weekly_series(district["id"], "malaria", 60)
    pts = [(dt.date.fromisoformat(r["week"]), r["cases"]) for r in rows]
    art = load_artifact()
    f = forecast(pts, HORIZON_WEEKS)
    if f is None or art is None:
        return {"disease": "malaria", "score": None, "risk_level": "UNKNOWN", "predicted_cases": 0, "baseline_cases": 0,
                "model_used": "insufficient_history", "is_anomaly": False,
                "note": "Fewer than 52 weeks of reported data for this district: no forecast is made."}
    q = art["district_quantiles"].get(district["id"]) or _series_quantiles([c for _, c in pts])
    weekly_pred = sum(w["predicted"] for w in f["weeks"]) / len(f["weeks"])
    score = percentile_rank(weekly_pred, q)
    last52 = [c for _, c in pts[-52:]]
    return {
        "disease": "malaria", "score": round(score, 4), "risk_level": level(score),
        "predicted_cases": int(round(sum(w["predicted"] for w in f["weeks"]))),
        "baseline_cases": int(round(sum(last52) / max(len(last52), 1) * HORIZON_WEEKS)),
        "model_used": f"gradient_boosting ({f['model_version']})",
        "is_anomaly": bool(pts and pts[-1][1] >= q["95"] and pts[-1][1] >= 10),
        "observed_last_week": pts[-1][1], "as_of": f["as_of"], "horizon_weeks": HORIZON_WEEKS,
        "interval_80": [int(round(sum(w["lower"] for w in f["weeks"]))), int(round(sum(w["upper"] for w in f["weeks"])))],
        "weekly_forecast": f["weeks"],
    }


def seasonal_score(district: dict, disease: str, on: dt.date) -> dict:
    prof = repo.seasonal_profile(district["state"], disease)
    if len([p for p in prof if p["n"] >= 3]) < 6:      # too thin at state level -> national climatology
        prof = repo.seasonal_profile(None, disease)
    prof = [p for p in prof if p["n"] >= 3]
    this = next((p for p in prof if p["month"] == on.month), None)
    if not prof or this is None:
        return {"disease": disease, "score": None, "risk_level": "UNKNOWN", "predicted_cases": 0, "baseline_cases": 0,
                "model_used": "no_data", "is_anomaly": False, "note": "No reported outbreaks to build a seasonal profile from."}
    means = [p["mean_cases"] for p in prof]
    lo, hi = min(means), max(means)
    score = 0.0 if hi == lo else (this["mean_cases"] - lo) / (hi - lo)
    return {
        "disease": disease, "score": round(score, 4), "risk_level": level(score),
        "predicted_cases": int(round(this["mean_cases"])), "baseline_cases": int(round(sum(means) / len(means))),
        "model_used": "seasonal_climatology (descriptive, not a forecast)", "is_anomaly": False,
        "basis": f"mean cases per reported outbreak record in {district['state']} in month {on.month}",
    }


def district_risk(district_id: str, diseases: list[str], on: dt.date | None = None) -> dict | None:
    district = repo.get_district(district_id)
    if district is None:
        return None
    on = on or dt.date.today()
    scores = []
    for dz in diseases:
        if dz not in DISEASES:
            continue
        scores.append(malaria_score(district) if dz == "malaria" else seasonal_score(district, dz, on))
    as_of = next((s["as_of"] for s in scores if s.get("as_of")), None)
    return {"district_id": district_id, "district_name": district["name"], "state": district["state"], "scores": scores,
            "computed_at": on.isoformat(), "data_as_of": as_of}


_NATIONAL_CACHE: dict[str, tuple[float, dict]] = {}
NATIONAL_TTL_SECONDS = 300


def national_geojson(disease: str) -> dict:
    """Public endpoint, so it is cached per container for a few minutes: repeated calls cost no database time."""
    import time

    hit = _NATIONAL_CACHE.get(disease)
    if hit and time.time() - hit[0] < NATIONAL_TTL_SECONDS:
        return hit[1]
    result = _national_geojson(disease)
    _NATIONAL_CACHE[disease] = (time.time(), result)
    return result


def _national_geojson(disease: str) -> dict:
    if disease == "malaria":
        last = repo.latest_week("malaria")
        since = (dt.date.fromisoformat(last) - dt.timedelta(weeks=51)).isoformat() if last else None
        basis, as_of = "malaria cases, latest 52 weeks of data", last
    else:
        since, basis, as_of = None, f"{disease.replace('_', ' ')} - total cases in reported outbreak records, 2009-2022", None
    rows = repo.national_totals(disease, since)
    mx = max((math.log1p(r["cases"]) for r in rows), default=1.0) or 1.0
    feats = []
    for r in rows:
        c = r["cases"] or 0
        risk = math.log1p(c) / mx if c > 0 else 0.02          # log scale so one outlier cannot wash out the map
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                      "properties": {"mag": round(risk * 5, 3), "id": r["id"], "name": r["name"], "state": r["state"], "cases": int(c)}})
    return {"type": "FeatureCollection", "features": feats, "meta": {"disease": disease, "basis": basis, "data_as_of": as_of}}
