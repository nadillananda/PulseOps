"""Fixtures shared by the web tests: an in-memory app with an admin and a viewer."""
import time

import pytest
from fastapi.testclient import TestClient

from pulseops.config import Settings
from pulseops.db import Database
from pulseops.store import Store
from pulseops.web import create_app

ADMIN_PW = "admin password 123"
VIEWER_PW = "viewer password 123"


@pytest.fixture
def app():
    app = create_app(Settings(data_file=":memory:"), background=False)
    app.state.accounts.create_user("root", ADMIN_PW, "admin")
    app.state.accounts.create_user("viewer", VIEWER_PW, "viewer")
    now = time.time()
    app.state.store.insert_metrics(now - 5, {"cpu.percent": 20.0, "api.route_p95_ms:GET /users/:id": 80.0})
    app.state.store.insert_metrics(now, {"cpu.percent": 25.0})
    return app


@pytest.fixture
def anon(app):
    with TestClient(app) as client:
        yield client


def sign_in(app, username, password):
    client = TestClient(app)
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
    return client


@pytest.fixture
def admin(app):
    return sign_in(app, "root", ADMIN_PW)


@pytest.fixture
def viewer(app):
    return sign_in(app, "viewer", VIEWER_PW)


@pytest.fixture
def store():
    return Store(Database(":memory:"))
