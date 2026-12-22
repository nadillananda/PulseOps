"""Notifications when an incident opens, gets worse or resolves: webhook, Slack and email.

Every destination is a secret (a Slack webhook URL carries its own token), so it comes from the
environment or .env only. Sending happens on a queue in the background with retries, so a slow
mail server never holds up predictions.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import smtplib
import ssl
import time
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

from pulseops.forecast import humanize_seconds

log = logging.getLogger("pulseops.notify")

EVENTS = ("opened", "escalated", "resolved")
RETRY_DELAYS_S = (2, 10, 30)
TIMEOUT_S = 10
SEVERITY_RANK = {"warning": 1, "critical": 2}


@dataclass(frozen=True)
class NotifySettings:
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None  # signs webhook bodies (X-PulseOps-Signature)
    slack_url: Optional[str] = None
    smtp_url: Optional[str] = None  # smtp://user:pass@host:587 (STARTTLS) or smtps://...:465
    email_from: Optional[str] = None
    email_to: Tuple[str, ...] = ()
    min_severity: str = "warning"
    events: Tuple[str, ...] = EVENTS
    dashboard_url: Optional[str] = None

    def validate(self) -> None:
        for name, url, schemes in (("PULSEOPS_NOTIFY_WEBHOOK", self.webhook_url, ("https", "http")),
                                   ("PULSEOPS_NOTIFY_SLACK", self.slack_url, ("https",)),
                                   ("PULSEOPS_SMTP_URL", self.smtp_url, ("smtp", "smtps"))):
            if url and (urlsplit(url).scheme not in schemes or not urlsplit(url).hostname):
                raise ValueError(f"{name} must start with {' or '.join(s + '://' for s in schemes)}")
        if self.email_to and not (self.smtp_url and self.email_from):
            raise ValueError("email notifications need PULSEOPS_SMTP_URL and PULSEOPS_NOTIFY_EMAIL_FROM")
        for address in (*self.email_to, *([self.email_from] if self.email_from else [])):
            if "@" not in address or any(c in address for c in "\r\n<>,; "):
                raise ValueError(f"not an email address: {address!r}")
        if self.min_severity not in SEVERITY_RANK:
            raise ValueError("PULSEOPS_NOTIFY_SEVERITY must be warning or critical")
        if not set(self.events) <= set(EVENTS):
            raise ValueError(f"PULSEOPS_NOTIFY_ON may contain {', '.join(EVENTS)}")

    def channels(self) -> List[str]:
        return [name for name, on in (("webhook", self.webhook_url), ("slack", self.slack_url),
                                      ("email", self.email_to)) if on]


@dataclass
class Message:
    event: str  # opened | escalated | resolved | test
    incident: dict
    sent: List[Tuple[str, bool, str]] = field(default_factory=list)  # (channel, ok, error)


# What each message says


def top_cause(incident: dict) -> Optional[str]:
    causes = incident.get("causes") or []
    other = next((c for c in causes if c["app"] is None), None)
    if other and other["share"] > 0.5:
        return "unclear (most of it is System & other)"
    named = next((c for c in causes if c["app"]), None)
    return f"{named['app']} ({round(named['share'] * 100)}% of the rise)" if named else None


def summary(message: Message) -> Tuple[str, List[str]]:
    """(headline, detail lines) shared by every channel."""
    inc = message.incident
    if message.event == "test":
        return "PulseOps test notification", ["If you can read this, notifications reach you."]
    verb = {"opened": "", "escalated": "now critical: ", "resolved": "resolved: "}[message.event]
    level = "RESOLVED" if message.event == "resolved" else inc["severity"].upper()
    lines = [inc["message"]]
    cause = top_cause(inc)
    if cause:
        lines.append(f"Likely cause: {cause}")
    if message.event != "resolved" and inc.get("eta_seconds"):
        lines.append(f"Predicted to hit its limit in ~{humanize_seconds(inc['eta_seconds'])}")
    return f"[{level}] {verb}{inc['title']}", lines


def incident_link(settings: NotifySettings, incident: dict) -> Optional[str]:
    if not settings.dashboard_url or not incident.get("id"):
        return None
    return f"{settings.dashboard_url}/#/incidents?status=all&q=%23{incident['id']}"


def slack_escape(text: str) -> str:
    """App and route names are untrusted: stop them from forming Slack links or mentions."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# Sending


def _post(url: str, raw: bytes, headers: Optional[Dict[str, str]] = None) -> None:
    request = urllib.request.Request(url, data=raw, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "PulseOps", **(headers or {})})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=ssl.create_default_context()) as response:
        response.read(1024)


