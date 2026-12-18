"""HTTP hardening: security headers, request size limit, origin check and login throttling."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Everything is served from this origin; no inline scripts or styles are allowed.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


class SecurityHeaders:
    def __init__(self, app: ASGIApp, hsts: bool = False) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cacheable = scope["path"].startswith("/static/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cross-Origin-Opener-Policy"] = "same-origin"
                headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
                if self.hsts:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
                if not cacheable:  # pages and API data may be private
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class _TooLarge(Exception):
    pass


class BodyLimit:
    """Rejects request bodies over `max_bytes`, whether or not Content-Length is sent."""

    def __init__(self, app: ASGIApp, max_bytes: int = 64 * 1024) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        too_large = JSONResponse({"detail": "Request body is too large."}, status_code=413)
        declared = dict(scope["headers"]).get(b"content-length", b"0")
        if not declared.isdigit() or int(declared) > self.max_bytes:
            await too_large(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _TooLarge:
            await too_large(scope, receive, send)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_origin(request: Request) -> None:
    """Block cross-site form posts. Browsers always send Origin on POST/PATCH/DELETE."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(403, "Cross-site request blocked.")


class LoginThrottle:
    """Limits failed attempts per account+IP and per IP within a time window."""

    def __init__(self, per_account: int = 5, per_ip: int = 20, window_s: float = 15 * 60) -> None:
        self.per_account = per_account
        self.per_ip = per_ip
        self.window_s = window_s
        self._failures: Dict[str, Deque[float]] = defaultdict(deque)

    def _keys(self, ip: str, account: str):
        return (f"acct:{ip}:{account.lower()}", self.per_account), (f"ip:{ip}", self.per_ip)

    def retry_after(self, ip: str, account: str, now: Optional[float] = None) -> int:
        """Seconds to wait before another attempt is allowed (0 = go ahead)."""
        now = time.time() if now is None else now
        wait = 0.0
        for key, limit in self._keys(ip, account):
            attempts = self._failures.get(key)
            if not attempts:
                continue
            while attempts and attempts[0] <= now - self.window_s:
                attempts.popleft()
            if len(attempts) >= limit:
                wait = max(wait, attempts[0] + self.window_s - now)
        return int(wait) + 1 if wait else 0

    def failed(self, ip: str, account: str, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        for key, _ in self._keys(ip, account):
            self._failures[key].append(now)
        if len(self._failures) > 10_000:  # keep memory bounded under a flood
            for key in [k for k, v in self._failures.items() if not v or v[-1] <= now - self.window_s]:
                del self._failures[key]

    def succeeded(self, ip: str, account: str) -> None:
        self._failures.pop(self._keys(ip, account)[0][0], None)
