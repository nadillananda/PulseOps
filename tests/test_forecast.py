import random

import pytest

from pulseops.forecast import bucketize, forecast_threshold, humanize_seconds, linear_fit


def line(slope, start=50.0, n=60, step=5.0, noise=0.0, seed=1):
    rng = random.Random(seed)
    return [(1000 + i * step, start + slope * i * step + rng.gauss(0, noise)) for i in range(n)]


def test_linear_fit_recovers_slope():
    fit = linear_fit(line(0.02))
    assert fit.slope == pytest.approx(0.02)
    assert fit.r2 == pytest.approx(1.0)


def test_eta_for_rising_series():
    pts = line(0.02, start=50, n=60)  # ends at 50 + 0.02*295 = 55.9
    fc = forecast_threshold(pts, 95)
    assert fc is not None
    assert fc.eta_seconds == pytest.approx((95 - 55.9) / 0.02, rel=1e-3)
    assert fc.slope_per_min == pytest.approx(1.2)


def test_already_over_threshold_is_zero_eta():
    fc = forecast_threshold(line(0.05, start=94, n=60), 95)
    assert fc is not None and fc.eta_seconds == 0.0


def test_flat_or_falling_series_has_no_forecast():
    assert forecast_threshold(line(0.0), 95) is None
    assert forecast_threshold(line(-0.02), 95) is None


def test_noisy_series_rejected_by_r2():
    assert forecast_threshold(line(0.0005, noise=8, seed=3), 95, min_r2=0.6) is None


def test_too_few_points():
    assert forecast_threshold(line(0.02, n=3), 95) is None


def test_bucketize_averages():
    pts = [(0, 1), (1, 3), (10, 5), (11, 7)]
    assert bucketize(pts, 10) == [(0.5, 2.0), (10.5, 6.0)]


def test_humanize():
    assert humanize_seconds(45) == "45s"
    assert humanize_seconds(600) == "10 min"
    assert humanize_seconds(7200) == "2.0 h"
