"""
Train + evaluate the malaria weekly forecaster (multiple linear / ridge regression on log1p cases).

    python -m ml.regression.train

Writes:
  backend/forecasting/artifacts/malaria_ridge_v1.json   (served by the API; ~100 KB)
  docs/model_card.md                                    (metrics, data, limits - generated, never hand-edited)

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
from sklearn.linear_model import Ridge
from sklearn.metrics import confusion_matrix, mean_absolute_error, r2_score

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.forecasting.features import FEATURES, HORIZONS, features_at, log_series  # noqa: E402
from ml.common.data import load_malaria_weekly, matcher  # noqa: E402

ARTIFACT = ROOT / "backend" / "forecasting" / "artifacts" / "malaria_ridge_v1.json"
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

    result, scaler_ref, backtest = {"horizons": {}}, None, None
    report = {"horizons": {}}
    for h in HORIZONS:
        s = samples[h]
        tw = s["w"]
        tr = np.array([w <= TRAIN_END for w in tw]); va = np.array([VAL_START <= w <= TRAIN_END for w in tw])
        tr_pre = np.array([w < VAL_START for w in tw]); te = np.array([w >= TEST_START for w in tw])
        keep_te = te & np.array([d in thr for d in s["d"]])

        # alpha chosen on 2022 using a model fitted on <=2021 only
        mu, sd = s["X"][tr_pre].mean(0), s["X"][tr_pre].std(0)
        sd[sd == 0] = 1.0
        best_a, best = None, 1e18
        for a in (0.1, 1.0, 10.0, 100.0, 1000.0):
            m = Ridge(alpha=a).fit((s["X"][tr_pre] - mu) / sd, s["y"][tr_pre])
            e = mean_absolute_error(s["y"][va], m.predict((s["X"][va] - mu) / sd))
            if e < best:
                best_a, best = a, e
        # validation residual quantiles (log scale) -> prediction intervals
        m_val = Ridge(alpha=best_a).fit((s["X"][tr_pre] - mu) / sd, s["y"][tr_pre])
        res = s["y"][va] - m_val.predict((s["X"][va] - mu) / sd)
        q10, q90 = float(np.percentile(res, 10)), float(np.percentile(res, 90))

        # final fit on everything <= 2022-12-31 (this is what is served)
        mu_f, sd_f = s["X"][tr].mean(0), s["X"][tr].std(0)
        sd_f[sd_f == 0] = 1.0
        model = Ridge(alpha=best_a).fit((s["X"][tr] - mu_f) / sd_f, s["y"][tr])
        scaler_ref = (mu_f, sd_f) if h == 1 else scaler_ref
        pred = np.maximum(np.expm1(model.predict((s["X"][te] - mu_f) / sd_f)), 0)
        yt = s["yr"][te]
        thr_te = np.array([thr.get(d, np.inf) for d in s["d"][te]])
        cover = float(np.mean((yt >= np.maximum(np.expm1(model.predict((s["X"][te] - mu_f) / sd_f) + q10), 0))
                              & (yt <= np.expm1(model.predict((s["X"][te] - mu_f) / sd_f) + q90))))
        report["horizons"][h] = {
            "n_train": int(tr.sum()), "n_test": int(te.sum()), "alpha": best_a,
            "ridge": metrics(yt, pred),
            "naive_last_week": metrics(yt, s["naive"][te]),
            "seasonal_naive": metrics(yt, s["seas"][te]),
            "mean_last_4w": metrics(yt, s["mean4"][te]),
            "event_ridge": event_metrics(yt[np.isfinite(thr_te)], pred[np.isfinite(thr_te)], thr_te[np.isfinite(thr_te)]),
            "event_naive": event_metrics(yt[np.isfinite(thr_te)], s["naive"][te][np.isfinite(thr_te)], thr_te[np.isfinite(thr_te)]),
            "interval_80_coverage": round(cover, 4),
        }
        result["horizons"][str(h)] = {
            "intercept": float(model.intercept_), "coef": [float(c) for c in model.coef_],
            "resid_q10": q10, "resid_q90": q90, "alpha": best_a,
        }
        if h == 1:
            wk = tw[te]; order = np.argsort(wk)
            by_week = {}
            for w, a, p in zip(wk, yt, pred):
                r = by_week.setdefault(w.isoformat(), [0.0, 0.0]); r[0] += a; r[1] += p
            backtest = [{"week": k, "actual": round(v[0], 1), "predicted": round(v[1], 1)} for k, v in sorted(by_week.items())]
            coefs = dict(zip(FEATURES, (float(c) for c in model.coef_)))
        r = report["horizons"][h]
        print(f"h={h}  test n={r['n_test']:,} alpha={best_a:<6} MAE ridge {r['ridge']['mae']:.2f} | naive {r['naive_last_week']['mae']:.2f} | "
              f"seasonal {r['seasonal_naive']['mae']:.2f} | mean4 {r['mean_last_4w']['mae']:.2f}   R2 {r['ridge']['r2']:.3f}   "
              f"event F1 {r['event_ridge']['f1']:.3f} (naive {r['event_naive']['f1']:.3f})  80% cover {r['interval_80_coverage']:.2f}")

    artifact = {
        "version": "malaria_ridge_v1", "trained_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
        "target": "weekly malaria cases per district, 1-4 weeks ahead (log1p scale, ridge regression)",
        "features": FEATURES, "scaler": {"mean": [float(x) for x in scaler_ref[0]], "scale": [float(x) for x in scaler_ref[1]]},
        "horizons": result["horizons"], "district_quantiles": qs, "district_event_threshold": thr,
        "data": {"districts": len(qs), "rows": int(len(panel)), "train_end": TRAIN_END.isoformat(),
                 "test_window": [TEST_START.isoformat(), str(panel.week_start_date.max().date())],
                 "source": "ml/data/malaria_weekly.csv.gz (NVBDCP-derived), districts matched to census list"},
        "metrics": report["horizons"], "coefficients_h1": coefs, "backtest_h1_national": backtest,
    }
    ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    ARTIFACT.write_text(json.dumps(artifact, separators=(",", ":")))
    print(f"\nwrote {ARTIFACT.relative_to(ROOT)}  ({ARTIFACT.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
