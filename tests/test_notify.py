import asyncio
import hashlib
import hmac
import http.server
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PW, VIEWER_PW, sign_in
from pulseops import notify
from pulseops.config import Settings
from pulseops.notify import Message, Notifier, NotifySettings, send_email, send_slack, send_webhook, summary
from pulseops.predictors import DEFAULT_RULES, IncidentEngine
from pulseops.web import create_app

INCIDENT = {
    "id": 7, "kind": "memory_exhaustion", "severity": "critical", "title": "Memory exhaustion",
    "message": "Memory exhaustion: mem.percent is 91% and rising.", "eta_seconds": 300.0,
    "causes": [{"app": "node <api>", "metric": "memory", "increase": 900.0, "share": 0.86},
               {"app": None, "metric": "memory", "increase": 100.0, "share": 0.1}],
}


@pytest.fixture
def receiver():
    """A local HTTP server that records what is posted to it."""
    got = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.headers, body))  # header lookup stays case-insensitive
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/hook/secret-path", got
    server.shutdown()


# What a message says


def test_summary_names_cause_and_eta():
    headline, lines = summary(Message("opened", INCIDENT))
    assert headline == "[CRITICAL] Memory exhaustion"
    assert "Likely cause: node <api> (86% of the rise)" in lines
    assert any("~5 min" in line for line in lines)
    assert summary(Message("resolved", INCIDENT))[0] == "[RESOLVED] resolved: Memory exhaustion"
    assert summary(Message("escalated", INCIDENT))[0] == "[CRITICAL] now critical: Memory exhaustion"


def test_unclear_cause_is_said_plainly():
    unclear = {**INCIDENT, "causes": [{"app": None, "metric": "memory", "increase": 1, "share": 0.8}]}
    assert "Likely cause: unclear (most of it is System & other)" in summary(Message("opened", unclear))[1]


# Channels


def test_webhook_is_signed(receiver):
    url, got = receiver
    send_webhook(NotifySettings(webhook_url=url, webhook_secret="s3cret", dashboard_url="https://ops.example.com"),
                 Message("opened", INCIDENT))
    headers, body = got[0]
    expected = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert headers["X-PulseOps-Signature"] == expected
    data = json.loads(body)
    assert data["event"] == "opened" and data["incident"]["id"] == 7
    assert data["link"] == "https://ops.example.com/#/incidents?status=all&q=%237"


def test_slack_text_cannot_form_links_or_mentions(receiver):
    url, got = receiver
    evil = {**INCIDENT, "causes": [{"app": "<!channel> <http://evil|click>", "metric": "memory", "increase": 1,
                                    "share": 0.9}]}
    send_slack(NotifySettings(slack_url=url), Message("opened", evil))
    text = json.loads(got[0][1])["text"]
    assert "<!channel>" not in text and "<http://evil" not in text and "&lt;!channel&gt;" in text


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.tls, self.login_args = host, False, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def has_extn(self, name):
        return False

    def starttls(self, context=None):
        self.tls = True

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, mail):
        FakeSMTP.sent.append(mail)


def test_email_headers_have_no_line_breaks(monkeypatch):
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent.clear()
    tricky = {**INCIDENT, "title": "Memory\r\nBcc: victim@example.com"}
    settings = NotifySettings(smtp_url="smtp://localhost:25", email_from="ops@example.com", email_to=("a@example.com",))
    send_email(settings, Message("opened", tricky))
    mail = FakeSMTP.sent[0]
    assert "\n" not in mail["Subject"] and mail["Bcc"] is None
    assert mail["To"] == "a@example.com"


def test_email_refuses_to_send_a_password_without_tls(monkeypatch):
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    settings = NotifySettings(smtp_url="smtp://user:pw@mail.example.com:587", email_from="ops@example.com",
                              email_to=("a@example.com",))
    with pytest.raises(RuntimeError):
        send_email(settings, Message("opened", INCIDENT))


@pytest.mark.parametrize("kwargs", [
    {"slack_url": "http://hooks.slack.com/x"},  # not https
    {"webhook_url": "ftp://example.com"},
    {"email_to": ("a@example.com",)},  # no mail server
    {"smtp_url": "smtp://localhost", "email_from": "ops@example.com", "email_to": ("a@b.c\r\nBcc: x@y.z",)},
    {"min_severity": "info"},
    {"events": ("opened", "deleted")},
])
def test_bad_settings_are_refused(kwargs):
    with pytest.raises(ValueError):
        NotifySettings(**kwargs).validate()


