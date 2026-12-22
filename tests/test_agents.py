import json
import time

import pytest
from fastapi.testclient import TestClient

from pulseops.agent import AgentClient, check_server
from pulseops.agents import DOWN, Agents, clean_samples, host_rules, metric
from pulseops.predictors import IncidentEngine


@pytest.fixture
def agent(admin):
    data = admin.post("/api/agents", json={"name": "web-1"}).json()
    return data["agent"], data["token"]


def send(app, token, samples, platform="linux"):
    client = TestClient(app)
    return client.post("/api/agents/ingest", json={"platform": platform, "samples": samples},
                       headers={"Authorization": f"Bearer {token}"})


def sample(ts=None, **values):
    return {"ts": time.time() if ts is None else ts, "metrics": values or {"cpu.percent": 42.0}}


# Admins manage agents


def test_only_admins_manage_agents(viewer):
    assert viewer.get("/api/agents").status_code == 403
    assert viewer.post("/api/agents", json={"name": "x"}).status_code == 403


def test_token_is_shown_once_and_never_listed(admin, agent):
    info, token = agent
    assert len(token) >= 40 and info["name"] == "web-1"
    listed = json.dumps(admin.get("/api/agents").json())
    assert token not in listed and "token_hash" not in listed


@pytest.mark.parametrize("name, status", [("web-1", 400), ("WEB-1", 400), ("", 422), ("bad/name", 422),
                                          ("-dash", 422), ("x" * 41, 422)])
def test_bad_or_duplicate_names(admin, agent, name, status):
    assert admin.post("/api/agents", json={"name": name}).status_code == status


# Agents send metrics


def test_ingest_stores_metrics_under_the_host(app, agent):
    info, token = agent
    r = send(app, token, [sample(**{"cpu.percent": 42.0, "mem.percent": 61.5})], platform="darwin")
    assert r.status_code == 204
    latest = app.state.store.latest()
    assert latest["agent:web-1/cpu.percent"]["value"] == 42.0
    assert latest["cpu.percent"]["value"] == 25.0  # this machine's own CPU is untouched
    row = app.state.agents.get(info["id"])
    assert row["platform"] == "darwin" and row["last_seen_ts"] and row["last_ip"]


def test_ingest_needs_the_right_token(app, agent):
    assert TestClient(app).post("/api/agents/ingest", json={"samples": [sample()]}).status_code == 401
    assert send(app, "not-the-token", [sample()]).status_code == 401
    r = TestClient(app).post("/api/agents/ingest", json={"samples": [sample()]}, headers={"Authorization": "Basic x"})
    assert r.status_code == 401


def test_switched_off_host_is_refused(app, admin, agent):
    info, token = agent
    admin.patch(f"/api/agents/{info['id']}", json={"enabled": False})
    assert send(app, token, [sample()]).status_code == 403


def test_unknown_metrics_are_refused(app, agent):
    _, token = agent
    assert send(app, token, [sample(**{"api.error_percent": 1.0})]).status_code == 422  # can't write other metrics
    assert send(app, token, [{"ts": time.time(), "metrics": {"cpu.percent": "high"}}]).status_code == 422


