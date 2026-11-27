import datetime as dt
import math

import pytest

from backend.forecasting import features
from backend.forecasting.model import forecast, load_artifact, percentile_rank, predict_gbm


def _series(n, start=dt.date(2023, 1, 2), f=lambda i: 10 + (i % 7)):
    return [(start + dt.timedelta(weeks=i), f(i)) for i in range(n)]


def test_features_none_when_history_thin_or_gappy():
    ell = features.log_series([5.0] * 60)
    assert features.features_at(ell, 59, 1, dt.date(2025, 1, 6)) is not None
    assert features.features_at(ell, 30, 1, dt.date(2025, 1, 6)) is None          # < 52 weeks of history
    gappy = features.log_series([5.0] * 59 + [None])
    assert features.features_at(gappy, 59, 1, dt.date(2025, 1, 6)) is None         # latest week missing -> refuse


def test_contiguous_fills_gaps_with_none():
    rows = [(dt.date(2024, 1, 1), 1), (dt.date(2024, 1, 22), 4)]
    weekly, last = features.contiguous(rows)
    assert weekly == [1, None, None, 4] and last == dt.date(2024, 1, 22)


def test_pure_python_trees_reproduce_scikit_learn_exactly():
    """The artifact carries reference vectors scored by scikit-learn at training time; our JSON-tree evaluator must match them."""
    art = load_artifact()
    assert len(art["parity"]) >= 16
    for ref in art["parity"]:
        got = predict_gbm(art["horizons"][str(ref["h"])], ref["x"])
        assert got == pytest.approx(ref["y_log"], abs=1e-9)


def test_forecast_composes_features_trees_and_interval():
    art = load_artifact()
    pts = _series(70)
    out = forecast(pts, 1)
    weekly, last = features.contiguous(pts)
    ell = features.log_series(weekly)
    x = features.features_at(ell, len(ell) - 1, 1, last + dt.timedelta(weeks=1))
    h = art["horizons"]["1"]
    yhat = predict_gbm(h, x)
    assert out["weeks"][0]["predicted"] == pytest.approx(max(math.expm1(yhat), 0), rel=1e-9)
    assert out["weeks"][0]["lower"] == pytest.approx(max(math.expm1(yhat + h["resid_q10"]), 0), rel=1e-9)
    assert out["weeks"][0]["lower"] <= out["weeks"][0]["predicted"] <= out["weeks"][0]["upper"]


def test_forecast_refuses_instead_of_guessing():
    assert forecast([], 2) is None
    assert forecast(_series(20), 2) is None


def test_forecast_is_monotone_in_level_and_reacts_to_a_surge():
    """Properties a sound forecaster must have (a perfectly flat series is NOT realistic, so we don't pin its exact value)."""
    levels = [forecast(_series(80, f=lambda i, v=v: v), 2)["weeks"][0]["predicted"] for v in (2, 20, 100, 400)]
    assert levels == sorted(levels) and levels[0] < levels[-1] / 20                   # bigger history -> bigger forecast
    quiet = forecast(_series(80, f=lambda i: 10), 3)["weeks"]
    surge = forecast(_series(74, f=lambda i: 10) + [(dt.date(2023, 1, 2) + dt.timedelta(weeks=74 + i), v) for i, v in enumerate([15, 25, 40, 55, 70, 80])], 3)["weeks"]
    assert all(s["predicted"] > 3 * q["predicted"] for s, q in zip(surge, quiet))      # a visible outbreak must raise the forecast
    zero = forecast(_series(80, f=lambda i: 0), 4)["weeks"]
    assert all(0 <= w["predicted"] < 1.5 and w["lower"] <= w["predicted"] <= w["upper"] for w in zero)


def test_percentile_rank_monotone_and_bounded():
    q = {"10": 2, "25": 5, "50": 10, "75": 20, "90": 40, "95": 60}
    vals = [percentile_rank(v, q) for v in (0, 1, 5, 10, 25, 40, 100)]
    assert vals == sorted(vals) and 0 <= vals[0] and vals[-1] <= 1
    assert percentile_rank(40, q) == pytest.approx(0.90)


def test_served_model_beats_every_baseline_on_held_out_weeks():
    """Guards against shipping a model that is no better than 'same as last week' or the linear baseline."""
    m = load_artifact()["metrics"]
    for h in ("1", "2", "3", "4"):
        assert m[h]["served"]["mae"] < m[h]["naive_last_week"]["mae"]
        assert m[h]["served"]["mae"] < m[h]["ridge"]["mae"]                      # the extra complexity must earn its place
        assert m[h]["served"]["mae"] < m[h]["seasonal_naive"]["mae"] and m[h]["served"]["mae"] < m[h]["mean_last_4w"]["mae"]
        assert 0.7 <= m[h]["interval_80_coverage"] <= 0.9                        # intervals are calibrated, not decorative
