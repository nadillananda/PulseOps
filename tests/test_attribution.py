import time

import pytest

from pulseops.attribution import Attributor, Cause, cpu_causes, db_causes, is_clear, memory_causes, share_of_rise
from pulseops.collectors.processes import AppTracker, Proc, Scan
from pulseops.collectors.simulated import SimulatedProcessSampler, SimulatedSampler
from pulseops.db import Database
from pulseops.predictors import DEFAULT_RULES, IncidentEngine
from pulseops.store import Store

NOW = 100_000.0


@pytest.fixture
def store():
    db = Database()
    yield Store(db)
    db.close()


def test_share_is_part_of_the_total_rise():
    causes = share_of_rise({"leaky": 300, "chrome": 2300}, {"leaky": 1400, "chrome": 2350}, 1250, "memory")
    assert causes[0] == Cause("leaky", "memory", 1100, pytest.approx(0.88))
    assert [c.app for c in causes] == ["leaky", None, "chrome"]  # System & other is 1250 - 1150 = 100
    assert causes[1].increase == pytest.approx(100) and is_clear(causes)


def test_apps_that_shrank_count_as_zero():
    causes = share_of_rise({"a": 1000, "b": 500}, {"a": 400, "b": 900}, 400, "memory")
    assert [c.app for c in causes] == ["b"]


def test_new_and_exited_apps():
    causes = share_of_rise({"gone": 800}, {"new": 600}, 600, "memory")
    assert causes == [Cause("new", "memory", 600, 1.0)]


def test_cause_unclear_when_apps_explain_under_half():
    causes = share_of_rise({"a": 100, "b": 100}, {"a": 200, "b": 150}, 1000, "memory")
    assert causes[0].app is None and causes[0].share == pytest.approx(0.85)
    assert not is_clear(causes)


def test_shared_memory_overcount_is_capped():
    causes = share_of_rise({"a": 0, "b": 0}, {"a": 900, "b": 900}, 1000, "memory")
    assert [c.share for c in causes] == [0.5, 0.5] and all(c.app for c in causes)


def test_overcount_keeps_the_biggest_grower_first():
    # Seen on a real 8 GB Mac: a 2 GB leak while used memory rose ~300 MB (macOS compressed the rest).
    causes = share_of_rise({"leak": 0, "tsc": 400, "chrome": 3000}, {"leak": 2060, "tsc": 900, "chrome": 3400}, 300,
                           "memory")
    assert [c.app for c in causes] == ["leak", "tsc", "chrome"]
    assert causes[0].share == pytest.approx(2060 / 2960) and sum(c.share for c in causes) == pytest.approx(1.0)


def test_no_rise_means_no_causes():
    assert share_of_rise({"a": 1}, {"a": 5}, 0, "memory") == []


def test_only_top_five_apps_plus_other():
    current = {f"app{i}": 100.0 for i in range(10)}
    causes = share_of_rise({}, current, 2000, "memory")
    assert len([c for c in causes if c.app]) == 5
    assert next(c for c in causes if c.app is None).share == pytest.approx(0.5)


def scan(ts, used, apps, cpu=50.0):
    procs = [Proc(i, app, app, rss, app_cpu, 0.0, "me") for i, (app, rss, app_cpu) in enumerate(apps)]
    return Scan(ts, 16000.0, used, cpu, procs, 0)


def test_memory_causes_from_tracker_history():
    tracker = AppTracker()
    for i in range(121):  # 30 minutes: "leaky" adds 20 MB a step, the machine 25
        tracker.add(scan(NOW - 1800 + i * 15, 6000 + 25 * i, [("leaky", 300 + 20 * i, 1), ("chrome", 2300, 5)]))
    causes = memory_causes(*tracker.window(NOW - 1800))
    assert causes[0].app == "leaky" and causes[0].share == pytest.approx(0.8)


def test_cpu_causes_average_over_window():
    tracker = AppTracker()
    for i in range(20):
        tracker.add(scan(NOW - 300 + i * 15, 6000, [("busy", 100, 60.0), ("idle", 100, 0.0)], cpu=80.0))
    causes = cpu_causes(*tracker.window(NOW - 300))
    assert causes[0] == Cause("busy", "cpu", pytest.approx(60.0), pytest.approx(0.75))
    assert causes[1].app is None and causes[1].share == pytest.approx(0.25)


