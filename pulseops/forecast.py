"""Small, dependency-free forecasting helpers (least-squares trend extrapolation)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

Point = Tuple[float, float]  # (unix timestamp, value)


@dataclass(frozen=True)
class Fit:
    t0: float
    slope: float  # value units per second
    intercept: float  # fitted value at t0
    r2: float  # goodness of fit, 0..1

    def predict(self, ts: float) -> float:
        return self.intercept + self.slope * (ts - self.t0)


@dataclass(frozen=True)
class Forecast:
    current: float  # trend-smoothed value at the latest sample
    slope_per_min: float
    r2: float
    eta_seconds: float  # time until the threshold is crossed (0 = already crossed)


def linear_fit(points: Sequence[Point]) -> Fit:
    """Ordinary least squares of value against time."""
    n = len(points)
    if n < 2:
        raise ValueError("need at least two points")
    t0 = points[0][0]
    xs = [p[0] - t0 for p in points]
    ys = [p[1] for p in points]
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        raise ValueError("timestamps must differ")
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 if ss_tot == 0 else max(0.0, 1.0 - ss_res / ss_tot)
    return Fit(t0=t0, slope=slope, intercept=intercept, r2=r2)


def bucketize(points: Sequence[Point], bucket_s: float) -> List[Point]:
    """Average points into fixed-width time buckets to damp noise."""
    if bucket_s <= 0:
        return list(points)
    out: List[Point] = []
    key: Optional[int] = None
    ts_acc: List[float] = []
    v_acc: List[float] = []
    for ts, v in points:
        k = int(ts // bucket_s)
        if key is not None and k != key:
            out.append((sum(ts_acc) / len(ts_acc), sum(v_acc) / len(v_acc)))
            ts_acc, v_acc = [], []
        key = k
        ts_acc.append(ts)
        v_acc.append(v)
    if ts_acc:
        out.append((sum(ts_acc) / len(ts_acc), sum(v_acc) / len(v_acc)))
    return out


def forecast_threshold(
    points: Sequence[Point],
    threshold: float,
    min_points: int = 6,
    min_r2: float = 0.6,
) -> Optional[Forecast]:
    """Project when an upward trend will cross ``threshold``.

    Returns None when there is too little data, the trend is flat/falling, or the
    fit is too noisy to trust (low R^2).
    """
    if len(points) < min_points:
        return None
    try:
        fit = linear_fit(points)
    except ValueError:
        return None
    if fit.slope <= 0 or fit.r2 < min_r2:
        return None
    current = fit.predict(points[-1][0])
    eta = 0.0 if current >= threshold else (threshold - current) / fit.slope
    return Forecast(current=current, slope_per_min=fit.slope * 60.0, r2=fit.r2, eta_seconds=eta)


def humanize_seconds(seconds: float) -> str:
    if seconds < 90:
        return f"{int(round(seconds))}s"
    if seconds < 90 * 60:
        return f"{int(round(seconds / 60))} min"
    if seconds < 36 * 3600:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} days"
