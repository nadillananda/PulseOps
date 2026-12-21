import random

import pytest

from pulseops.predictors import DEFAULT_RULES, IncidentEngine, evaluate, evaluate_anomaly
from pulseops.db import Database
from pulseops.store import Store

MEM = next(r for r in DEFAULT_RULES if r.kind == "memory_exhaustion")
NOW = 100_000.0


def fill(store, metric, fn, seconds=900, step=5.0, now=NOW):
    rows = []
    t = now - seconds
    while t <= now:
        rows.append((t, metric, fn(t)))
        t += step
    store.insert_many(rows)


@pytest.fixture
def store():
    db = Database()
    yield Store(db)
    db.close()


def test_leak_opens_warning_incident(store):
    rng = random.Random(0)
    fill(store, "mem.percent", lambda t: 60 + 0.02 * (t - (NOW - 900)) + rng.gauss(0, 0.2))
    engine = IncidentEngine(store, resolve_after_s=0)
    assert engine.run_once(NOW) == [("opened", "memory_exhaustion")]
    inc = store.open_incident("memory_exhaustion")
    assert inc["severity"] in ("warning", "critical")
    assert 0 < inc["eta_seconds"] <= MEM.horizon_s
    # second run updates the same incident instead of duplicating it
    assert engine.run_once(NOW + 5) == [("updated", "memory_exhaustion")]
    assert store.incidents()[1] == 1


def test_already_breached_is_critical(store):
    fill(store, "mem.percent", lambda t: 97.0)
    finding = evaluate(MEM, store.series("mem.percent", NOW - 900, NOW), NOW)
    assert finding.severity == "critical" and finding.eta_seconds == 0.0


def test_stable_memory_raises_nothing(store):
    rng = random.Random(1)
    fill(store, "mem.percent", lambda t: 62 + rng.gauss(0, 0.3))
    assert IncidentEngine(store).run_once(NOW) == []
    assert store.incidents() == ([], 0)


def test_stale_data_is_ignored(store):
    fill(store, "mem.percent", lambda t: 97.0, now=NOW - 3600)
    assert IncidentEngine(store).run_once(NOW) == []


def test_incident_resolves_after_quiet_period(store):
    fill(store, "mem.percent", lambda t: 97.0)
    engine = IncidentEngine(store, resolve_after_s=60)
    engine.run_once(NOW)
    later = NOW + 600  # memory recovered; fresh flat samples
    fill(store, "mem.percent", lambda t: 55.0, seconds=900, now=later)
    assert engine.run_once(later) == [("resolved", "memory_exhaustion")]
    assert store.open_incident("memory_exhaustion") is None


# ------------------------------------------------------------------ anomaly (latency spike)
SPIKE = next(r for r in DEFAULT_RULES if r.kind == "api_latency_spike")


def latency(spike_factor=1.0, spike_s=60, seed=2):
    rng = random.Random(seed)
    return lambda t: (140 * (spike_factor if t > NOW - spike_s else 1.0)) + rng.gauss(0, 8)


def test_latency_spike_detected(store):
    fill(store, "api.latency_p95_ms", latency(spike_factor=5), seconds=1500)
    finding = evaluate_anomaly(SPIKE, store.series("api.latency_p95_ms", NOW - SPIKE.window_s, NOW), NOW)
    assert finding is not None
    assert finding.severity == "critical" and finding.eta_seconds is None
    assert "usual 14" in finding.message  # baseline ~140ms


def test_moderate_spike_is_warning(store):
    fill(store, "api.latency_p95_ms", latency(spike_factor=2.5), seconds=1500)
    finding = evaluate_anomaly(SPIKE, store.series("api.latency_p95_ms", NOW - SPIKE.window_s, NOW), NOW)
    assert finding.severity == "warning"


def test_normal_jitter_is_not_a_spike(store):
    fill(store, "api.latency_p95_ms", latency(spike_factor=1.0), seconds=1500)
    assert evaluate_anomaly(SPIKE, store.series("api.latency_p95_ms", NOW - SPIKE.window_s, NOW), NOW) is None


