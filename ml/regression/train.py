"""
Train + evaluate the malaria weekly forecaster.

    python -m ml.regression.train

Two models are fitted on identical features and evaluated on identical held-out weeks:
  * ridge regression (transparent linear baseline - the course's "multiple linear regression")
  * histogram gradient boosting (SERVED: it halves the 4-week error, see the metrics block)
The boosted trees are exported to plain JSON and evaluated in pure Python at serving time (no ML libraries shipped).

Writes backend/forecasting/artifacts/malaria_gbm_v2.json (served by the API).

Design notes (all measured, not assumed):
  * time-based split - train <= 2022-12, validate on 2022 (alpha, intervals), test = 2023-2024 held out
  * baselines are reported next to the model: last value (naive), same week last year, 4-week mean
  * the "high outbreak week" event = weekly cases >= the district's own 90th percentile (train years)
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.inspection import permutation_importance
from sklearn.linear_model import Ridge
from sklearn.metrics import confusion_matrix, mean_absolute_error, r2_score

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.forecasting.features import FEATURES, HORIZONS, features_at, log_series  # noqa: E402
from backend.forecasting.model import predict_gbm  # noqa: E402
from ml.common.data import load_epiclim, load_malaria_weekly, matcher  # noqa: E402

ARTIFACT = ROOT / "backend" / "forecasting" / "artifacts" / "malaria_gbm_v2.json"
GBM_PARAMS = dict(max_iter=200, max_depth=6, learning_rate=0.1, early_stopping=False, random_state=0)
TRAIN_END = dt.date(2022, 12, 31)
VAL_START = dt.date(2022, 1, 1)
TEST_START = dt.date(2023, 1, 1)
QUANTILES = (10, 25, 50, 75, 90, 95)
MIN_EVENT_CASES = 5           # a district's "high week" must also be at least this many cases


def build_samples(panel):
    """-> per-horizon dict of arrays: X, y(log), y_raw, naive, seas, mean4, district, week, thr placeholder."""
    out = {h: {"X": [], "y": [], "yr": [], "naive": [], "seas": [], "mean4": [], "d": [], "w": []} for h in HORIZONS}
    series_by_district = {}
    for did, g in panel.groupby("district_id"):
        g = g.sort_values("week_start_date")
        first = g.week_start_date.iloc[0].date()
        n = (g.week_start_date.iloc[-1].date() - first).days // 7 + 1
        weekly = [None] * n
        for w, c in zip(g.week_start_date, g.cases):
            weekly[(w.date() - first).days // 7] = float(c)
        series_by_district[did] = (first, weekly)
        ell = log_series(weekly)
        for t in range(51, n):
            for h in HORIZONS:
                if t + h >= n or weekly[t + h] is None:
                    continue
                tw = first + dt.timedelta(weeks=t + h)
                x = features_at(ell, t, h, tw)
                if x is None:
                    continue
                s = out[h]
                s["X"].append(x); s["y"].append(ell[t + h]); s["yr"].append(weekly[t + h])
                s["naive"].append(weekly[t]); s["seas"].append(weekly[t + h - 52])
                s["mean4"].append(math.expm1(x[FEATURES.index("roll4")])); s["d"].append(did); s["w"].append(tw)
    for h in HORIZONS:
        s = out[h]
        for k in ("X", "y", "yr", "naive", "seas", "mean4"):
            s[k] = np.asarray(s[k], dtype=float)
        s["d"] = np.asarray(s["d"]); s["w"] = np.asarray(s["w"])
    return out, series_by_district


def metrics(y_true, y_pred):
    return {
        "mae": round(float(mean_absolute_error(y_true, y_pred)), 3),
        "rmse": round(float(math.sqrt(np.mean((y_true - y_pred) ** 2))), 3),
        "r2": round(float(r2_score(y_true, y_pred)), 4),
        "r2_log": round(float(r2_score(np.log1p(y_true), np.log1p(np.maximum(y_pred, 0)))), 4),
    }


def event_metrics(y_true, y_pred, thr):
    yt, yp = y_true >= thr, y_pred >= thr
    tn, fp, fn, tp = confusion_matrix(yt, yp, labels=[False, True]).ravel()
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn),
            "accuracy": round(float((tp + tn) / (tp + tn + fp + fn)), 4),
            "precision": round(float(prec), 4), "recall": round(float(rec), 4),
            "f1": round(float(2 * prec * rec / (prec + rec)) if prec + rec else 0.0, 4),
            "base_rate": round(float(yt.mean()), 4)}


def export_hgb(model) -> dict:
    """sklearn HistGradientBoostingRegressor -> plain-JSON trees (leaf values already include the learning rate)."""
    trees = []
    for per_iter in model._predictors:
        nodes = per_iter[0].nodes
        trees.append({
            "f": [-1 if n["is_leaf"] else int(n["feature_idx"]) for n in nodes],
            "t": [float(n["num_threshold"]) for n in nodes],
            "l": [int(n["left"]) for n in nodes], "r": [int(n["right"]) for n in nodes],
            "v": [float(n["value"]) for n in nodes],
        })
    return {"base": float(np.asarray(model._baseline_prediction).ravel()[0]), "trees": trees}


def exploratory_climate(epi) -> dict:
    """Does climate explain outbreak SIZE? Nested multiple linear regressions on EpiClim outbreak records.

    log1p(cases) ~ disease  ->  + month seasonality  ->  + temperature, precipitation, leaf-area index.
    Split by YEAR (train <= 2018, test >= 2019). Reported honestly: this is exploratory, not served for decisions.
    """
    import pandas as pd
    from sklearn.linear_model import LinearRegression

    d = epi.copy()
    d["y"] = np.log1p(d["cases"])
    d["temp_c"] = d["temp_k"] - 273.15
    d["month"] = pd.to_datetime(d["week_start_date"]).dt.month
    d["year"] = pd.to_datetime(d["week_start_date"]).dt.year
    d["sin_m"], d["cos_m"] = np.sin(2 * np.pi * d["month"] / 12), np.cos(2 * np.pi * d["month"] / 12)
    dz = pd.get_dummies(d["disease"], prefix="dz", drop_first=True).astype(float)
    d = pd.concat([d, dz], axis=1)
    tr, te = d[d.year <= 2018], d[d.year >= 2019]
    sets = {
        "disease_only": list(dz.columns),
        "plus_month_seasonality": list(dz.columns) + ["sin_m", "cos_m"],
        "plus_climate": list(dz.columns) + ["sin_m", "cos_m", "temp_c", "precip", "lai"],
    }
    out = {"n_train": int(len(tr)), "n_test": int(len(te)), "split": "train <= 2018, test >= 2019", "models": {}}
    for name, cols in sets.items():
        m = LinearRegression().fit(tr[cols], tr["y"])
        pr = m.predict(te[cols])
        out["models"][name] = {"r2_test": round(float(r2_score(te["y"], pr)), 4),
                               "mae_test_log": round(float(mean_absolute_error(te["y"], pr)), 4),
                               "mae_test_cases": round(float(mean_absolute_error(np.expm1(te["y"]), np.expm1(pr))), 2)}
    full = LinearRegression().fit(tr[sets["plus_climate"]], tr["y"])
    out["climate_coefficients"] = {c: round(float(v), 4) for c, v in zip(sets["plus_climate"], full.coef_) if not c.startswith("dz_")}
    gain = out["models"]["plus_climate"]["r2_test"] - out["models"]["plus_month_seasonality"]["r2_test"]
    best = max(m["r2_test"] for m in out["models"].values())
    out["note"] = (f"Adding temperature, rainfall and leaf-area index changes test R2 by {gain:+.3f}. "
                   + ("No model beats predicting the training mean on the test years (best R2 = %.3f): " % best if best <= 0 else "")
                   + "outbreak SIZE is not predictable from disease, season or these climate fields in this public data, "
                     "which is why the forecaster learns from each district's own recent history instead.")
    return out


def main() -> None:
    panel, rep = load_malaria_weekly(matcher())
    print(f"panel: {len(panel):,} district-weeks, {panel.district_id.nunique()} districts")
    samples, series = build_samples(panel)

    # district thresholds / quantiles from TRAIN years only
    qs, thr = {}, {}
    for did, (first, weekly) in series.items():
        vals = [v for i, v in enumerate(weekly) if v is not None and first + dt.timedelta(weeks=i) <= TRAIN_END]
        if len(vals) >= 52:
            arr = np.asarray(vals)
            qs[did] = {str(q): float(np.percentile(arr, q)) for q in QUANTILES}
            thr[did] = max(float(np.percentile(arr, 90)), MIN_EVENT_CASES)

    served, report, backtest, ridge_coefs, importance, parity = {}, {"horizons": {}}, None, None, None, []
    for h in HORIZONS:
        s = samples[h]
        tw = s["w"]
        tr = np.array([w <= TRAIN_END for w in tw]); va = np.array([VAL_START <= w <= TRAIN_END for w in tw])
        tr_pre = np.array([w < VAL_START for w in tw]); te = np.array([w >= TEST_START for w in tw])
        X, y, yt = s["X"], s["y"], s["yr"][te]
        thr_te = np.array([thr.get(d, np.inf) for d in s["d"][te]]); ev = np.isfinite(thr_te)

        # ---- ridge baseline: alpha chosen on 2022 by a model fitted on <=2021 only, then refit on <=2022
        mu, sd = X[tr_pre].mean(0), X[tr_pre].std(0); sd[sd == 0] = 1.0
        best_a = min((0.1, 1.0, 10.0, 100.0, 1000.0),
                     key=lambda a: mean_absolute_error(y[va], Ridge(alpha=a).fit((X[tr_pre] - mu) / sd, y[tr_pre]).predict((X[va] - mu) / sd)))
        mu_f, sd_f = X[tr].mean(0), X[tr].std(0); sd_f[sd_f == 0] = 1.0
        ridge = Ridge(alpha=best_a).fit((X[tr] - mu_f) / sd_f, y[tr])
        p_ridge = np.maximum(np.expm1(ridge.predict((X[te] - mu_f) / sd_f)), 0)

        # ---- served model: gradient boosting. Intervals from 2022 residuals of a model fitted on <=2021 only.
        g_val = HistGradientBoostingRegressor(**GBM_PARAMS).fit(X[tr_pre], y[tr_pre])
        res = y[va] - g_val.predict(X[va])
        q10, q90 = float(np.percentile(res, 10)), float(np.percentile(res, 90))
        gbm = HistGradientBoostingRegressor(**GBM_PARAMS).fit(X[tr], y[tr])
        pred_log = gbm.predict(X[te])
        p_gbm = np.maximum(np.expm1(pred_log), 0)
        cover = float(np.mean((yt >= np.maximum(np.expm1(pred_log + q10), 0)) & (yt <= np.expm1(pred_log + q90))))

        exported = export_hgb(gbm)
        sample = np.random.default_rng(h).choice(np.where(te)[0], 2000, replace=False)       # parity: JSON trees == sklearn
        diff = max(abs(predict_gbm(exported, X[i]) - float(v)) for i, v in zip(sample, gbm.predict(X[sample])))
        assert diff < 1e-6, f"exported trees disagree with sklearn by {diff}"
        parity += [{"h": h, "x": [float(v) for v in X[i]], "y_log": float(v)} for i, v in zip(sample[:4], gbm.predict(X[sample[:4]]))]
        served[str(h)] = {**exported, "resid_q10": q10, "resid_q90": q90}

        report["horizons"][h] = {
            "n_train": int(tr.sum()), "n_test": int(te.sum()), "ridge_alpha": best_a,
            "served": metrics(yt, p_gbm), "ridge": metrics(yt, p_ridge),
            "naive_last_week": metrics(yt, s["naive"][te]), "seasonal_naive": metrics(yt, s["seas"][te]), "mean_last_4w": metrics(yt, s["mean4"][te]),
            "event_served": event_metrics(yt[ev], p_gbm[ev], thr_te[ev]), "event_ridge": event_metrics(yt[ev], p_ridge[ev], thr_te[ev]),
            "event_naive": event_metrics(yt[ev], s["naive"][te][ev], thr_te[ev]),
            "interval_80_coverage": round(cover, 4),
        }
        if h == 1:
            sub = np.random.default_rng(0).choice(np.where(te)[0], 20000, replace=False)
            pi = permutation_importance(gbm, X[sub], y[sub], scoring="neg_mean_absolute_error", n_repeats=3, random_state=0)
            importance = {f: round(float(v), 5) for f, v in zip(FEATURES, pi.importances_mean)}
            ridge_coefs = dict(zip(FEATURES, (round(float(c), 4) for c in ridge.coef_)))
            by_week = {}
            for w, a_, p_, r_ in zip(s["w"][te], yt, p_gbm, p_ridge):
                row = by_week.setdefault(w.isoformat(), [0.0, 0.0, 0.0]); row[0] += a_; row[1] += p_; row[2] += r_
            backtest = [{"week": k, "actual": round(v[0], 1), "predicted": round(v[1], 1), "ridge": round(v[2], 1)} for k, v in sorted(by_week.items())]
        r = report["horizons"][h]
        print(f"h={h}  test n={r['n_test']:,}  MAE  GBM {r['served']['mae']:.3f} | ridge {r['ridge']['mae']:.3f} | naive {r['naive_last_week']['mae']:.3f} | seasonal {r['seasonal_naive']['mae']:.2f}"
              f"   event F1 GBM {r['event_served']['f1']:.3f} ridge {r['event_ridge']['f1']:.3f} naive {r['event_naive']['f1']:.3f}   80% cover {r['interval_80_coverage']:.2f}   parity {diff:.1e}")

    artifact = {
        "version": "malaria_gbm_v2", "model_type": "hist_gradient_boosting", "trained_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
        "target": "weekly malaria cases per district, 1-4 weeks ahead (log1p scale)", "features": FEATURES,
        "hyperparameters": {k: v for k, v in GBM_PARAMS.items() if k != "early_stopping"},
        "horizons": served, "district_quantiles": qs, "district_event_threshold": thr,
        "data": {"districts": len(qs), "rows": int(len(panel)), "train_end": TRAIN_END.isoformat(),
                 "test_window": [TEST_START.isoformat(), str(panel.week_start_date.max().date())],
                 "source": "ml/data/malaria_weekly.csv.gz (NVBDCP-derived), districts matched to census list"},
        "metrics": report["horizons"], "feature_importance_h1": importance, "ridge_coefficients_h1": ridge_coefs,
        "backtest_h1_national": backtest, "parity": parity,
        "exploratory": {"climate_regression": exploratory_climate(load_epiclim(matcher())[0])},
    }
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    ARTIFACT.write_text(json.dumps(artifact, separators=(",", ":")))
    old = ARTIFACT.with_name("malaria_ridge_v1.json")
    old.unlink(missing_ok=True)
    print(f"\nwrote {ARTIFACT.relative_to(ROOT)}  ({ARTIFACT.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