def test_old_samples_and_bad_values_are_dropped(app, agent):
    _, token = agent
    now = time.time()
    body = {"samples": [sample(now - 7200), sample(now + 3600), sample(now)]}
    raw = json.dumps(body)
    raw = raw[:raw.rindex("42.0")] + "NaN" + raw[raw.rindex("42.0") + 4:]  # the only sample with a fresh time
    r = TestClient(app).post("/api/agents/ingest", content=raw,
                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    assert r.status_code == 204 and r.headers["X-PulseOps-Dropped"] == "3"


def test_one_request_a_second(app, agent):
    _, token = agent
    assert send(app, token, [sample()]).status_code == 204
    assert send(app, token, [sample()]).status_code == 429


def test_too_many_samples(app, agent):
    _, token = agent
    assert send(app, token, [sample() for _ in range(201)]).status_code in (413, 422)


def test_new_token_replaces_the_old_one(app, admin, agent):
    info, old = agent
    new = admin.post(f"/api/agents/{info['id']}/token").json()["token"]
    assert send(app, old, [sample()]).status_code == 401
    assert send(app, new, [sample()]).status_code == 204


def test_removed_host_can_no_longer_send(app, admin, agent):
    info, token = agent
    assert admin.delete(f"/api/agents/{info['id']}").status_code == 204
    assert send(app, token, [sample()]).status_code == 401
    assert admin.delete(f"/api/agents/{info['id']}").status_code == 404


def test_hosts_list_for_everyone(app, viewer, agent):
    _, token = agent
    send(app, token, [sample(**{"cpu.percent": 12.0, "disk.percent": 40.0})])
    hosts = viewer.get("/api/hosts").json()
    assert hosts[0]["local"] is True
    web = next(h for h in hosts if h["name"] == "web-1")
    assert web["status"] == "online" and web["cpu.percent"] == 12.0 and web["mem.percent"] is None


# Rules and incidents per host


def test_each_host_gets_its_own_rules():
    rules = {r.kind: r for r in host_rules([{"name": "web-1", "platform": "linux", "enabled": 1},
                                            {"name": "mac-1", "platform": "darwin", "enabled": 1},
                                            {"name": "off", "platform": "linux", "enabled": 0}])}
    assert rules["cpu_overload@web-1"].metric == "agent:web-1/cpu.percent"
    assert rules["memory_exhaustion@web-1"].metric == "agent:web-1/mem.percent"
    assert rules["memory_exhaustion@mac-1"].metric == "agent:mac-1/mem.pressure"  # macOS: memory pressure
    assert rules["host_down@web-1"].title == "web-1 stopped reporting"
    assert not any(k.endswith("@off") for k in rules)


def test_silent_host_opens_an_incident_and_removing_it_closes_it(store):
    agents = Agents(store.db)
    agents.create("web-1", "root")
    engine = IncidentEngine(store, rules=[])
    engine.set_host_rules(host_rules(agents.list()))
    now = time.time()
    store.insert_metrics(now, {metric("web-1", DOWN): 1.0})
    assert engine.run_once(now) == [("opened", "host_down@web-1")]
    assert store.open_incident("host_down@web-1")["source"] == "hosts"
    engine.set_host_rules([])  # removed or switched off
    assert engine.run_once(now + 61) == [("resolved", "host_down@web-1")]


def test_clean_samples_limits():
    now = time.time()
    kept, dropped = clean_samples([{"ts": now, "metrics": {"cpu.percent": 1.0, "load.1m": float("inf")}}], now)
    assert kept == [(now, {"cpu.percent": 1.0})] and dropped == 0


# The agent itself


class FakeSampler:
    def sample(self):
        return {"cpu.percent": 10.0, "mem.percent": 50.0, "api.latency_p95_ms": 5.0}  # the last isn't sent


def test_agent_sends_batches_and_keeps_samples_while_the_server_is_down():
    calls, answers = [], iter([OSError("refused"), 204])

    def post(url, body, headers):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        calls.append(json.loads(body))
        return answer

    client = AgentClient("https://ops.example.com", "tok", FakeSampler(), post=post)
    for _ in range(3):
        client.collect()
    assert client.flush() is False and len(client.buffer) == 3 and client.next_send_in() == 30  # backing off
    assert client.flush() is True and len(client.buffer) == 0
    sent = calls[0]["samples"]
    assert len(sent) == 3 and set(sent[0]["metrics"]) == {"cpu.percent", "mem.percent"}


def test_agent_drops_what_the_server_refuses_as_invalid():
    client = AgentClient("https://ops.example.com", "tok", FakeSampler(), post=lambda *a: 422)
    client.collect()
    assert client.flush() is True and not client.buffer


def test_agent_reports_a_rejected_token_once(caplog):
    client = AgentClient("https://ops.example.com", "tok", FakeSampler(), post=lambda *a: 401)
    client.collect()
    client.flush()
    client.flush()
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1 and len(client.buffer) == 1


def test_agent_needs_https_and_a_token():
    assert check_server("http://localhost:8000/") == "http://localhost:8000"
    assert check_server("https://ops.example.com") == "https://ops.example.com"
    with pytest.raises(ValueError):
        check_server("http://ops.example.com")  # the token would travel in the clear
    with pytest.raises(ValueError):
        AgentClient("https://ops.example.com", "", FakeSampler())


def test_agent_end_to_end(app, agent):
    _, token = agent
    web = TestClient(app)
    client = AgentClient("http://localhost", token, FakeSampler(),
                         post=lambda url, body, headers: web.post("/api/agents/ingest", content=body, headers=headers).status_code)
    client.collect()
    assert client.flush() is True
    assert app.state.store.latest()["agent:web-1/mem.percent"]["value"] == 50.0
