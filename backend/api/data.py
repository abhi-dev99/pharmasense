from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Query

from backend import repo
from backend.api.deps import current_user, hospital_scope
from backend.forecasting.model import load_artifact
from backend.services import briefs, forecast as forecast_svc, risk as risk_svc

router = APIRouter(tags=["data"])


@router.get("/risk/national")
def national(disease: str = "malaria"):
    if disease not in risk_svc.DISEASES:
        raise HTTPException(400, f"disease must be one of {', '.join(risk_svc.DISEASES)}")
    return risk_svc.national_geojson(disease)


@router.get("/risk/district/{district_id}")
def district(district_id: str, diseases: str = "malaria,dengue", _: dict = Depends(current_user)):
    out = risk_svc.district_risk(district_id, [d.strip() for d in diseases.split(",") if d.strip()])
    if out is None:
        raise HTTPException(404, "District not found")
    return out


@router.get("/hospitals/{hospital_id}")
def hospital(hospital_id: str, _: dict = Depends(hospital_scope)):
    h = repo.get_hospital(hospital_id)
    if h is None:
        raise HTTPException(404, "Hospital not found")
    return {"id": h["id"], "name": h["name"], "district_id": h["district_id"], "district_name": h["district_name"],
            "state": h["state"], "tier": h["tier"], "bed_count": h["bed_count"]}


@router.get("/hospitals/{hospital_id}/inventory")
def inventory(hospital_id: str, _: dict = Depends(hospital_scope)):
    return {"hospital_id": hospital_id, "inventory": [
        {"id": f"{hospital_id}:{r['drug_id']}", "stock_units": r["stock_units"], "reorder_point": r["reorder_point"], "updated_at": r["updated_at"],
         "drugs": {k: r[k] for k in ("name", "generic_name", "dose_mg", "formulation_type", "price_inr", "icmr_diseases")} | {"id": r["drug_id"]}}
        for r in repo.list_hospital_inventory(hospital_id)]}


@router.get("/forecast/hospital/{hospital_id}")
def hospital_forecast(hospital_id: str, horizon_weeks: int = Query(4, ge=1, le=12), budget_inr: float | None = Query(None, gt=0),
                      _: dict = Depends(hospital_scope)):
    out = forecast_svc.hospital_forecast(hospital_id, horizon_weeks, budget_inr)
    if out is None:
        raise HTTPException(404, "Hospital not found")
    return out


@router.get("/forecast/seasonal/{district_id}")
def seasonal(district_id: str, disease: str = "malaria", _: dict = Depends(current_user)):
    d = repo.get_district(district_id)
    if d is None:
        raise HTTPException(404, "District not found")
    prof = [p for p in repo.seasonal_profile(d["state"], disease) if p["n"] >= 3]
    mean = sum(p["mean_cases"] for p in prof) / len(prof) if prof else 0
    return {"district_id": district_id, "state": d["state"], "disease": disease, "basis": "historical mean cases per record by calendar month (descriptive)",
            "months": [{"month": p["month"], "mean_cases": round(p["mean_cases"], 2), "index": round(p["mean_cases"] / mean, 3) if mean else None, "n": p["n"]} for p in prof]}


@router.get("/brief/hospital/{hospital_id}")
def brief(hospital_id: str, _: dict = Depends(hospital_scope)):
    out = briefs.hospital_brief(hospital_id)
    if out is None:
        raise HTTPException(404, "Hospital not found")
    return out


@router.get("/model/evaluation")
def model_evaluation():
    """Held-out evaluation of the served forecaster - public on purpose: it is the evidence for the model."""
    a = load_artifact()
    if a is None:
        raise HTTPException(503, "No model artifact loaded")
    return {"version": a["version"], "model_type": a["model_type"], "hyperparameters": a["hyperparameters"], "trained_at": a["trained_at"],
            "target": a["target"], "data": a["data"], "features": a["features"],
            "feature_importance_h1": a["feature_importance_h1"], "ridge_coefficients_h1": a["ridge_coefficients_h1"], "metrics": a["metrics"],
            "backtest_h1_national": a["backtest_h1_national"], "exploratory": a.get("exploratory"),
            "limitations": ["Covers malaria only: dengue/cholera/diarrhoeal data are sparse outbreak reports, so they get a descriptive seasonal index, not a forecast.",
                            "Data ends 2024-12-23, so forecasts are a replay as of that date, not live.",
                            "Tree models cannot extrapolate beyond the levels seen in training (largest district-week: 3,537 cases); a larger surge would be under-forecast.",
                            "Coverage: ~84% of malaria rows could be matched to census districts; renamed/new districts are excluded.",
                            "Retransformation from log scale slightly under-predicts means; intervals are empirical (2022 validation residuals) and cover ~80% of held-out weeks."]}
