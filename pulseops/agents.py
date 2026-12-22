"""Remote agents: other machines that send their system metrics to this PulseOps.

Each agent has a name and a token. Only the token's sha256 is stored, like session tokens. An agent's
metrics are stored as "agent:<name>/<metric>", and each agent gets its own CPU, memory and disk rules
plus a "stopped reporting" incident.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
import secrets
import time
from dataclasses import replace
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from pulseops.db import Database
from pulseops.predictors import DEFAULT_RULES, MEMORY_PRESSURE, AnyRule, Rule

log = logging.getLogger("pulseops.agents")

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
PREFIX = "agent:"
DOWN = "down"  # metric written by the server: 1 while the agent is silent
OFFLINE_AFTER_S = 90.0
MIN_GAP_S = 1.0  # an agent may send at most once a second
MAX_SAMPLE_AGE_S = 3600.0  # older samples (a long outage) are dropped, not back-filled
MAX_CLOCK_AHEAD_S = 60.0
SOURCE = "hosts"

# The only metrics an agent may send. Anything else is refused, so an agent can't write other metrics.
METRICS = frozenset({
    "cpu.percent", "mem.percent", "mem.available_mb", "swap.percent", "disk.percent", "disk.used_gb",
    "disk.total_gb", "net.sent_kbps", "net.recv_kbps", "load.1m", "mem.pressure", "mem.pressure_level",
})
PLATFORMS = frozenset({"darwin", "linux", "win32", "other"})


class AgentError(ValueError):
    pass


def metric(name: str, key: str) -> str:
    return f"{PREFIX}{name}/{key}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_name(name: str) -> str:
    if not NAME.match(name or ""):
        raise AgentError("Host names are 1-40 letters, digits, . _ - and start with a letter or digit.")
    return name


class Agents:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.version = 0  # bumped on every change, so the rules are rebuilt

    def list(self) -> List[dict]:
        return self.db.all("SELECT id, name, platform, created_ts, created_by, last_seen_ts, last_ip, enabled"
                           " FROM agents ORDER BY name COLLATE NOCASE")

    def get(self, agent_id: int) -> Optional[dict]:
        return next((a for a in self.list() if a["id"] == agent_id), None)

    def create(self, name: str, by: str, now: Optional[float] = None) -> Tuple[dict, str]:
        """Returns (agent, token). The token is shown once; only its hash is kept."""
        check_name(name)
        if self.db.one("SELECT id FROM agents WHERE name = ? COLLATE NOCASE", (name,)):
            raise AgentError("A host with that name already exists.")
        token = secrets.token_urlsafe(32)
        cur = self.db.execute(
            "INSERT INTO agents (name, token_hash, created_ts, created_by, enabled) VALUES (?, ?, ?, ?, 1)",
            (name, token_hash(token), time.time() if now is None else now, by))
        self.version += 1
        return self.get(int(cur.lastrowid)), token

    def new_token(self, agent_id: int) -> str:
        token = secrets.token_urlsafe(32)
        self.db.execute("UPDATE agents SET token_hash = ? WHERE id = ?", (token_hash(token), agent_id))
        return token

    def set_enabled(self, agent_id: int, enabled: bool) -> None:
        self.db.execute("UPDATE agents SET enabled = ? WHERE id = ?", (int(enabled), agent_id))
        self.version += 1

    def delete(self, agent_id: int) -> None:
        self.db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        self.version += 1

    def by_token(self, token: str) -> Optional[dict]:
        if not token or len(token) > 128:
            return None
        return self.db.one("SELECT id, name, platform, enabled, last_seen_ts FROM agents WHERE token_hash = ?",
                           (token_hash(token),))

    def seen(self, agent_id: int, ip: str, platform: str, now: float) -> None:
        row = self.db.one("SELECT platform FROM agents WHERE id = ?", (agent_id,))
        self.db.execute("UPDATE agents SET last_seen_ts = ?, last_ip = ?, platform = ? WHERE id = ?",
                        (now, ip[:64], platform, agent_id))
        if row and row["platform"] != platform:
            self.version += 1  # macOS hosts get the memory-pressure rule


def clean_samples(samples: Sequence[Mapping], now: float) -> Tuple[List[Tuple[float, Dict[str, float]]], int]:
    """Keep samples with a sensible time and only allowed, finite values. Returns (kept, dropped)."""
    kept, dropped = [], 0
    for sample in samples:
        ts, values = sample["ts"], sample["metrics"]
        if not now - MAX_SAMPLE_AGE_S <= ts <= now + MAX_CLOCK_AHEAD_S:
            dropped += 1
            continue
        unknown = set(values) - METRICS
        if unknown:
            raise AgentError(f"Unknown metric: {sorted(unknown)[0][:60]}")
        good = {k: float(v) for k, v in values.items() if math.isfinite(v) and abs(v) <= 1e12}
        if good:
            kept.append((min(ts, now), good))
        else:
            dropped += 1
    return kept, dropped


def host_rules(agents: Sequence[Mapping]) -> List[AnyRule]:
    """Each enabled agent gets the CPU, memory and disk rules, renamed to its metrics, plus going silent."""
    base = {r.kind: r for r in DEFAULT_RULES}
    out: List[AnyRule] = []
    for agent in agents:
        if not agent["enabled"]:
            continue
        name = agent["name"]
        for kind in ("cpu_overload", "disk_full"):
            rule = base[kind]
            out.append(replace(rule, kind=f"{kind}@{name}", title=f"{rule.title} on {name}",
                               metric=metric(name, rule.metric), source=SOURCE))
        if agent["platform"] == "darwin":  # macOS: memory pressure, as on this machine
            out.append(replace(MEMORY_PRESSURE, kind=f"memory_exhaustion@{name}",
                               title=f"Memory exhaustion on {name}", metric=metric(name, MEMORY_PRESSURE.metric),
                               level_metric=metric(name, MEMORY_PRESSURE.level_metric), source=SOURCE))
        else:
            rule = base["memory_exhaustion"]
            out.append(replace(rule, kind=f"memory_exhaustion@{name}", title=f"Memory exhaustion on {name}",
                               metric=metric(name, rule.metric), source=SOURCE))
        out.append(Rule(f"host_down@{name}", f"{name} stopped reporting", metric(name, DOWN), 1.0,
                        window_s=10 * 60, horizon_s=0, bucket_s=0, forecast=False, unit="", source=SOURCE,
                        latest_only=True, note=f"no data for over {OFFLINE_AFTER_S:.0f} s"))
    return out


async def watch_agents(store, agents: Agents, engine, interval: float = 15.0) -> None:
    """Mark silent agents as down and keep each agent's rules current."""
    version = None
    while True:
        try:
            now = time.time()
            current = agents.list()
            if agents.version != version:
                version = agents.version
                engine.set_host_rules(host_rules(current))
            values = {}
            for agent in current:
                if agent["enabled"] and agent["last_seen_ts"] is not None:
                    values[metric(agent["name"], DOWN)] = float(now - agent["last_seen_ts"] > OFFLINE_AFTER_S)
                elif agent["enabled"]:
                    values[metric(agent["name"], DOWN)] = 0.0  # never connected yet: not "stopped"
            if values:
                store.insert_metrics(now, values)
        except Exception:
            log.exception("agent watch failed")
        await asyncio.sleep(interval)
