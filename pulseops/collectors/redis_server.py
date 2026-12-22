"""Redis: memory against maxmemory, clients against maxclients, throughput and evictions.

The URL comes from PULSEOPS_REDIS_URL (environment or .env), never the command line. Only INFO and PING
are sent, so the account can be limited to those two commands (see docs/SECURITY.md).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

from pulseops.collectors.database import redact_url

log = logging.getLogger("pulseops.collectors.redis")

MB = 1024 * 1024


class RedisSampler:
    def __init__(self, url: str, connect: Optional[Callable[[], Any]] = None, timeout_s: float = 5) -> None:
        if urlsplit(url).scheme not in ("redis", "rediss"):
            raise ValueError("PULSEOPS_REDIS_URL must start with redis:// or rediss://")
        self.safe_url = redact_url(url)
        self._connect = connect or _driver(url, timeout_s)
        self._client: Any = None
        self._failing = False
        self._last_evicted: Optional[float] = None
        self._last_ts: Optional[float] = None

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        try:
            if self._client is None:
                self._client = self._connect()
            info = self._client.info()
        except Exception as exc:
            self._client = None
            if not self._failing:  # once per outage
                log.warning("cannot read %s: %s", self.safe_url, type(exc).__name__)
            self._failing = True
            return {"redis.up": 0.0, "redis.unreachable": 1.0}
        if self._failing:
            log.info("connected to %s again", self.safe_url)
        self._failing = False
        return {**self._read(info, time.time() if ts is None else ts), "redis.up": 1.0, "redis.unreachable": 0.0}

    def _read(self, info: Dict[str, Any], ts: float) -> Dict[str, float]:
        num = lambda key: float(info.get(key) or 0)  # noqa: E731
        values = {
            "redis.connected_clients": num("connected_clients"),
            "redis.blocked_clients": num("blocked_clients"),
            "redis.used_memory_mb": num("used_memory") / MB,
            "redis.ops_per_sec": num("instantaneous_ops_per_sec"),
        }
        maxclients = num("maxclients")
        if maxclients > 0:
            values["redis.maxclients"] = maxclients
            values["redis.clients_percent"] = 100 * values["redis.connected_clients"] / maxclients
        maxmemory = num("maxmemory")
        if maxmemory > 0:  # 0 = no limit, so there is nothing to run out of
            values["redis.maxmemory_mb"] = maxmemory / MB
            values["redis.memory_percent"] = 100 * num("used_memory") / maxmemory
        evicted = num("evicted_keys")
        if self._last_evicted is not None and self._last_ts is not None and ts > self._last_ts:
            values["redis.evicted_per_s"] = max(0.0, evicted - self._last_evicted) / (ts - self._last_ts)
        self._last_evicted, self._last_ts = evicted, ts
        return values


def _driver(url: str, timeout_s: float) -> Callable[[], Any]:
    try:
        import redis
    except ImportError:
        raise RuntimeError("Redis monitoring needs a driver: pip install 'pulseops[redis]'") from None
    # No client name: CLIENT SETNAME would need more than the INFO + PING the docs grant.
    return lambda: redis.Redis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s)
