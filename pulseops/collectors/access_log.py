"""API latency from an access log: follow the file, parse each request, aggregate.

Line formats (`auto` detects each line):
  json    {"method":"GET","path":"/users/7","status":200,"duration_ms":41}
  logfmt  method=GET path=/users/7 status=200 duration=41ms
  access  ... "GET /users/7 HTTP/1.1" 200 512 "-" "curl/8" 0.041   (nginx/Apache)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

from pulseops.store import Store

log = logging.getLogger("pulseops.collectors.access_log")

# Parsing

_TO_MS = {"ns": 1e-6, "us": 1e-3, "µs": 1e-3, "μs": 1e-3, "ms": 1.0, "s": 1000.0}
_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ns|us|µs|μs|ms|s)?\s*$")

# (field name, unit baked into the name; None = use the configured default unit)
_LATENCY_FIELDS: Tuple[Tuple[str, Optional[str]], ...] = (
    ("latency_ms", "ms"), ("duration_ms", "ms"), ("response_time_ms", "ms"), ("elapsed_ms", "ms"),
    ("request_time_ms", "ms"), ("took_ms", "ms"), ("rt_ms", "ms"),
    ("latency_us", "us"), ("duration_us", "us"), ("latency_ns", "ns"), ("duration_ns", "ns"),
    ("latency", None), ("duration", None), ("response_time", None), ("elapsed", None),
    ("request_time", None), ("rt", None), ("took", None), ("time_taken", None),
)
_STATUS_FIELDS = ("status", "status_code", "http_status", "response_status", "code")
_PATH_FIELDS = ("path", "uri", "url", "request_uri", "endpoint", "route")
_METHOD_FIELDS = ("method", "verb", "request_method")

_ID_SEGMENT = re.compile(
    r"^(?:\d+|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{12,})$"
)
_LOGFMT_RE = re.compile(r'([\w.\-]+)=("(?:[^"\\]|\\.)*"|\S*)')
_ACCESS_RE = re.compile(r'"(?P<method>[A-Z]+) (?P<path>\S+)(?: [^"]*)?" (?P<status>\d{3})')
_ACCESS_KV_RE = re.compile(
    r"\b(?:rt|request_time|duration|latency|time_taken)=(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|s)?(?=\s|$|\")")
_ACCESS_TRAILING_RE = re.compile(r'"\s+(\d+(?:\.\d+)?)$')  # number right after a closing quote


@dataclass(frozen=True)
class Request:
    latency_ms: float
    status: Optional[int]
    route: str  # "GET /users/:id"


def normalize_path(path: str) -> str:
    """Strip query/host and collapse ids so /users/7 and /users/8 share one route."""
    path = path.split("?", 1)[0].split("#", 1)[0]
    if "://" in path:
        path = "/" + path.split("://", 1)[1].partition("/")[2]
    segments = [":id" if _ID_SEGMENT.match(s) else s for s in path.split("/")]
    return "/".join(segments) or "/"


def _to_ms(value: Any, unit: Optional[str], default_unit: str) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number, suffix = float(value), None
    elif isinstance(value, str):
        m = _DURATION_RE.match(value)
        if not m:
            return None
        number, suffix = float(m.group(1)), m.group(2)
    else:
        return None
    ms = number * _TO_MS[suffix or unit or default_unit]
    return ms if ms >= 0 else None


def _first(fields: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if fields.get(name) not in (None, ""):
            return fields[name]
    return None


def _build(fields: Mapping[str, Any], default_unit: str) -> Optional[Request]:
    fields = {str(k).lower(): v for k, v in fields.items()}
    latency = None
    for name, unit in _LATENCY_FIELDS:
        if name in fields:
            latency = _to_ms(fields[name], unit, default_unit)
            if latency is not None:
                break
    if latency is None:
        return None

    status: Optional[int] = None
    raw = _first(fields, _STATUS_FIELDS)
    try:
        status = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        status = None

    method = _first(fields, _METHOD_FIELDS)
    path = _first(fields, _PATH_FIELDS)
    request_line = fields.get("request")
    if (path is None or method is None) and isinstance(request_line, str) and " " in request_line:
        parts = request_line.split()
        method = method or parts[0]
        path = path or (parts[1] if len(parts) > 1 else None)
    route = normalize_path(str(path)) if path else "(unknown)"
    if method:
        route = f"{str(method).upper()} {route}"
    return Request(latency_ms=latency, status=status, route=route)


def _parse_access(line: str, default_unit: str) -> Optional[Request]:
    m = _ACCESS_RE.search(line)
    if not m:
        return None
    fields: Dict[str, Any] = {"method": m["method"], "path": m["path"], "status": m["status"]}
    kv = _ACCESS_KV_RE.search(line)
    if kv:
        fields["latency"] = kv.group(1) + (kv.group(2) or "")
    else:
        # nginx: ... "referer" "user-agent" <request_time>. Requiring a quote right before the
        # number avoids mistaking the response-size field of the common log format for latency.
        tail = _ACCESS_TRAILING_RE.search(line.rstrip())
        if tail:
            fields["latency"] = tail.group(1)
    return _build(fields, default_unit)


def parse_line(line: str, fmt: str = "auto", default_unit: str = "ms") -> Optional[Request]:
    """Parse one log line; returns None if it has no usable latency."""
    line = line.strip()
    if not line:
        return None
    if fmt == "auto":
        if line.startswith("{"):
            fmt = "json"
        elif _ACCESS_RE.search(line):
            fmt = "access"
        else:
            fmt = "logfmt"
    try:
        if fmt == "json":
            obj = json.loads(line)
            return _build(obj, default_unit) if isinstance(obj, dict) else None
        if fmt == "access":
            return _parse_access(line, default_unit)
        pairs = {k: v.strip('"') for k, v in _LOGFMT_RE.findall(line)}
        return _build(pairs, default_unit)
    except (ValueError, TypeError):
        return None


# Tailing

class LogTailer:
    """Follows a file like `tail -F`, surviving rotation and truncation.

    A file that exists at start-up is read from its end, so old history is not replayed.
    A file that appears later, or the new file after rotation, is read from the beginning.
    """

    MAX_READ = 8 * 1024 * 1024

    def __init__(self, path: str) -> None:
        self.path = os.path.expanduser(path)
        self._fh = None
        self._ino: Optional[int] = None
        self._buf = b""
        self._opened_before = False

    def close(self) -> None:
        if self._fh:
            self._fh.close()
        self._fh = None

    def _open(self, from_end: bool) -> None:
        self._fh = open(self.path, "rb")
        self._ino = os.fstat(self._fh.fileno()).st_ino
        if from_end:
            self._fh.seek(0, os.SEEK_END)
        self._buf = b""
        self._opened_before = True

    def poll(self) -> List[str]:
        """Return complete lines written since the previous call."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            self.close()
            self._opened_before = True  # whenever it reappears, read it from the start
            return []

        if self._fh is None:
            self._open(from_end=not self._opened_before)
        elif st.st_ino != self._ino:  # rotated: finish the old file, then follow the new one
            pending = self._buf + self._fh.read()
            self.close()
            self._open(from_end=False)
            self._buf = pending
        elif st.st_size < self._fh.tell():  # truncated in place
            self._fh.seek(0)
            self._buf = b""

        self._buf += self._fh.read(self.MAX_READ)
        *complete, self._buf = self._buf.split(b"\n")
        return [raw.decode("utf-8", errors="replace") for raw in complete]