def send_webhook(settings: NotifySettings, message: Message) -> None:
    headline, lines = summary(message)
    raw = json.dumps({"event": message.event, "headline": headline, "details": lines, "incident": message.incident,
                      "link": incident_link(settings, message.incident), "sent_at": time.time()}).encode()
    headers = {}
    if settings.webhook_secret:  # lets the receiver check the message really came from PulseOps
        digest = hmac.new(settings.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
        headers["X-PulseOps-Signature"] = f"sha256={digest}"
    _post(settings.webhook_url, raw, headers)


def send_slack(settings: NotifySettings, message: Message) -> None:
    headline, lines = summary(message)
    text = f"*{slack_escape(headline)}*\n" + "\n".join(slack_escape(line) for line in lines)
    link = incident_link(settings, message.incident)
    if link:
        text += f"\n<{link}|Open in PulseOps>"
    _post(settings.slack_url, json.dumps({"text": text, "unfurl_links": False}).encode())


def send_email(settings: NotifySettings, message: Message) -> None:
    headline, lines = summary(message)
    mail = EmailMessage()
    mail["Subject"] = "PulseOps: " + " ".join(headline.split())  # no line breaks in a header
    mail["From"] = settings.email_from
    mail["To"] = ", ".join(settings.email_to)
    link = incident_link(settings, message.incident)
    mail.set_content("\n".join([headline, "", *lines, *(["", link] if link else [])]) + "\n")
    url = urlsplit(settings.smtp_url)
    host, user, password = url.hostname, unquote(url.username or ""), unquote(url.password or "")
    context = ssl.create_default_context()
    if url.scheme == "smtps":
        server: smtplib.SMTP = smtplib.SMTP_SSL(host, url.port or 465, timeout=TIMEOUT_S, context=context)
    else:
        server = smtplib.SMTP(host, url.port or 587, timeout=TIMEOUT_S)
    with server:
        if url.scheme == "smtp":
            if server.has_extn("starttls"):
                server.starttls(context=context)
            elif host not in ("localhost", "127.0.0.1", "::1"):  # never send a password in the clear
                raise RuntimeError("mail server does not offer STARTTLS")
        if user:
            server.login(user, password)
        server.send_message(mail)


SENDERS: Dict[str, Callable[[NotifySettings, Message], None]] = {
    "webhook": send_webhook, "slack": send_slack, "email": send_email}


class Notifier:
    """Decides which incident changes are worth a message and delivers them in the background."""

    def __init__(self, settings: NotifySettings, store, senders: Optional[Dict[str, Callable]] = None,
                 retry_delays: Sequence[float] = RETRY_DELAYS_S) -> None:
        self.settings = settings
        self.store = store
        self.senders = senders or SENDERS
        self.retry_delays = retry_delays
        self._queue: Optional["asyncio.Queue[Message]"] = None

    @property
    def queue(self) -> "asyncio.Queue[Message]":
        # Made on first use, inside the running event loop (Python 3.9 binds a queue to a loop at creation).
        if self._queue is None:
            self._queue = asyncio.Queue()
        return self._queue

    @property
    def enabled(self) -> bool:
        return bool(self.settings.channels())

    def wants(self, event: str, incident: dict) -> bool:
        if event not in self.settings.events:
            return False
        return SEVERITY_RANK.get(incident["severity"], 0) >= SEVERITY_RANK[self.settings.min_severity]

    def incident_changes(self, changes: Sequence[Tuple[str, str]], incidents: Callable[[str, str], Optional[dict]]) -> None:
        """Queue messages for engine changes like ("opened", "cpu_overload")."""
        if not self.enabled:
            return
        for event, kind in changes:
            if event not in EVENTS:
                continue
            incident = incidents(event, kind)
            if incident and self.wants(event, incident):
                self.queue.put_nowait(Message(event, incident))

    async def run(self) -> None:
        while True:
            message = await self.queue.get()
            await self.deliver(message)

    async def deliver(self, message: Message, retry: bool = True) -> List[Tuple[str, bool, str]]:
        results = await asyncio.gather(*(self._send(channel, message, retry) for channel in self.settings.channels()))
        message.sent = list(results)
        return message.sent

    async def _send(self, channel: str, message: Message, retry: bool) -> Tuple[str, bool, str]:
        error = ""
        for attempt, delay in enumerate((0, *(self.retry_delays if retry else ()))):
            if delay:
                await asyncio.sleep(delay)
            try:
                await asyncio.to_thread(self.senders[channel], self.settings, message)
                error = ""
                break
            except Exception as exc:
                # Only the error type: messages can echo URLs that contain tokens.
                error = type(exc).__name__
                log.warning("%s notification failed (attempt %d): %s", channel, attempt + 1, error)
        self.store.log_notification(time.time(), channel, message.event, message.incident.get("id"), not error, error)
        return channel, not error, error