def test_small_absolute_change_is_ignored():
    # 2ms -> 5ms is 2.5x but only 3ms: below min_delta, not worth a page
    pts = [(NOW - 1500 + i * 5, 2.0) for i in range(280)] + [(NOW - 60 + i * 5, 5.0) for i in range(13)]
    assert evaluate_anomaly(SPIKE, pts, NOW) is None


def test_too_little_baseline_means_no_verdict():
    pts = [(NOW - 100 + i * 5, 140.0) for i in range(10)] + [(NOW - 20 + i * 5, 900.0) for i in range(5)]
    assert evaluate_anomaly(SPIKE, pts, NOW) is None


def test_spike_opens_then_resolves_incident(store):
    fill(store, "api.latency_p95_ms", latency(spike_factor=5), seconds=1500)
    engine = IncidentEngine(store, rules=[SPIKE], resolve_after_s=30)
    assert engine.run_once(NOW) == [("opened", "api_latency_spike")]
    later = NOW + 300
    fill(store, "api.latency_p95_ms", lambda t: 140.0, seconds=300, now=later)
    assert engine.run_once(later) == [("resolved", "api_latency_spike")]


# ------------------------------------------------------------------ macOS memory pressure
from pulseops.predictors import MEMORY_PRESSURE, evaluate_pressure  # noqa: E402


def pressure(store, fn, level, seconds=900, now=NOW):
    fill(store, "mem.pressure", fn, seconds=seconds, now=now)
    fill(store, "mem.pressure_level", level, seconds=seconds, now=now)


def pressure_finding(store, now=NOW):
    since = now - MEMORY_PRESSURE.window_s
    return evaluate_pressure(MEMORY_PRESSURE, store.series("mem.pressure", since, now),
                             store.series("mem.pressure_level", since, now), now)


def test_critical_pressure_is_a_critical_incident(store):
    pressure(store, lambda t: 88.0, lambda t: 4.0)
    finding = pressure_finding(store)
    assert finding.severity == "critical" and finding.eta_seconds == 0.0
    assert "critical memory pressure" in finding.message and "12% of memory is free" in finding.message


def test_falling_free_memory_under_warning_is_predicted(store):
    # 58 % free -> 37 % free over 15 min while macOS says "warning": ~10 % free in ~19 min.
    pressure(store, lambda t: 42 + 0.0233 * (t - (NOW - 900)), lambda t: 2.0)
    finding = pressure_finding(store)
    assert finding is not None and 15 * 60 < finding.eta_seconds < 25 * 60
    assert "under memory pressure" in finding.message


def test_yellow_pressure_alone_is_not_an_incident(store):
    rng = random.Random(4)
    pressure(store, lambda t: 62 + rng.gauss(0, 0.5), lambda t: 2.0)  # warning but steady
    assert pressure_finding(store) is None


def test_rising_pressure_while_normal_is_not_an_incident(store):
    pressure(store, lambda t: 30 + 0.05 * (t - (NOW - 900)), lambda t: 1.0)
    assert pressure_finding(store) is None


def test_stale_pressure_is_ignored(store):
    pressure(store, lambda t: 95.0, lambda t: 4.0, now=NOW - 3600)
    assert pressure_finding(store) is None


def test_engine_uses_pressure_on_macos_and_used_percent_elsewhere(store):
    fill(store, "mem.percent", lambda t: 97.0)  # macOS always looks this full; not exhaustion there
    pressure(store, lambda t: 55.0, lambda t: 1.0)
    assert IncidentEngine(store).run_once(NOW) == []

    other = Store(Database())
    fill(other, "mem.percent", lambda t: 97.0)  # no pressure data (Linux, demo): used % decides
    assert IncidentEngine(other).run_once(NOW) == [("opened", "memory_exhaustion")]
