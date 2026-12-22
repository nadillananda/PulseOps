"""HTTP health checks: is each configured URL answering, how fast, and with which status.

Checks come from PULSEOPS_HTTP_CHECKS, e.g. "shop=https://shop.example.com/health,http://localhost:3000/healthz".
They run in parallel, so one slow site doesn't delay the others.
"""
from __future__ import annotations

import logging
import re
import ssl
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

log = logging.getLogger("pulseops.collectors.http_check")

MAX_CHECKS = 20
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$")
READ_LIMIT = 64 * 1024  # enough to know the server answered; the body itself is not used
USER_AGENT = "PulseOps health check"

# Metric names, one set per check: http.up:<name> is 1 or 0; http.down:<name> counts failed checks in a row.
UP, DOWN, LATENCY, STATUS = "http.up:", "http.down:", "http.latency_ms:", "http.status:"


@dataclass(frozen=True)
class Check:
    name: str
    url: str


def parse_checks(spec: str) -> Tuple[Check, ...]:
    """'name=url,url,...' -> checks. A check without a name is named after its host."""
    checks: List[Check] = []
    for item in (part.strip() for part in spec.split(",")):
        if not item:
            continue
        name, sep, url = item.partition("=")
        if not sep or "://" in name:  # no name given: the whole item is the URL
            name, url = "", item
        url = url.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"health check URL must start with http:// or https://: {url!r}")
        if parts.username or parts.password:
            raise ValueError("health check URLs can't contain a user name or password; they are shown in the dashboard")
        name = name.strip() or parts.hostname
        if not NAME.match(name):
            raise ValueError(f"health check name {name!r}: use letters, digits, space, . _ - (up to 40)")
        checks.append(Check(name, url))
    if len({c.name for c in checks}) != len(checks):
        raise ValueError("health check names must be unique")
    if len(checks) > MAX_CHECKS:
        raise ValueError(f"at most {MAX_CHECKS} health checks")
    return tuple(checks)


def probe(url: str, timeout_s: float) -> Tuple[Optional[int], float]:
    """(HTTP status or None when there was no answer, seconds taken)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout_s, context=ssl.create_default_context()) as response:
            response.read(READ_LIMIT)
            return response.status, time.monotonic() - start
    except urllib.error.HTTPError as exc:  # the server answered, with an error status
        return exc.code, time.monotonic() - start
    except Exception:
        return None, time.monotonic() - start


class HttpCheckSampler:
    def __init__(self, checks: Tuple[Check, ...], timeout_s: float = 5.0,
                 probe: Callable[[str, float], Tuple[Optional[int], float]] = probe) -> None:
        self.checks = checks
        self.timeout_s = timeout_s
        self._probe = probe
        self._failures: Dict[str, int] = {}
        self._pool = ThreadPoolExecutor(max_workers=min(8, max(1, len(checks))), thread_name_prefix="http-check")

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        values: Dict[str, float] = {}
        results = self._pool.map(lambda c: (c, self._probe(c.url, self.timeout_s)), self.checks)
        for check, (status, took) in results:
            up = status is not None and 200 <= status < 400
            failures = 0 if up else self._failures.get(check.name, 0) + 1
            values[UP + check.name] = 1.0 if up else 0.0
            values[DOWN + check.name] = float(failures)
            if status is not None:
                values[STATUS + check.name] = float(status)
                values[LATENCY + check.name] = took * 1000
            if failures == 1:
                log.warning("health check %s is failing (%s)", check.name, status or "no answer")
            elif not failures and self._failures.get(check.name):
                log.info("health check %s is answering again", check.name)
            self._failures[check.name] = failures
        return values