def test_db_causes_by_client_group():
    conns = [(NOW - 1800, 40.0), (NOW, 90.0)]
    series = {
        "db.clients:checkout-api - app@10.0.0.5": [(NOW - 1800, 16.0), (NOW, 60.0)],
        "db.clients:worker - app@10.0.0.6": [(NOW - 1800, 20.0), (NOW, 22.0)],
        "db.clients:batch - etl@10.0.0.7": [(NOW - 600, 4.0)],  # left the top 20 long ago: counts as gone
    }
    causes = db_causes(series, conns)
    assert causes[0].app == "checkout-api - app@10.0.0.5" and causes[0].share == pytest.approx(0.88)


# ------------------------------------------------------------------ incidents get causes

def leak_engine(store, tracker):
    rule = next(r for r in DEFAULT_RULES if r.kind == "memory_exhaustion")
    return IncidentEngine(store, rules=[rule], resolve_after_s=60, attribute=Attributor(store, tracker))


def test_simulated_leak_is_named_as_the_cause(store):
    """Acceptance 1: in demo mode the leaking app is the likely cause with at least 80 % and Growing."""
    now = time.time()
    system = SimulatedSampler(anchor=now - 900)
    system.backfill(store, 900, 5, now=now)
    tracker = AppTracker()
    SimulatedProcessSampler(system).backfill(store, tracker, 900, 15, now=now)

    engine = leak_engine(store, tracker)
    assert engine.run_once(now) == [("opened", "memory_exhaustion")]
    incident = store.incidents(status="open")[0][0]
    top = incident["causes"][0]
    assert top["app"] == "node api-server.js" and top["share"] >= 0.8 and top["metric"] == "memory"
    assert 8 * 60 <= incident["eta_seconds"] <= 12 * 60  # success measure: ~10 minutes of warning
    assert next(s for s in tracker.latest.apps if s.app == "node api-server.js").growing


def test_resolved_incident_keeps_its_cause_after_the_process_exits(store):
    """Acceptance 4: once the culprit exits, later looks are unclear; the saved answer stays."""
    tracker = AppTracker()
    for i in range(61):
        t = NOW - 900 + i * 15
        tracker.add(scan(t, 8000 + 40 * i, [("leaky", 300 + 36 * i, 1), ("chrome", 2300, 5)]))
        store.insert_metrics(t, {"mem.percent": 50 + 0.4 * i})
    engine = leak_engine(store, tracker)
    assert engine.run_once(NOW) == [("opened", "memory_exhaustion")]
    incident_id = store.incidents()[0][0]["id"]
    assert store.incident_causes(incident_id)[0]["app"] == "leaky"

    # The leaky process is stopped; memory is still high for a moment and the rule still fires.
    later = NOW + 15
    tracker.add(scan(later, 10300, [("chrome", 2300, 5)]))
    store.insert_metrics(later, {"mem.percent": 74.0})
    assert engine.run_once(later) == [("updated", "memory_exhaustion")]
    assert store.incident_causes(incident_id)[0]["app"] == "leaky"

    store.insert_metrics(NOW + 1000, {"mem.percent": 40.0})
    for t in range(1, 60):
        store.insert_metrics(NOW + 1000 + t * 5, {"mem.percent": 40.0})
    assert engine.run_once(NOW + 1300) == [("resolved", "memory_exhaustion")]
    resolved = store.incident(incident_id)
    assert resolved["resolved_ts"] and resolved["causes"][0]["app"] == "leaky"


def test_attribution_failure_does_not_break_incidents(store):
    def broken(kind, now):
        raise RuntimeError("boom")

    for i in range(181):
        store.insert_metrics(NOW - 900 + i * 5, {"mem.percent": 97.0})
    engine = IncidentEngine(store, rules=DEFAULT_RULES[:1], attribute=broken)
    assert engine.run_once(NOW) == [("opened", "memory_exhaustion")]
    assert store.incidents()[0][0]["causes"] == []


# ------------------------------------------------------------------ A16: app leak far from the limit

def leak_tracker(rate_mb_per_step=15.0, used=6000.0, steps=61, end=NOW):
    """'leaky' climbs `rate_mb_per_step` every 15 s; total memory moves with it."""
    tracker = AppTracker()
    for i in range(steps):
        t = end - (steps - 1 - i) * 15
        tracker.add(scan(t, used + rate_mb_per_step * i, [("leaky", 300 + rate_mb_per_step * i, 1), ("chrome", 2300, 5)]))
    return tracker


def app_engine(store, tracker):
    return IncidentEngine(store, rules=[], resolve_after_s=60, apps=lambda: tracker.latest)


