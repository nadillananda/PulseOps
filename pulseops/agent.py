"""`pulseops agent`: send this machine's system metrics to a PulseOps server.

The token comes from PULSEOPS_AGENT_TOKEN (environment or .env), never the command line. Samples are
kept while the server can't be reached (up to an hour) and sent when it is back.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Callable, Deque, Dict, Optional, Tuple
from urllib.parse import urlsplit

from pulseops.agents import METRICS

log = logging.getLogger("pulseops.agent")

BATCH = 100  # samples per request: well under the server's 64 KB body limit
MAX_BYTES = 60 * 1024
KEEP_S = 3600  # how long samples are kept while the server is unreachable
MAX_BACKOFF_S = 300.0
TIMEOUT_S = 10

Post = Callable[[str, bytes, Dict[str, str]], int]


def check_server(url: str) -> str:
    """https:// anywhere; plain http:// only to this machine, since the token would travel in the clear."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("--server must be a URL such as https://ops.example.com")
    if parts.scheme == "http" and not _loopback(parts.hostname):
        raise ValueError("use https:// for a server on another machine; the agent's token must not travel in the clear")
    return url.rstrip("/")


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def platform_name() -> str:
    return sys.platform if sys.platform in ("darwin", "linux", "win32") else "other"


def post(url: str, body: bytes, headers: Dict[str, str]) -> int:
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S, context=ssl.create_default_context()) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


class AgentClient:
    def __init__(self, server: str, token: str, sampler, interval: float = 5.0, send_every: float = 15.0,
                 post: Post = post, clock: Callable[[], float] = time.time) -> None:
        if not token:
            raise ValueError("set PULSEOPS_AGENT_TOKEN (in the environment or .env) to the token from the Hosts page")
        self.url = check_server(server) + "/api/agents/ingest"
        self.token = token
        self.sampler = sampler
        self.interval = interval
        self.send_every = send_every
        self.post = post
        self.clock = clock
        self.buffer: Deque[dict] = deque(maxlen=int(KEEP_S / interval) + 1)
        self.failures = 0
        self.rejected = False

    def collect(self) -> None:
        values = self.sampler.sample()
        self.buffer.append({"ts": self.clock(), "metrics": {k: v for k, v in values.items() if k in METRICS}})

    def flush(self) -> bool:
        """Send everything buffered, oldest first. False when the server didn't take it."""
        while self.buffer:
            batch, body = self._batch()
            try:
                status = self.post(self.url, body, {"Content-Type": "application/json", "User-Agent": "PulseOps agent",
                                                    "Authorization": f"Bearer {self.token}"})
            except Exception as exc:
                return self._failed(f"can't reach the server ({type(exc).__name__})")
            if status in (401, 403):
                if not self.rejected:
                    log.error("the server refused this agent (%s): check PULSEOPS_AGENT_TOKEN, or switch the host "
                              "back on in the Hosts page", status)
                self.rejected = True
                return self._failed(None)
            if status == 422:  # the server won't ever take these; don't retry them forever
                log.error("the server refused %d samples as invalid; dropping them", batch)
                for _ in range(batch):
                    self.buffer.popleft()
                continue
            if status >= 300:
                return self._failed(f"the server answered {status}")
            for _ in range(batch):
                self.buffer.popleft()
        if self.failures or self.rejected:
            log.info("sending again")
        self.failures, self.rejected = 0, False
        return True

    def _batch(self) -> Tuple[int, bytes]:
        count = min(BATCH, len(self.buffer))
        while True:
            body = json.dumps({"platform": platform_name(), "samples": [self.buffer[i] for i in range(count)]}).encode()
            if len(body) <= MAX_BYTES or count == 1:
                return count, body
            count //= 2

    def _failed(self, why: Optional[str]) -> bool:
        if why and self.failures == 0:
            log.warning("%s; keeping samples and trying again", why)
        self.failures += 1
        return False

    def next_send_in(self) -> float:
        """Back off while the server is unreachable: 15 s, 30 s, 60 s ... up to 5 minutes."""
        return min(MAX_BACKOFF_S, self.send_every * (2 ** min(self.failures, 8)))

    def run(self, sleep: Callable[[float], None] = time.sleep) -> None:
        log.info("sending to %s every %.0f s", self.url.rsplit("/api/", 1)[0], self.send_every)
        next_send = time.monotonic()
        try:
            while True:
                self.collect()
                if time.monotonic() >= next_send:
                    self.flush()
                    next_send = time.monotonic() + self.next_send_in()
                sleep(self.interval)
        except KeyboardInterrupt:
            self.flush()
