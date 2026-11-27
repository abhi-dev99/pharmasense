"""
Feature engineering for the malaria weekly forecaster (pure Python - used by BOTH training and serving).

One implementation means training/serving skew is impossible by construction. All case counts are
transformed with log1p first (cases are heavy-tailed: median 4, p99 381, max 3,537 per district-week).

A series is a list indexed by consecutive weeks, oldest -> newest, with ``None`` for weeks that were
never reported. ``t`` is the index of the latest observed week; we predict the week ``t + h``.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Sequence

FEATURES = ["lag0", "lag1", "lag2", "lag3", "roll4", "roll12", "roll52", "seas_lag", "sin_woy", "cos_woy", "trend"]
HORIZONS = (1, 2, 3, 4)
MIN_HISTORY = 52


def log_series(weekly: Sequence[float | None]) -> list[float | None]:
    return [None if v is None else math.log1p(max(float(v), 0.0)) for v in weekly]


def _mean(vals: Sequence[float | None], min_n: int) -> float | None:
    xs = [x for x in vals if x is not None]
    return sum(xs) / len(xs) if len(xs) >= min_n else None


def features_at(ell: Sequence[float | None], t: int, h: int, target_week: dt.date) -> list[float] | None:
    """Feature vector for predicting week t+h from the log-series ``ell``; None if history is insufficient."""
    if t < MIN_HISTORY - 1:
        return None
    lags = [ell[t - k] for k in range(4)]
    if any(v is None for v in lags):
        return None
    roll4 = _mean(ell[t - 3 : t + 1], 3)
    roll12 = _mean(ell[t - 11 : t + 1], 8)
    roll52 = _mean(ell[t - 51 : t + 1], 30)
    seas_idx = t + h - 52                      # same calendar week last year (always <= t, so it is known)
    seas = ell[seas_idx] if 0 <= seas_idx <= t else None
    if roll4 is None or roll12 is None or roll52 is None or seas is None:
        return None
    woy = target_week.isocalendar()[1]
    ang = 2.0 * math.pi * woy / 52.0
    return [*lags, roll4, roll12, roll52, seas, math.sin(ang), math.cos(ang), roll4 - roll12]


def contiguous(rows: Sequence[tuple[dt.date, float]]) -> tuple[list[float | None], dt.date]:
    """(week_start, cases) pairs in any order -> contiguous weekly list (None for gaps) and the last week."""
    pts = sorted(rows)
    if not pts:
        return [], dt.date.min
    first, last = pts[0][0], pts[-1][0]
    n = (last - first).days // 7 + 1
    out: list[float | None] = [None] * n
    for d, v in pts:
        out[(d - first).days // 7] = v
    return out, last
