import time

import pytest

from pulseops.collectors.processes import AppTracker
from pulseops.predictors import DEFAULT_RULES, IncidentEngine


def rule(client, kind):
    return next(r for r in client.get("/api/rules").json() if r["kind"] == kind)


def test_rules_are_listed_with_defaults(viewer):
    rules = {r["kind"]: r for r in viewer.get("/api/rules").json()}
    cpu = rules["cpu_overload"]
    assert cpu["threshold"] == cpu["default_threshold"] == 90.0 and cpu["enabled"] and cpu["limits"] == [1.0, 100.0]
    assert cpu["horizon_s"] == 600.0
    assert rules["db_unreachable"]["limits"] is None and rules["db_unreachable"]["horizon_s"] is None
    assert rules["api_latency_spike"]["anomaly"] and rules["api_latency_spike"]["threshold"] is None
    assert rules["app_leak"]["threshold"] == pytest.approx(10.0) and rules["app_leak"]["unit"] == "% of RAM/h"


def test_only_admins_change_rules(viewer):
    assert viewer.put("/api/rules/cpu_overload", json={"threshold": 80}).status_code == 403
    assert viewer.delete("/api/rules/cpu_overload").status_code == 403


def test_change_limit_and_warning_time(admin):
    r = admin.put("/api/rules/cpu_overload", json={"threshold": 80, "horizon_minutes": 30})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["threshold"] == 80 and data["horizon_s"] == 1800 and data["default_threshold"] == 90
    assert data["changed_by"] == "root"
    # Only what was sent changes.
    data = admin.put("/api/rules/cpu_overload", json={"enabled": False}).json()
    assert data["threshold"] == 80 and data["enabled"] is False
    data = admin.delete("/api/rules/cpu_overload").json()
    assert data["threshold"] == 90 and data["horizon_s"] == 600 and data["enabled"] and data["changed_by"] is None


@pytest.mark.parametrize("kind, body, status", [
    ("cpu_overload", {"threshold": 0}, 400),
    ("cpu_overload", {"threshold": 101}, 400),
    ("api_latency_slo", {"threshold": 10}, 400),  # under 50 ms
    ("db_unreachable", {"threshold": 2}, 400),  # fixed limit
    ("db_unreachable", {"horizon_minutes": 30}, 400),  # doesn't warn ahead
    ("cpu_overload", {"horizon_minutes": 2}, 400),  # under 5 minutes
    ("cpu_overload", {"horizon_minutes": 99999}, 422),
    ("cpu_overload", {"role": "admin"}, 422),  # unknown field
    ("nope", {"threshold": 50}, 404),
    ("bad%0Akind", {"threshold": 50}, 422),
])
def test_bad_changes_are_refused(admin, kind, body, status):
    assert admin.put(f"/api/rules/{kind}", json=body).status_code == status


def test_nan_limit_is_refused(admin):
    r = admin.put("/api/rules/cpu_overload", content='{"threshold": NaN}', headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def cpu_at(store, now, value, minutes=3):
    for i in range(minutes * 12):
        store.insert_metrics(now - minutes * 60 + i * 5, {"cpu.percent": value})


def test_engine_uses_the_new_limit_and_keeps_it_after_a_restart(store):
    now = time.time()
    cpu_at(store, now, 85.0)
    engine = IncidentEngine(store, rules=DEFAULT_RULES[1:2])
    assert engine.run_once(now) == []  # default limit 90 %
    store.save_rule_setting("cpu_overload", 80.0, None, True, "root", now)
    restarted = IncidentEngine(store, rules=DEFAULT_RULES[1:2])
    assert restarted.run_once(now) == [("opened", "cpu_overload")]


def test_switched_off_rule_raises_nothing_and_its_incident_resolves(store):
    now = time.time()
    cpu_at(store, now, 97.0)
    engine = IncidentEngine(store, rules=DEFAULT_RULES[1:2], resolve_after_s=60)
    assert engine.run_once(now) == [("opened", "cpu_overload")]
    store.save_rule_setting("cpu_overload", None, None, False, "root", now)
    engine.reload_settings()
    assert engine.run_once(now + 30) == []  # quiet period first
    assert engine.run_once(now + 61) == [("resolved", "cpu_overload")]
    assert engine.run_once(now + 120) == []


def test_app_leak_threshold_and_switch(store):
    from test_attribution import NOW, leak_tracker  # 60 MB/min on 16 GB: ~22 % of RAM per hour

    tracker: AppTracker = leak_tracker()
    engine = IncidentEngine(store, rules=[], apps=lambda: tracker.latest)
    store.save_rule_setting("app_leak", 30.0, None, True, "root", NOW)
    engine.reload_settings()
    assert engine.run_once(NOW) == []  # needs 30 % per hour now
    store.save_rule_setting("app_leak", 20.0, None, False, "root", NOW)
    engine.reload_settings()
    assert engine.run_once(NOW) == []  # switched off
    store.delete_rule_setting("app_leak")
    engine.reload_settings()
    assert engine.run_once(NOW) == [("opened", "app_leak:leaky")]


def test_on_macos_memory_rule_is_the_pressure_rule(app, admin):
    now = time.time()
    app.state.store.insert_metrics(now, {"mem.pressure": 60.0, "mem.pressure_level": 1.0})
    memory = rule(admin, "memory_exhaustion")
    assert memory["metric"] == "mem.pressure" and memory["threshold"] == memory["default_threshold"] == 90.0
    assert admin.put("/api/rules/memory_exhaustion", json={"threshold": 85}).json()["threshold"] == 85
    pressure = next(r for r in app.state.engine.current_rules(now) if r.kind == "memory_exhaustion")
    assert pressure.metric == "mem.pressure" and pressure.threshold == 85
