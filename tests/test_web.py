import time

import pytest
from fastapi.testclient import TestClient

from pulseops.collectors.processes import Proc, Scan
from pulseops.config import Settings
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


# Authentication

def test_data_requires_sign_in(anon):
    for path in ["/api/metrics/latest", "/api/metrics/series?name=cpu.percent", "/api/incidents",
                 "/api/rules", "/api/users", "/api/auth/me", "/api/stream", "/api/incidents/1",
                 "/api/apps", "/api/apps/series?app=x", "/api/apps/processes?app=x",
                 "/api/cleanup", "/api/cleanup/history", "/api/cleanup/image/0123456789abcdef"]:
        assert anon.get(path).status_code == 401, path


def test_dashboard_redirects_to_login(anon):
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert anon.get("/login").status_code == 200


def test_login_sets_hardened_cookie(app):
    r = TestClient(app).post("/api/auth/login", json={"username": "root", "password": ADMIN_PW})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert r.json()["user"] == {"id": 1, "username": "root", "role": "admin"}


def test_wrong_and_unknown_user_look_identical(anon):
    a = anon.post("/api/auth/login", json={"username": "root", "password": "wrong password"})
    b = anon.post("/api/auth/login", json={"username": "ghost", "password": "wrong password"})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_is_throttled(anon):
    for _ in range(5):
        anon.post("/api/auth/login", json={"username": "root", "password": "wrong password"})
    r = anon.post("/api/auth/login", json={"username": "root", "password": ADMIN_PW})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_logout_ends_session(admin):
    assert admin.post("/api/auth/logout").status_code == 200
    assert admin.get("/api/auth/me").status_code == 401


# CSRF and origin checks

def test_changes_need_csrf_token(admin):
    del admin.headers["X-CSRF-Token"]
    assert admin.post("/api/auth/logout").status_code == 403
    admin.headers["X-CSRF-Token"] = "forged"
    assert admin.post("/api/auth/logout").status_code == 403


