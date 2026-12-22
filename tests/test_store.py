import os
import stat

import pytest

from pulseops.config import load_dotenv
from pulseops.db import Database
from pulseops.store import Store


@pytest.fixture
def store():
    db = Database()
    yield Store(db)
    db.close()


def add(store, kind, source, severity, message, resolved=False):
    incident_id = store.create_incident(kind, source, severity, kind.title(), message, None, 1.0, now=100)
    if resolved:
        store.resolve_incident(incident_id, now=200)


def test_incident_filters(store):
    add(store, "cpu_overload", "system", "warning", "CPU at 91%")
    add(store, "api_latency_spike", "api", "critical", "p95 is 900ms", resolved=True)
    add(store, "db_connections", "database", "critical", "92% of connections used")
    assert store.incidents(status="open")[1] == 2
    assert store.incidents(status="resolved")[1] == 1
    assert store.incidents(severity="critical")[1] == 2
    assert [i["kind"] for i in store.incidents(source="api")[0]] == ["api_latency_spike"]


def test_search_treats_wildcards_literally(store):
    add(store, "a", "system", "warning", "disk at 50% used")
    add(store, "b", "system", "warning", "disk at 50 used")
    assert store.incidents(query="50%")[1] == 1
    assert store.incidents(query="%")[1] == 1
    assert store.incidents(query="_")[1] == 0


def test_search_is_safe_from_sql_injection(store):
    add(store, "a", "system", "warning", "hello")
    assert store.incidents(query="' OR 1=1 --")[1] == 0
    assert store.incidents(query="'); DROP TABLE incidents; --")[1] == 0
    assert store.incidents()[1] == 1


def test_database_file_is_private(tmp_path):
    path = tmp_path / "sub" / "pulse.db"
    Database(str(path)).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_dotenv_does_not_override_real_environment(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# comment\nPULSEOPS_A=from-file\nexport PULSEOPS_B="quoted value"\nPULSEOPS_C=from-file\n')
    env.chmod(0o600)
    monkeypatch.setenv("PULSEOPS_C", "from-env")
    monkeypatch.delenv("PULSEOPS_A", raising=False)
    monkeypatch.delenv("PULSEOPS_B", raising=False)
    load_dotenv(str(env))
    assert os.environ["PULSEOPS_A"] == "from-file"
    assert os.environ["PULSEOPS_B"] == "quoted value"
    assert os.environ["PULSEOPS_C"] == "from-env"


def test_search_by_incident_number(store):
    first = store.create_incident("a", "system", "warning", "Disk filling up", "Disk is at 90% (#2 in list)", None, 90, now=1)
    second = store.create_incident("b", "system", "warning", "CPU overload", "CPU high", None, 95, now=2)
    assert [i["id"] for i in store.incidents(query=f"#{second}")[0]] == [second]
    assert [i["id"] for i in store.incidents(query=f"#{first}")[0]] == [first]
    assert store.incidents(query="#999")[0] == []
