"""
Serving-side forecaster: loads a JSON artifact (gradient-boosted trees exported from scikit-learn) and predicts the
next 1-4 weeks of cases for a district. Pure Python: no numpy / sklearn / lightgbm needed at runtime.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Sequence

from .features import FEATURES, HORIZONS, contiguous, features_at, log_series

ARTIFACT = Path(__file__).with_name("artifacts") / "malaria_gbm_v2.json"


@lru_cache
def load_artifact(path: str | None = None) -> dict | None:
    p = Path(path) if path else ARTIFACT
    return json.loads(p.read_text()) if p.exists() else None


def predict_gbm(model: dict, x: Sequence[float]) -> float:
    """Sum of tree leaf values (shrinkage already folded in) on top of the base prediction, on the log1p scale."""
    total = model["base"]
    for t in model["trees"]:
        f, th, left, right = t["f"], t["t"], t["l"], t["r"]
        i = 0
        while f[i] >= 0:
            i = left[i] if x[f[i]] <= th[i] else right[i]
        total += t["v"][i]
    return total


def percentile_rank(value: float, quantiles: dict[str, float]) -> float:
    """Where ``value`` sits within a district's own historical weekly distribution (0..1), interpolating stored quantiles."""
    pts = sorted((float(k), v) for k, v in quantiles.items())
    if value <= pts[0][1]:
        return pts[0][0] / 100.0 * (value / pts[0][1]) if pts[0][1] > 0 else 0.0
    for (p0, v0), (p1, v1) in zip(pts, pts[1:]):
        if value <= v1:
            frac = 0.0 if v1 == v0 else (value - v0) / (v1 - v0)
            return (p0 + frac * (p1 - p0)) / 100.0
    return min(1.0, pts[-1][0] / 100.0 + 0.02)


def forecast(rows: Sequence[tuple[dt.date, float]], horizon_weeks: int = 2, artifact: dict | None = None) -> dict | None:
    """Forecast ``horizon_weeks`` ahead. Returns None when history is too thin (caller must fall back honestly)."""
    art = artifact or load_artifact()
    if art is None or not rows:
        return None
    weekly, last = contiguous(rows)
    ell = log_series(weekly)
    t = len(ell) - 1
    out = []
    for h in range(1, min(horizon_weeks, max(HORIZONS)) + 1):
        target = last + dt.timedelta(weeks=h)
        x = features_at(ell, t, h, target)
        if x is None:
            return None
        m = art["horizons"][str(h)]
        yhat = predict_gbm(m, x)
        out.append({
            "week": target.isoformat(),
            "predicted": max(0.0, math.expm1(yhat)),
            "lower": max(0.0, math.expm1(yhat + m["resid_q10"])),
            "upper": max(0.0, math.expm1(yhat + m["resid_q90"])),
        })
    return {"as_of": last.isoformat(), "weeks": out, "model_version": art["version"]}
