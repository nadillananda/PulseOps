"""Notification settings (read-only here: they live in the environment), a test message and the log."""
import time
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request

from pulseops.accounts import Session
from pulseops.notify import Message
from pulseops.web.deps import require_admin

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

TEST_COOLDOWN_S = 10


def masked(url: Optional[str]) -> Optional[str]:
    """Scheme, host and port only: a Slack or webhook path is its secret, and a mail URL holds a password."""
    if not url:
        return None
    parts = urlsplit(url)
    port = f":{parts.port}" if parts.port else ""
    hidden = "/…" if parts.path not in ("", "/") else ""
    return f"{parts.scheme}://{parts.hostname}{port}{hidden}"


@router.get("")
def overview(request: Request, _: Session = Depends(require_admin)) -> dict:
    s = request.app.state.notifier.settings
    return {
        "channels": [
            {"channel": "webhook", "target": masked(s.webhook_url), "signed": bool(s.webhook_secret)},
            {"channel": "slack", "target": masked(s.slack_url)},
            {"channel": "email", "target": ", ".join(s.email_to) or None, "server": masked(s.smtp_url)},
        ],
        "min_severity": s.min_severity,
        "events": list(s.events),
        "links": bool(s.dashboard_url),
        "log": request.app.state.store.notifications(50),
    }


@router.post("/test")
async def test(request: Request, session: Session = Depends(require_admin)) -> dict:
    notifier = request.app.state.notifier
    if not notifier.enabled:
        raise HTTPException(400, "No notification channel is set up.")
    last = getattr(request.app.state, "last_notification_test", None)
    if last is not None and time.monotonic() - last < TEST_COOLDOWN_S:
        raise HTTPException(429, "Wait a few seconds before sending another test.")
    request.app.state.last_notification_test = time.monotonic()
    message = Message("test", {"id": None, "title": "Test", "severity": "warning", "message": "", "causes": []})
    results = await notifier.deliver(message, retry=False)
    return {"results": [{"channel": c, "ok": ok, "error": error} for c, ok, error in results],
            "requested_by": session.user.username}
