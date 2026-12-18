"""Synthetic metrics for the demo mode (`pulseops run --simulate`).

The fake machine has three recurring problems so every rule gets exercised:
a memory leak that climbs from 50% to 99% and restarts, a 90-second API slow-down
every 10 minutes, and a database connection pool that fills up during the slow-down.
"""
from __future__ import annotations

import math
import random
import time
from typing import Dict, Optional

from pulseops.store import Store


class SimulatedSampler:
    LEAK_START = 50.0
    LEAK_RATE = 0.03  # percent per second
    LEAK_CYCLE_S = (99.0 - LEAK_START) / LEAK_RATE
    SPIKE_EVERY_S, SPIKE_START_S, SPIKE_LEN_S = 600, 480, 90
    DB_MAX_CONNECTIONS = 100

    # (route, normal p95 in ms, how much it grows during a spike)
    ROUTES = (
        ("POST /api/checkout", 210, 7),
        ("GET /api/products", 95, 2),
        ("GET /api/products/:id", 60, 2),
        ("GET /api/cart", 45, 1),
        ("POST /api/login", 130, 1),
    )

    def __init__(self, anchor: float, seed: int = 7) -> None:
        self.anchor = anchor  # the moment the leak starts
        self._rng = random.Random(seed)

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        t = time.time() if ts is None else ts
        noise = self._rng.gauss
        since = t - self.anchor

        mem = self.LEAK_START + self.LEAK_RATE * (since % self.LEAK_CYCLE_S) + noise(0, 0.4)

        # 0 outside the slow-down, rising to 1 at its midpoint.
        phase = since % self.SPIKE_EVERY_S - self.SPIKE_START_S
        bump = math.sin(math.pi * phase / self.SPIKE_LEN_S) if 0 <= phase < self.SPIKE_LEN_S else 0.0
        p95 = max(5.0, 140 * (1 + 5 * bump) + noise(0, 9))
        connections = round(min(self.DB_MAX_CONNECTIONS, 38 + 6 * math.sin(t / 70) + 50 * bump + noise(0, 1.5)))
        active = round(connections * (0.25 + 0.5 * bump))

        metrics = {
            "cpu.percent": _clamp(28 + 10 * math.sin(t / 40) + noise(0, 4)),
            "mem.percent": _clamp(mem),
            "mem.available_mb": max(0.0, (100 - mem) / 100 * 16384),
            "swap.percent": 4.0 + max(0.0, mem - 90) * 2,
            "disk.percent": 61.0 + noise(0, 0.05),
            "load.1m": max(0.0, 1.4 + 0.6 * math.sin(t / 55) + noise(0, 0.15)),
            "net.sent_kbps": abs(noise(120, 40)),
            "net.recv_kbps": abs(noise(300, 90)),
            "api.latency_p50_ms": max(1.0, 45 * (1 + 2 * bump) + noise(0, 3)),
            "api.latency_p95_ms": p95,
            "api.latency_p99_ms": p95 * 1.8,
            "api.requests_per_s": max(0.0, 22 + noise(0, 2)),
            "api.error_percent": max(0.0, 0.3 + 3 * bump + noise(0, 0.1)),
            "db.up": 1.0,
            "db.unreachable": 0.0,
            "db.connections": float(connections),
            "db.connections_active": float(active),
            "db.connections_idle_in_tx": float(round(1 + 6 * bump)),
            "db.connections_waiting": float(round(8 * bump)),
            "db.max_connections": float(self.DB_MAX_CONNECTIONS),
            "db.connections_percent": 100 * connections / self.DB_MAX_CONNECTIONS,
        }
        # The checkout route is the one that slows down during a spike.
        for route, base, spike in self.ROUTES:
            metrics[f"api.route_p95_ms:{route}"] = max(1.0, base * (1 + spike * bump) + noise(0, base * 0.06))
        return metrics

    def backfill(self, store: Store, seconds: float, interval: float, now: Optional[float] = None) -> None:
        """Write history ending at `now` so charts and forecasts have data straight away."""
        end = time.time() if now is None else now
        rows = []
        t = end - seconds
        while t < end:
            rows.extend((t, name, value) for name, value in self.sample(t).items())
            t += interval
        store.insert_many(rows)


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