def test_cross_site_origin_is_blocked(admin, anon):
    assert admin.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    r = anon.post("/api/auth/login", json={"username": "root", "password": ADMIN_PW},
                  headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# Roles

def test_viewer_cannot_manage_users(viewer):
    assert viewer.get("/api/users").status_code == 403
    assert viewer.post("/api/users", json={"username": "eve", "password": "x" * 20}).status_code == 403
    assert viewer.patch("/api/users/2", json={"role": "admin"}).status_code == 403


def test_role_cannot_be_smuggled_into_other_requests(viewer):
    r = viewer.post("/api/auth/password", json={
        "current_password": VIEWER_PW, "new_password": "a new password 1", "role": "admin"})
    assert r.status_code == 422


def test_admin_manages_users(admin):
    r = admin.post("/api/users", json={"username": "carol", "password": "carol password 1", "role": "viewer"})
    assert r.status_code == 201
    carol = r.json()["id"]
    assert admin.patch(f"/api/users/{carol}", json={"role": "admin"}).json()["role"] == "admin"
    assert admin.delete(f"/api/users/{carol}").status_code == 204
    assert admin.delete(f"/api/users/{carol}").status_code == 404


def test_admin_cannot_lock_themselves_out(admin):
    assert admin.patch("/api/users/1", json={"role": "viewer"}).status_code == 400
    assert admin.delete("/api/users/1").status_code == 400


def test_password_reset_flow(app, admin, anon):
    link = admin.post("/api/users/2/reset-link").json()["url"]
    assert "/reset#token=" in link
    token = link.split("#token=")[1]
    assert anon.post("/api/auth/reset", json={"token": token, "new_password": "fresh password 99"}).status_code == 200
    assert anon.post("/api/auth/reset", json={"token": token, "new_password": "fresh password 98"}).status_code == 400
    assert sign_in(app, "viewer", "fresh password 99")


# Input handling and leaks

def test_validation_errors_do_not_echo_input(anon):
    r = anon.post("/api/auth/login", json={"username": "", "password": "super-secret-value"})
    assert r.status_code == 422
    assert "super-secret-value" not in r.text


def test_metric_series_validation(admin):
    assert admin.get("/api/metrics/series?name=cpu.percent").json()["cpu.percent"][-1][1] == 25.0
    route = admin.get("/api/metrics/series", params={"name": "api.route_p95_ms:GET /users/:id"}).json()
    assert len(route["api.route_p95_ms:GET /users/:id"]) == 1
    assert admin.get("/api/metrics/series?name=%00bad").status_code == 422
    assert admin.get("/api/metrics/series?" + "&".join(["name=a"] * 25)).status_code == 422


def test_incident_filters_are_validated(admin):
    assert admin.get("/api/incidents?status=open&q=cpu").json() == {"items": [], "total": 0}
    assert admin.get("/api/incidents?status=bogus").status_code == 422
    assert admin.get("/api/incidents?limit=10000").status_code == 422


def test_internal_errors_are_generic(app, admin, monkeypatch):
    def boom():
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(app.state.store, "latest", boom)
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies = admin.cookies
    r = client.get("/api/metrics/latest")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text and "Traceback" not in r.text


def test_large_bodies_rejected(anon):
    r = anon.post("/api/auth/login", content=b"x" * 70_000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_security_headers(anon):
    r = anon.get("/login")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert "server" not in r.headers or "uvicorn" not in r.headers["server"].lower()


def test_api_docs_hidden_by_default(anon):
    assert anon.get("/docs").status_code == 404
    assert anon.get("/openapi.json").status_code == 404


def test_health_is_public_and_minimal(anon):
    assert anon.get("/api/health").json() == {"status": "ok"}


# Apps

XSS = "<script>alert(1)</script>"


def feed_apps(app, scans=40):
    now = time.time()
    for i in range(scans):
        ts = now - (scans - 1 - i) * 15
        procs = [Proc(10 + n, "Google Chrome Helper", "Google Chrome", 50.0, 0.2, now - 9999, "alice") for n in range(41)]
        procs.append(Proc(7, "node", "node api-server.js", 300 + 40 * i, 4.0, now - 9999, "deploy"))
        procs.append(Proc(8, XSS, XSS, 12.0, 0.0, now - 9999, "mallory"))
        snap = app.state.apps.add(Scan(ts, 16384.0, 9000.0 + 40 * i, 30.0, procs, 18))
        app.state.store.insert_app_samples(ts, [(s.app, s.processes, s.rss_mb, s.cpu_percent, s.started_ts)
                                                for s in snap.apps])


def test_apps_before_first_scan(viewer):
    assert viewer.get("/api/apps").json()["items"] == []


def test_apps_list(app, viewer):
    feed_apps(app)
    data = viewer.get("/api/apps").json()
    chrome = next(i for i in data["items"] if i["app"] == "Google Chrome")
    assert chrome["processes"] == 41  # acceptance 3: one row with the right process count
    assert data["unreadable"] == 18
    assert data["other_mb"] == pytest.approx(9000 + 40 * 39 - sum(i["rss_mb"] for i in data["items"]), abs=0.5)
    sizes = [i["rss_mb"] for i in data["items"]]
    assert sizes == sorted(sizes, reverse=True)  # memory is the default sort
    growing = viewer.get("/api/apps?growing=1&sort=growth").json()["items"]
    assert [i["app"] for i in growing] == ["node api-server.js"]
    assert growing[0]["growth_mb_per_min"] == pytest.approx(160, rel=0.01) and growing[0]["history"]
    assert [i["app"] for i in viewer.get("/api/apps?q=CHROME").json()["items"]] == ["Google Chrome"]
    assert any(i["app"] == XSS for i in data["items"])  # returned as plain data; the page renders it as text


def test_apps_validation(viewer):
    assert viewer.get("/api/apps?sort=name").status_code == 422
    assert viewer.get("/api/apps?limit=0").status_code == 422
    assert viewer.get("/api/apps?limit=201").status_code == 422
    assert viewer.get("/api/apps?q=" + "x" * 101).status_code == 422
    assert viewer.get("/api/apps/series?app=" + "x" * 81).status_code == 422
    assert viewer.get("/api/apps/series?app=").status_code == 422
    assert viewer.get("/api/apps/series?app=x&minutes=0").status_code == 422
    assert viewer.get("/api/apps/series?app=x&minutes=1441").status_code == 422
    assert viewer.get("/api/apps/processes").status_code == 422


def test_app_series_and_processes(app, admin, viewer):
    feed_apps(app)
    series = viewer.get("/api/apps/series", params={"app": "node api-server.js", "minutes": 60}).json()
    assert len(series["rss_mb"]) == 40 and series["rss_mb"][-1][1] == pytest.approx(300 + 40 * 39)
    procs = viewer.get("/api/apps/processes", params={"app": "Google Chrome"}).json()
    assert len(procs) == 41 and set(procs[0]) == {"pid", "name", "rss_mb", "cpu_percent", "started_ts"}
    # The OS user is only shown to admins, and command lines never are.
    assert admin.get("/api/apps/processes", params={"app": "Google Chrome"}).json()[0]["user"] == "alice"


def test_apps_api_is_read_only(admin):
    for method in ("post", "put", "patch", "delete"):
        assert getattr(admin, method)("/api/apps/processes?app=x").status_code == 405


def test_incident_with_causes(app, viewer):
    store = app.state.store
    incident_id = store.create_incident("memory_exhaustion", "system", "critical", "Memory exhaustion",
                                        "Memory exhaustion: rising.", 540.0, 79.0, now=time.time())
    store.set_incident_causes(incident_id, [("node api-server.js", "memory", 1100.0, 0.86),
                                            (None, "memory", 150.0, 0.12)], now=time.time())
    data = viewer.get(f"/api/incidents/{incident_id}").json()
    assert data["causes"][0] == {"app": "node api-server.js", "metric": "memory", "increase": 1100.0, "share": 0.86}
    assert data["causes"][1]["app"] is None
    assert viewer.get("/api/incidents?status=open").json()["items"][0]["causes"][0]["share"] == 0.86
    assert viewer.get("/api/incidents/999").status_code == 404
    assert viewer.get("/api/incidents/0").status_code == 422
    assert viewer.get("/api/incidents/abc").status_code == 422


# Cleanup

@pytest.fixture
def home(app, tmp_path):
    from pulseops.cleanup import Cleanup, Trash

    home = tmp_path / "home"
    (home / "Library/Caches/com.google.Chrome").mkdir(parents=True)
    (home / "Library/Caches/com.google.Chrome/data").write_bytes(b"x" * 5000)
    (home / "Desktop").mkdir()
    (home / "Desktop/Screenshot 2026-12-01 at 10.00.00.png").write_bytes(b"\x89PNG fake")
    cleanup = Cleanup(home, "darwin", Trash(home / ".Trash"))
    cleanup.state.items, _ = cleanup.scan()
    cleanup.state.status = "done"
    app.state.cleanup = cleanup
    return home


def item_ids(admin):
    return {i["name"]: i["id"] for i in admin.get("/api/cleanup").json()["items"]}


def test_viewers_see_totals_but_no_files(home, viewer):
    data = viewer.get("/api/cleanup").json()
    assert data["enabled"] and not data["can_clean"] and "items" not in data
    assert data["total_size"] > 5000
    assert viewer.post("/api/cleanup/scan").status_code == 403
    assert viewer.post("/api/cleanup/trash", json={"ids": ["a" * 16]}).status_code == 403
    assert viewer.get("/api/cleanup/history").status_code == 403


def test_admin_moves_an_item_to_the_trash(home, admin):
    chrome = item_ids(admin)["com.google.Chrome"]
    r = admin.post("/api/cleanup/trash", json={"ids": [chrome]})
    assert r.json() == {"moved": [chrome], "freed": 5000, "failed": []}
    assert (home / ".Trash/com.google.Chrome/data").exists()
    assert not (home / "Library/Caches/com.google.Chrome").exists()
    history = admin.get("/api/cleanup/history").json()
    assert history[0]["username"] == "root" and history[0]["category"] == "caches"
    assert history[0]["path"] == "~/Library/Caches/com.google.Chrome"
    assert admin.get("/api/cleanup").json()["items"][0]["where"].startswith("~/")


def test_trash_takes_ids_not_paths(home, admin):
    for body in ({"ids": ["/etc/passwd"]}, {"ids": ["../../" + "a" * 10]}, {"ids": []},
                 {"ids": ["a" * 16] * 1001}, {"paths": ["/tmp/x"]}):
        assert admin.post("/api/cleanup/trash", json=body).status_code == 422, body


def test_trash_needs_csrf_token(home, admin):
    del admin.headers["X-CSRF-Token"]
    assert admin.post("/api/cleanup/trash", json={"ids": [item_ids(admin)["com.google.Chrome"]]}).status_code == 403
    assert (home / "Library/Caches/com.google.Chrome").exists()


def test_screenshot_gallery_is_admin_only_and_images_only(home, admin, viewer):
    shot = item_ids(admin)["Screenshot 2026-12-01 at 10.00.00.png"]
    r = admin.get(f"/api/cleanup/image/{shot}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    assert viewer.get(f"/api/cleanup/image/{shot}").status_code == 403
    assert admin.get(f"/api/cleanup/image/{item_ids(admin)['com.google.Chrome']}").status_code == 404  # not an image
    assert admin.get("/api/cleanup/image/..%2F..%2Fetc%2Fpasswd").status_code in (404, 422)


def test_cleanup_can_be_turned_off(app, admin):
    app.state.cleanup = None
    assert admin.get("/api/cleanup").json() == {"enabled": False}
    assert admin.post("/api/cleanup/scan").status_code == 404
