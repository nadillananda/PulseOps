import http.server
import threading
import time

import pytest

from pulseops.collectors.http_check import HttpCheckSampler, parse_checks, probe
from pulseops.collectors.redis_server import RedisSampler
from pulseops.config import Settings
from pulseops.predictors import IncidentEngine, http_rules
from pulseops.web import create_app

# Health checks: configuration


def test_parse_checks_names_and_defaults():
    checks = parse_checks(" shop=https://shop.example.com/health , http://localhost:3000/healthz ,")
    assert [(c.name, c.url) for c in checks] == [("shop", "https://shop.example.com/health"),
                                                 ("localhost", "http://localhost:3000/healthz")]
    assert parse_checks("") == ()


@pytest.mark.parametrize("spec", [
    "ftp://example.com", "shop=example.com", "a=https://user:secret@example.com/",
    "x=https://a.example.com,x=https://b.example.com", "bad/name=https://example.com",
    ",".join(f"c{i}=https://example.com/{i}" for i in range(21)),
])
def test_bad_checks_are_refused(spec):
    with pytest.raises(ValueError):
        parse_checks(spec)


def test_settings_validate_checks():
    with pytest.raises(ValueError):
        Settings(http_checks="nope").validate()
    with pytest.raises(ValueError):
        Settings(http_check_interval=1).validate()


# Health checks: probing a real local server


@pytest.fixture
def web():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                time.sleep(0.3)
            code = 503 if self.path == "/broken" else 200
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_probe_up_error_and_no_answer(web):
    assert probe(web + "/", 2)[0] == 200
    assert probe(web + "/broken", 2)[0] == 503
    status, took = probe("http://127.0.0.1:9/", 1)  # nothing listens on the discard port
    assert status is None and took < 1.5


def test_sampler_values_per_check(web):
    checks = parse_checks(f"ok={web}/,slow={web}/slow,broken={web}/broken,gone=http://127.0.0.1:9/")
    values = HttpCheckSampler(checks, timeout_s=2).sample()
    assert values["http.up:ok"] == 1.0 and values["http.down:ok"] == 0.0 and values["http.status:ok"] == 200
    assert values["http.latency_ms:slow"] >= 300
    assert values["http.up:broken"] == 0.0 and values["http.status:broken"] == 503
    assert values["http.down:gone"] == 1.0 and "http.status:gone" not in values and "http.latency_ms:gone" not in values


def test_down_counts_failures_in_a_row(web):
    calls = iter([None, None, 200, None])
    sampler = HttpCheckSampler(parse_checks(f"x={web}/"), probe=lambda url, timeout: (next(calls), 0.01))
    assert [sampler.sample()["http.down:x"] for _ in range(4)] == [1.0, 2.0, 0.0, 1.0]


def test_checks_run_in_parallel(web):
    checks = parse_checks(",".join(f"s{i}={web}/slow" for i in range(4)))
    start = time.monotonic()
    HttpCheckSampler(checks, timeout_s=2).sample()
    assert time.monotonic() - start < 1.0  # four 0.3 s checks, not 1.2 s in a row


# Health checks: incidents


def test_down_for_a_minute_is_an_incident(store):
    checks = parse_checks("pay=https://pay.example.com/health")
    engine = IncidentEngine(store, rules=http_rules(checks, slow_ms=1000))
    now = time.time()
    store.insert_metrics(now - 60, {"http.down:pay": 0.0, "http.latency_ms:pay": 80.0})
    store.insert_metrics(now - 30, {"http.down:pay": 1.0})
    assert engine.run_once(now - 29) == []  # one failed check is not an outage yet
    store.insert_metrics(now, {"http.down:pay": 2.0})
    assert engine.run_once(now) == [("opened", "http_down:pay")]
    incident = store.open_incident("http_down:pay")
    assert incident["title"] == "pay is down" and incident["source"] == "services"
    assert incident["message"] == "pay is down: 2 checks in a row got no answer or an error status."


def test_slow_for_two_minutes_is_an_incident(store):
    engine = IncidentEngine(store, rules=http_rules(parse_checks("pay=https://pay.example.com/"), slow_ms=1000))
    now = time.time()
    for i in range(5):
        store.insert_metrics(now - 120 + i * 30, {"http.latency_ms:pay": 1500.0, "http.down:pay": 0.0})
    assert ("opened", "http_slow:pay") in engine.run_once(now)


# Redis


class FakeRedis:
    def __init__(self, info):
        self._info = info

    def info(self):
        if isinstance(self._info, Exception):
            raise self._info
        return self._info


INFO = {"connected_clients": 45, "blocked_clients": 1, "maxclients": 100, "used_memory": 900 * 1024 * 1024,
        "maxmemory": 1024 * 1024 * 1024, "instantaneous_ops_per_sec": 1200, "evicted_keys": 10}


def test_redis_values():
    sampler = RedisSampler("redis://mon:secret@localhost:6379/0", connect=lambda: FakeRedis(dict(INFO)))
    values = sampler.sample(ts=100.0)
    assert values["redis.up"] == 1.0 and values["redis.unreachable"] == 0.0
    assert values["redis.clients_percent"] == 45.0
    assert values["redis.memory_percent"] == pytest.approx(87.89, rel=1e-3)
    assert "redis.evicted_per_s" not in values  # needs two samples
    sampler._client = FakeRedis({**INFO, "evicted_keys": 70})
    assert sampler.sample(ts=110.0)["redis.evicted_per_s"] == 6.0
    assert sampler.safe_url == "redis://mon:***@localhost:6379/0"


def test_redis_without_maxmemory_has_no_percentage():
    values = RedisSampler("redis://localhost", connect=lambda: FakeRedis({**INFO, "maxmemory": 0})).sample()
    assert "redis.memory_percent" not in values and "redis.maxmemory_mb" not in values


def test_redis_outage_is_reported_and_logged_once(caplog):
    sampler = RedisSampler("redis://mon:secret@localhost", connect=lambda: FakeRedis(ConnectionError("refused")))
    for _ in range(3):
        assert sampler.sample() == {"redis.up": 0.0, "redis.unreachable": 1.0}
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "secret" not in warnings[0].getMessage()


def test_redis_url_must_be_redis():
    with pytest.raises(ValueError):
        RedisSampler("http://localhost", connect=lambda: None)


# The Services API


def test_services_endpoint(viewer, anon):
    assert anon.get("/api/services").status_code == 401
    assert viewer.get("/api/services").json()["checks"] == []


def test_services_endpoint_lists_checks():
    from fastapi.testclient import TestClient

    from conftest import ADMIN_PW

    app = create_app(Settings(data_file=":memory:", http_checks="shop=https://shop.example.com/h"), background=False)
    app.state.accounts.create_user("root", ADMIN_PW, "admin")
    client = TestClient(app)
    token = client.post("/api/auth/login", json={"username": "root", "password": ADMIN_PW}).json()["csrf_token"]
    client.headers["X-CSRF-Token"] = token
    data = client.get("/api/services").json()
    assert data["checks"] == [{"name": "shop", "url": "https://shop.example.com/h"}] and data["redis"] is False
    kinds = {r.kind for r in app.state.engine.rules}
    assert {"http_down:shop", "http_slow:shop"} <= kinds
