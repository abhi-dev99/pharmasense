import datetime as dt
import math

import pytest

from backend.forecasting import features
from backend.forecasting.model import forecast, load_artifact, percentile_rank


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


def test_forecast_matches_manual_ridge_computation():
    art = load_artifact()
    pts = _series(70)
    out = forecast(pts, 1)
    weekly, last = features.contiguous(pts)
    ell = features.log_series(weekly)
    x = features.features_at(ell, len(ell) - 1, 1, last + dt.timedelta(weeks=1))
    z = [(a - m) / s for a, m, s in zip(x, art["scaler"]["mean"], art["scaler"]["scale"])]
    h = art["horizons"]["1"]
    expected = math.expm1(h["intercept"] + sum(c * v for c, v in zip(h["coef"], z)))
    assert out["weeks"][0]["predicted"] == pytest.approx(max(expected, 0), rel=1e-9)
    assert out["weeks"][0]["lower"] <= out["weeks"][0]["predicted"] <= out["weeks"][0]["upper"]


def test_forecast_refuses_instead_of_guessing():
    assert forecast([], 2) is None
    assert forecast(_series(20), 2) is None


def test_forecast_tracks_a_flat_series():
    out = forecast(_series(80, f=lambda i: 50), 4)
    assert all(35 < w["predicted"] < 65 for w in out["weeks"])


def test_percentile_rank_monotone_and_bounded():
    q = {"10": 2, "25": 5, "50": 10, "75": 20, "90": 40, "95": 60}
    vals = [percentile_rank(v, q) for v in (0, 1, 5, 10, 25, 40, 100)]
    assert vals == sorted(vals) and 0 <= vals[0] and vals[-1] <= 1
    assert percentile_rank(40, q) == pytest.approx(0.90)


def test_artifact_beats_persistence_at_long_horizon():
    """Guards against shipping a model that is worse than 'same as last week' (the honest baseline)."""
    m = load_artifact()["metrics"]
    for h in ("2", "3", "4"):
        assert m[h]["ridge"]["mae"] < m[h]["naive_last_week"]["mae"]
    assert 0.7 <= m["4"]["interval_80_coverage"] <= 0.9                          # intervals are calibrated, not decorative