def test_fast_leak_far_from_limit_opens_app_leak_incident(store):
    tracker = leak_tracker()  # 60 MB/min = 3.6 GB/h, over 10 % of 16 GB per hour; memory at ~43 %
    assert app_engine(store, tracker).run_once(NOW) == [("opened", "app_leak:leaky")]
    incident = store.open_incident("app_leak:leaky")
    assert incident["title"] == "Memory leak in leaky" and incident["severity"] == "warning"
    assert "growing 60 MB/min" in incident["message"] and "memory reaches 95%" in incident["message"]
    expected_eta = (0.95 * 16000 - (6000 + 15 * 60)) / 1.0  # MB left / MB per second
    assert incident["eta_seconds"] == pytest.approx(expected_eta, rel=0.02)


def test_app_leak_incident_names_the_app_as_likely_cause(store):
    tracker = leak_tracker()
    engine = IncidentEngine(store, rules=[], apps=lambda: tracker.latest, attribute=Attributor(store, tracker))
    engine.run_once(NOW)
    causes = store.incident_causes(store.open_incident("app_leak:leaky")["id"])
    top = next(c for c in causes if c["app"])
    assert top["app"] == "leaky" and top["metric"] == "memory" and top["share"] > 0.9


def test_app_leak_names_its_own_app_first_even_if_another_grew_more(store):
    # Seen on a real Mac: a VM grew faster than the leak the incident was about.
    tracker = AppTracker()
    for i in range(61):
        tracker.add(scan(NOW - (60 - i) * 15, 6000 + 25 * i, [("leaky", 300 + 10 * i, 1), ("vm", 2000 + 15 * i, 5)]))
    causes = Attributor(store, tracker)("app_leak:leaky", NOW)
    assert causes[0].app == "leaky" and causes[1].app == "vm" and causes[1].share > causes[0].share


def test_slow_growth_is_no_app_leak(store):
    tracker = leak_tracker(rate_mb_per_step=2.0)  # 8 MB/min: Growing, but only 3 % of RAM per hour
    assert next(s for s in tracker.latest.apps if s.app == "leaky").growing
    assert app_engine(store, tracker).run_once(NOW) == []


def test_no_app_leak_while_memory_exhaustion_is_open(store):
    store.create_incident("memory_exhaustion", "system", "warning", "Memory exhaustion", "x", 600, 80, now=NOW)
    assert app_engine(store, leak_tracker()).run_once(NOW) == []


def test_app_leak_resolves_when_the_app_stops_growing(store):
    tracker = leak_tracker()
    engine = app_engine(store, tracker)
    engine.run_once(NOW)
    for i in range(1, 70):  # flat for the next ~17 minutes
        tracker.add(scan(NOW + i * 15, 6900, [("leaky", 1200, 1), ("chrome", 2300, 5)]))
    later = NOW + 69 * 15
    assert engine.run_once(later) == [("resolved", "app_leak:leaky")]
    assert store.incidents(status="resolved")[0][0]["title"] == "Memory leak in leaky"


def test_stale_app_data_raises_nothing(store):
    assert app_engine(store, leak_tracker(end=NOW - 3600)).run_once(NOW) == []


def test_rise_is_measured_from_the_lowest_point():
    # The window starts inside an earlier surge (90), drops to 40, then rises to 92 again.
    conns = [(NOW - 1800, 90.0), (NOW - 900, 40.0), (NOW, 92.0)]
    series = {
        "db.clients:checkout-api - app@10.0.0.5": [(NOW - 1800, 66.0), (NOW - 900, 16.0), (NOW, 66.0)],
        "db.clients:worker - app@10.0.0.6": [(NOW - 1800, 20.0), (NOW - 900, 20.0), (NOW, 22.0)],
    }
    causes = db_causes(series, conns)
    assert causes[0].app == "checkout-api - app@10.0.0.5" and causes[0].increase == 50
    assert causes[0].share == pytest.approx(50 / 52)


def test_cause_of_the_peak_is_kept_while_the_surge_is_released(store):
    answers = iter([
        [Cause("checkout-api", "connections", 57, 0.88), Cause(None, "connections", 8, 0.12)],
        [Cause("order-worker", "connections", 5, 0.42), Cause(None, "connections", 4, 0.33)],  # mostly gone
        [Cause("batch", "connections", 120, 0.9), Cause(None, "connections", 13, 0.1)],  # a bigger, new rise
    ])
    for i in range(13):
        store.insert_metrics(NOW - 60 + i * 5, {"db.connections_percent": 97.0})
    rule = next(r for r in DEFAULT_RULES if r.kind == "db_connections")
    engine = IncidentEngine(store, rules=[rule], attribute=lambda kind, now: next(answers))
    engine.run_once(NOW)
    incident_id = store.open_incident("db_connections")["id"]
    engine.run_once(NOW + 1)
    assert store.incident_causes(incident_id)[0]["app"] == "checkout-api"
    engine.run_once(NOW + 2)
    assert store.incident_causes(incident_id)[0]["app"] == "batch"