# The notifier


class RecordingStore:
    def __init__(self):
        self.logged = []

    def log_notification(self, *row):
        self.logged.append(row)


def test_only_wanted_events_are_queued():
    store = RecordingStore()
    n = Notifier(NotifySettings(webhook_url="https://x.example.com", min_severity="critical", events=("opened",)), store)
    incidents = {"a": {**INCIDENT, "severity": "warning"}, "b": INCIDENT}

    async def go():
        n.incident_changes([("opened", "a"), ("opened", "b"), ("updated", "b"), ("resolved", "b")],
                           lambda event, kind: incidents[kind])
        return n.queue.qsize()

    assert asyncio.run(go()) == 1  # only the critical one that opened


def test_failed_sends_are_retried_then_logged():
    store, calls = RecordingStore(), []

    def flaky(settings, message):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("down")

    n = Notifier(NotifySettings(webhook_url="https://x.example.com"), store, senders={"webhook": flaky},
                 retry_delays=(0, 0, 0))
    results = asyncio.run(n.deliver(Message("opened", INCIDENT)))
    assert results == [("webhook", True, "")] and len(calls) == 3
    assert store.logged[0][1:] == ("webhook", "opened", 7, True, "")


def test_gives_up_after_the_retries():
    store = RecordingStore()

    def down(settings, message):
        raise TimeoutError("https://hooks.slack.com/services/T000/SECRET timed out")

    n = Notifier(NotifySettings(slack_url="https://hooks.slack.com/x"), store, senders={"slack": down},
                 retry_delays=(0, 0))
    assert asyncio.run(n.deliver(Message("opened", INCIDENT))) == [("slack", False, "TimeoutError")]
    assert "SECRET" not in str(store.logged)  # only the error type is kept


def test_engine_reports_escalation(store):
    engine = IncidentEngine(store, rules=DEFAULT_RULES[:1])
    now = time.time()
    for i in range(60):  # memory rising towards 95 %: a warning first
        store.insert_metrics(now - 900 + i * 15, {"mem.percent": 60 + i * 0.3})
    assert engine.run_once(now) == [("opened", "memory_exhaustion")]
    assert store.open_incident("memory_exhaustion")["severity"] == "warning"
    store.insert_metrics(now + 5, {"mem.percent": 97.0})
    for i in range(1, 13):
        store.insert_metrics(now + 5 * i, {"mem.percent": 97.0})
    assert engine.run_once(now + 60) == [("escalated", "memory_exhaustion")]
    assert engine.last_ids["memory_exhaustion"] == store.open_incident("memory_exhaustion")["id"]


# The admin API


def test_notifications_api_is_admin_only(admin, viewer):
    assert viewer.get("/api/notifications").status_code == 403
    assert viewer.post("/api/notifications/test").status_code == 403
    data = admin.get("/api/notifications").json()
    assert [c["target"] for c in data["channels"]] == [None, None, None]
    assert admin.post("/api/notifications/test").status_code == 400  # nothing set up


def test_test_message_and_masked_secrets(receiver):
    url, got = receiver
    app = create_app(Settings(data_file=":memory:", notify_webhook=url,
                              notify_slack="https://hooks.slack.com/services/T0/B0/SECRET"), background=False)
    app.state.accounts.create_user("root", ADMIN_PW, "admin")
    app.state.notifier.senders = {**notify.SENDERS, "slack": lambda s, m: None}  # no real Slack in tests
    client = sign_in(app, "root", ADMIN_PW)
    overview = client.get("/api/notifications").json()
    assert "SECRET" not in json.dumps(overview) and "secret-path" not in json.dumps(overview)
    assert overview["channels"][1]["target"] == "https://hooks.slack.com/…"
    r = client.post("/api/notifications/test")
    assert r.status_code == 200
    assert {x["channel"]: x["ok"] for x in r.json()["results"]} == {"webhook": True, "slack": True}
    assert json.loads(got[0][1])["event"] == "test"
    assert client.post("/api/notifications/test").status_code == 429  # cooldown
    log = client.get("/api/notifications").json()["log"]
    assert {row["channel"] for row in log} == {"webhook", "slack"}
