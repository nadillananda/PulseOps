"""Synthetic metrics for the demo mode (`pulseops run --simulate`).

The fake machine has recurring problems so the rules and their likely causes get exercised:

- a memory leak in "node api-server.js" that climbs from 50% to 99% and restarts (~27 min);
- a 90-second API slow-down every 10 minutes, worst on POST /api/checkout;
- a CPU burst every 20 minutes from a 4-minute "python report.py" job;
- connections from "checkout-api" piling up to the database limit every 15 minutes;
- the "payments" health check failing for 2 minutes every 30, and Redis memory creeping to its limit.
"""
from __future__ import annotations

import math
import random
import time
from typing import Dict, List, Optional

from pulseops.collectors.http_check import DOWN, LATENCY, STATUS, UP, Check
from pulseops.collectors.processes import AppTracker, Proc, Scan, rows_to_store
from pulseops.store import Store


DEMO_CHECKS = (Check("shop", "https://shop.example.com/health"), Check("payments", "https://payments.example.com/health"))


class SimulatedSampler:
    LEAK_START = 50.0
    LEAK_RATE = 0.03  # percent per second
    LEAK_CYCLE_S = (99.0 - LEAK_START) / LEAK_RATE
    SPIKE_EVERY_S, SPIKE_START_S, SPIKE_LEN_S = 600, 480, 90
    BURST_EVERY_S, BURST_START_S, BURST_LEN_S, BURST_RAMP_S = 1200, 600, 270, 30
    PILEUP_EVERY_S, PILEUP_START_S, PILEUP_RAMP_S, PILEUP_HOLD_S = 900, 120, 240, 120
    BURST_CPU = 95.0
    OUTAGE_EVERY_S, OUTAGE_START_S, OUTAGE_LEN_S = 1800, 1320, 120
    REDIS_CYCLE_S = 1800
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

    def leak_percent(self, t: float) -> float:
        """How far the leak has pushed memory up, in percent of RAM, at time t."""
        return self.LEAK_RATE * ((t - self.anchor) % self.LEAK_CYCLE_S)

    def burst(self, t: float) -> float:
        """CPU burst from the report job: 0 when idle, 1 at full load."""
        phase = (t - self.anchor) % self.BURST_EVERY_S - self.BURST_START_S
        if not 0 <= phase < self.BURST_LEN_S:
            return 0.0
        return min(1.0, phase / self.BURST_RAMP_S, (self.BURST_LEN_S - phase) / self.BURST_RAMP_S)

    def burst_started(self, t: float) -> float:
        cycle = (t - self.anchor) // self.BURST_EVERY_S
        return self.anchor + cycle * self.BURST_EVERY_S + self.BURST_START_S

    def cpu_base(self, t: float) -> float:
        return 28 + 10 * math.sin(t / 40)

    def cpu(self, t: float) -> float:
        """Machine CPU without noise: the usual load, pushed to ~95 % during a burst."""
        b = self.burst(t)
        return self.cpu_base(t) * (1 - b) + self.BURST_CPU * b

    def pileup(self, t: float) -> float:
        """Connections held by checkout-api: ramps 0 -> 1, holds, then they are released."""
        phase = (t - self.anchor) % self.PILEUP_EVERY_S - self.PILEUP_START_S
        if not 0 <= phase < self.PILEUP_RAMP_S + self.PILEUP_HOLD_S:
            return 0.0
        return min(1.0, phase / self.PILEUP_RAMP_S)

    def sample(self, ts: Optional[float] = None) -> Dict[str, float]:
        t = time.time() if ts is None else ts
        noise = self._rng.gauss
        since = t - self.anchor

        mem = self.LEAK_START + self.leak_percent(t) + noise(0, 0.4)

        # 0 outside the slow-down, rising to 1 at its midpoint.
        phase = since % self.SPIKE_EVERY_S - self.SPIKE_START_S
        bump = math.sin(math.pi * phase / self.SPIKE_LEN_S) if 0 <= phase < self.SPIKE_LEN_S else 0.0
        pile = self.pileup(t)
        p95 = max(5.0, 140 * (1 + 5 * bump) + noise(0, 9))
        connections = round(min(self.DB_MAX_CONNECTIONS,
                                38 + 6 * math.sin(t / 70) + 10 * bump + 60 * pile + noise(0, 1.5)))
        active = round(connections * (0.25 + 0.5 * max(bump, pile)))

        metrics = {
            "cpu.percent": _clamp(self.cpu(t) + noise(0, 4 * (1 - self.burst(t)) + 1.5)),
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
            "db.connections_idle_in_tx": float(round(1 + 6 * bump + 20 * pile)),
            "db.connections_waiting": float(round(8 * bump)),
            "db.max_connections": float(self.DB_MAX_CONNECTIONS),
            "db.connections_percent": 100 * connections / self.DB_MAX_CONNECTIONS,
        }
        # The checkout route is the one that slows down during a spike.
        for route, base, spike in self.ROUTES:
            metrics[f"api.route_p95_ms:{route}"] = max(1.0, base * (1 + spike * bump) + noise(0, base * 0.06))
        # ...and the checkout service is the one that grabs extra connections.
        clients = {
            "checkout-api - app@10.0.0.12": 16 + 3 * math.sin(t / 70) + 7 * bump + 56 * pile,
            "order-worker - app@10.0.0.13": 12 + 3 * math.sin(t / 70) + 3 * bump + 4 * pile,
            "admin-panel - admin@10.0.0.20": 6.0,
            "psql - dba@local": 2.0,
        }
        for label, count in clients.items():
            metrics[f"db.clients:{label}"] = float(max(0, round(count + noise(0, 0.5))))
        metrics.update(self._services(t, bump))
        return metrics

    def _services(self, t: float, bump: float) -> Dict[str, float]:
        noise = self._rng.gauss
        out: Dict[str, float] = {}
        down = 0 <= (t - self.anchor) % self.OUTAGE_EVERY_S - self.OUTAGE_START_S < self.OUTAGE_LEN_S
        for check, base, up in (("shop", 120.0, True), ("payments", 80.0, not down)):
            out[UP + check], out[DOWN + check] = (1.0, 0.0) if up else (0.0, 2.0)
            out[STATUS + check] = 200.0 if up else 503.0
            out[LATENCY + check] = max(5.0, base * (1 + 4 * bump) + noise(0, base * 0.08))
        memory = 55 + 40 * ((t - self.anchor) % self.REDIS_CYCLE_S) / self.REDIS_CYCLE_S
        out.update({
            "redis.up": 1.0, "redis.unreachable": 0.0,
            "redis.used_memory_mb": memory / 100 * 1024, "redis.maxmemory_mb": 1024.0, "redis.memory_percent": memory,
            "redis.connected_clients": float(round(40 + 8 * math.sin(t / 90))), "redis.maxclients": 10000.0,
            "redis.clients_percent": (40 + 8 * math.sin(t / 90)) / 100, "redis.blocked_clients": 0.0,
            "redis.ops_per_sec": max(0.0, 1500 + 300 * math.sin(t / 60) + noise(0, 60)),
            "redis.evicted_per_s": max(0.0, (memory - 90) * 2),
        })
        return out

    def backfill(self, store: Store, seconds: float, interval: float, now: Optional[float] = None) -> None:
        """Write history ending at `now` so charts and forecasts have data straight away."""
        end = time.time() if now is None else now
        rows = []
        t = end - seconds
        while t < end:
            rows.extend((t, name, value) for name, value in self.sample(t).items())
            t += interval
        store.insert_many(rows)