# Aggregation

def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile (q in 0..100) of an ascending list."""
    if not sorted_values:
        raise ValueError("empty")
    k = (len(sorted_values) - 1) * q / 100.0
    lo = int(k)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (k - lo)


class LatencyAggregator:
    """Request statistics over a rolling window.

    Latency and error metrics need at least `min_samples` requests in the window:
    a gap in the chart is more honest than the p95 of a single request.
    """

    def __init__(self, window_s: float = 30.0, min_samples: int = 5, max_routes: int = 5) -> None:
        self.window_s = window_s
        self.min_samples = min_samples
        self.max_routes = max_routes
        self._window: Deque[Tuple[float, Request]] = deque()

    def add(self, req: Request, ts: float) -> None:
        self._window.append((ts, req))

    def flush(self, now: float) -> Dict[str, float]:
        cutoff = now - self.window_s
        while self._window and self._window[0][0] < cutoff:
            self._window.popleft()
        reqs = [r for _, r in self._window]
        out: Dict[str, float] = {"api.requests_per_s": len(reqs) / self.window_s}
        if len(reqs) < self.min_samples:
            return out

        lat = sorted(r.latency_ms for r in reqs)
        out["api.latency_p50_ms"] = percentile(lat, 50)
        out["api.latency_p95_ms"] = percentile(lat, 95)
        out["api.latency_p99_ms"] = percentile(lat, 99)
        with_status = [r for r in reqs if r.status is not None]
        if with_status:
            out["api.error_percent"] = 100.0 * sum(r.status >= 500 for r in with_status) / len(with_status)

        by_route: Dict[str, List[float]] = defaultdict(list)
        for r in reqs:
            by_route[r.route].append(r.latency_ms)
        busiest = sorted(by_route.items(), key=lambda kv: len(kv[1]), reverse=True)[: self.max_routes]
        for route, values in busiest:
            if len(values) >= self.min_samples:
                out[f"api.route_p95_ms:{route}"] = percentile(sorted(values), 95)
        return out


async def log_loop(
    store: Store,
    tailer: LogTailer,
    aggregator: LatencyAggregator,
    flush_interval: float,
    fmt: str = "auto",
    default_unit: str = "ms",
    poll_s: float = 0.5,
) -> None:
    """Tail the log forever; every ``flush_interval`` seconds write the aggregate metrics."""
    parsed = skipped = 0
    warned = False
    next_flush = time.time() + flush_interval
    log.info("tailing %s (format=%s, unit=%s)", tailer.path, fmt, default_unit)
    while True:
        try:
            now = time.time()
            for line in tailer.poll():
                req = parse_line(line, fmt, default_unit)
                if req:
                    aggregator.add(req, now)
                    parsed += 1
                elif line.strip():
                    skipped += 1
            if not warned and parsed == 0 and skipped >= 50:
                warned = True
                log.warning("read %d lines from %s but none had a recognizable latency field; "
                            "check --log-format / --latency-unit", skipped, tailer.path)
            if now >= next_flush:
                store.insert_metrics(now, aggregator.flush(now))
                next_flush = now + flush_interval
        except Exception:
            log.exception("log tailing failed")
        await asyncio.sleep(poll_s)
