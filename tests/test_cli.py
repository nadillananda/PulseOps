import os

import uvicorn

from pulseops import cli
import pulseops.web


def test_run_keeps_settings_from_the_environment(monkeypatch, tmp_path):
    """`pulseops run` flags override some settings; everything else must still come from the environment."""
    seen = {}
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setattr(pulseops.web, "create_app", lambda settings: seen.setdefault("settings", settings))
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)
    for key, value in {"NOTIFY_SLACK": "https://hooks.slack.com/services/x", "HTTP_CHECKS": "shop=https://example.com",
                       "REDIS_URL": "redis://localhost", "RETENTION_HOURS": "12", "PORT": "9001"}.items():
        monkeypatch.setenv(f"PULSEOPS_{key}", value)
    old_umask = os.umask(0o022)
    try:
        cli.main(["run", "--port", "9002", "--no-collect"])
    finally:
        os.umask(old_umask)
    s = seen["settings"]
    assert s.notify_slack == "https://hooks.slack.com/services/x"
    assert s.http_checks == "shop=https://example.com" and s.redis_url == "redis://localhost"
    assert s.retention_hours == 12.0
    assert s.port == 9002 and s.collect is False  # flags still win