class SimulatedProcessSampler:
    """Fake apps for the demo. "node api-server.js" causes 90 % of the system's memory leak and
    restarts with it; the other apps hold steady."""

    TOTAL_MB = 16384.0
    LEAKER = "node api-server.js"
    LEAK_SHARE = 0.9
    UNREADABLE = 18  # pretend some processes belong to other users
    # (app, process name, process count, MB, CPU %)
    APPS = (
        ("Google Chrome", "Google Chrome Helper", 41, 2300, 6.2),
        ("Docker", "com.docker.backend", 6, 1900, 1.1),
        ("Visual Studio Code", "Code Helper", 14, 1100, 2.4),
        ("postgres", "postgres", 12, 800, 0.7),
        ("Slack", "Slack Helper", 7, 520, 0.8),
        ("python worker.py", "python3", 1, 210, 3.1),
        ("nginx.service", "nginx", 5, 60, 0.3),
        (LEAKER, "node", 1, 300, 4.0),
    )

    def __init__(self, system: SimulatedSampler, seed: int = 11) -> None:
        self.system = system
        self._rng = random.Random(seed)

    def scan(self, ts: Optional[float] = None) -> Scan:
        t = time.time() if ts is None else ts
        noise = self._rng.gauss
        leak_pct = self.system.leak_percent(t)
        since = t - self.system.anchor
        restarted = self.system.anchor + (since // self.system.LEAK_CYCLE_S) * self.system.LEAK_CYCLE_S
        procs: List[Proc] = []
        for index, (app, name, count, mb, cpu) in enumerate(self.APPS):
            if app == self.LEAKER:
                rss = mb + self.LEAK_SHARE * leak_pct / 100 * self.TOTAL_MB + noise(0, 3)
                started = restarted
            else:
                rss = mb * (1 + noise(0, 0.003))
                started = self.system.anchor - 3 * 86400 + index * 60
            app_cpu = max(0.0, cpu + noise(0, cpu * 0.15))
            for i in range(count):
                part = 0.4 if count > 1 and i == 0 else (0.6 / (count - 1) if count > 1 else 1.0)
                procs.append(Proc(pid=1000 + index * 100 + i, name=name if i == 0 or count == 1 else f"{name} {i}",
                                  app=app, rss_mb=rss * part, cpu_percent=app_cpu * part, started_ts=started + i,
                                  user="demo"))
        burst = self.system.burst(t)
        if burst > 0:  # the report job only exists while it runs
            job_cpu = burst * (self.system.BURST_CPU - self.system.cpu_base(t)) + noise(0, 1)
            procs.append(Proc(pid=4242, name="python3", app="python report.py", rss_mb=180 + 240 * burst,
                              cpu_percent=max(0.0, job_cpu), started_ts=self.system.burst_started(t), user="demo"))
        used = (self.system.LEAK_START + leak_pct) / 100 * self.TOTAL_MB
        machine_cpu = _clamp(self.system.cpu(t) + noise(0, 2))
        return Scan(t, self.TOTAL_MB, used, machine_cpu, procs, self.UNREADABLE)

    def backfill(self, store: Store, tracker: AppTracker, seconds: float, interval: float,
                 now: Optional[float] = None) -> None:
        end = time.time() if now is None else now
        t = end - seconds
        while t < end:
            snapshot = tracker.add(self.scan(t))
            store.insert_app_samples(snapshot.ts, rows_to_store(snapshot))
            t += interval


def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
