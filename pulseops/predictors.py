"""Incident rules and the engine that turns their findings into incidents."""
from __future__ import annotations

import asyncio
import logging
import statistics
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Tuple, Union

from pulseops.attribution import Cause, is_clear
from pulseops.forecast import Point, bucketize, forecast_threshold, humanize_seconds
from pulseops.store import Store

log = logging.getLogger("pulseops.predictors")

STALE_AFTER_S = 120.0  # data older than this is ignored rather than guessed from


@dataclass(frozen=True)
class Rule:
    """Alert when a metric is over `threshold`, or its trend will cross it within `horizon_s`."""

    kind: str
    title: str
    metric: str
    threshold: float
    window_s: float  # history used to fit the trend
    horizon_s: float  # how far ahead to warn
    bucket_s: float  # samples are averaged into buckets of this width to damp noise
    breach_s: float = 60.0  # average over this span at or above threshold = breached now
    min_r2: float = 0.6  # minimum trend fit quality; noisy series don't get forecasts
    forecast: bool = True
    unit: str = "%"
    source: str = "system"


@dataclass(frozen=True)
class AnomalyRule:
    """Alert when a metric jumps far above its own recent normal, e.g. a latency spike.

    Normal = median of the older part of the window; spread = median absolute deviation.
    The last `recent_s` average must beat all three bars: normal + k * spread,
    `min_ratio` times normal, and normal + `min_delta`.
    """

    kind: str
    title: str
    metric: str
    window_s: float = 30 * 60
    recent_s: float = 60.0
    k: float = 4.0
    min_ratio: float = 2.0
    min_delta: float = 50.0
    min_baseline_points: int = 20
    critical_ratio: float = 4.0
    unit: str = "ms"
    source: str = "api"


AnyRule = Union[Rule, AnomalyRule]

DEFAULT_RULES: Tuple[AnyRule, ...] = (
    Rule("memory_exhaustion", "Memory exhaustion", "mem.percent", 95.0,
         window_s=15 * 60, horizon_s=30 * 60, bucket_s=15),
    Rule("cpu_overload", "CPU overload", "cpu.percent", 90.0,
         window_s=10 * 60, horizon_s=10 * 60, bucket_s=15, breach_s=120, min_r2=0.7),
    Rule("disk_full", "Disk filling up", "disk.percent", 95.0,
         window_s=60 * 60, horizon_s=24 * 3600, bucket_s=60),
    AnomalyRule("api_latency_spike", "API latency spike", "api.latency_p95_ms"),
    Rule("api_latency_slo", "API latency above limit", "api.latency_p95_ms", 1000.0,
         window_s=10 * 60, horizon_s=10 * 60, bucket_s=15, breach_s=120, min_r2=0.7, unit="ms", source="api"),
    Rule("api_error_rate", "API error rate", "api.error_percent", 5.0,
         window_s=10 * 60, horizon_s=10 * 60, bucket_s=15, breach_s=120, min_r2=0.7, source="api"),
    Rule("db_connections", "Database connections near limit", "db.connections_percent", 90.0,
         window_s=15 * 60, horizon_s=30 * 60, bucket_s=15, source="database"),
    Rule("db_unreachable", "Database unreachable", "db.unreachable", 1.0,
         window_s=5 * 60, horizon_s=0, bucket_s=0, breach_s=30, forecast=False, unit="", source="database"),
)


@dataclass(frozen=True)
class Finding:
    rule: AnyRule
    severity: str  # "warning" | "critical"
    message: str
    eta_seconds: Optional[float]
    value: float


def _fmt(value: float, unit: str) -> str:
    return f"{value:.0f}{unit}" if unit == "ms" else f"{value:.1f}{unit}"


def evaluate(rule: Rule, points: Sequence[Point], now: float) -> Optional[Finding]:
    if not points or now - points[-1][0] > STALE_AFTER_S:
        return None

    recent = [v for t, v in points if t >= now - rule.breach_s]
    if recent and sum(recent) / len(recent) >= rule.threshold:
        value = sum(recent) / len(recent)
        detail = "" if not rule.unit else f": {rule.metric} is {_fmt(value, rule.unit)} " \
                                          f"(limit {_fmt(rule.threshold, rule.unit)})"
        return Finding(rule, "critical", f"{rule.title}{detail}.", 0.0, value)

    if not rule.forecast:
        return None
    fc = forecast_threshold(bucketize(points, rule.bucket_s), rule.threshold, min_r2=rule.min_r2)
    if fc is None or fc.eta_seconds > rule.horizon_s:
        return None
    severity = "critical" if fc.eta_seconds <= rule.horizon_s / 3 else "warning"
    limit = _fmt(rule.threshold, rule.unit)
    outlook = (f"the trend has reached the {limit} limit" if fc.eta_seconds < 1
               else f"projected to reach {limit} in ~{humanize_seconds(fc.eta_seconds)}")
    message = (f"{rule.title}: {rule.metric} is {_fmt(fc.current, rule.unit)} and rising "
               f"{fc.slope_per_min:.2f}{rule.unit}/min; {outlook}.")
    return Finding(rule, severity, message, fc.eta_seconds, fc.current)


def evaluate_anomaly(rule: AnomalyRule, points: Sequence[Point], now: float) -> Optional[Finding]:
    if not points or now - points[-1][0] > STALE_AFTER_S:
        return None
    recent = [v for t, v in points if t >= now - rule.recent_s]
    base = [v for t, v in points if t < now - rule.recent_s]
    if len(recent) < 2 or len(base) < rule.min_baseline_points:
        return None

    normal = statistics.median(base)
    spread = statistics.median([abs(v - normal) for v in base]) * 1.4826
    spread = max(spread, 0.1 * normal)  # a perfectly flat baseline would otherwise alert on any blip
    current = sum(recent) / len(recent)
    if current < max(normal + rule.k * spread, normal * rule.min_ratio, normal + rule.min_delta):
        return None

    ratio = current / normal if normal > 0 else float("inf")
    severity = "critical" if ratio >= rule.critical_ratio else "warning"
    usual = f", {ratio:.1f}x the usual {_fmt(normal, rule.unit)}" if normal > 0 else ""
    message = f"{rule.title}: {rule.metric} is {_fmt(current, rule.unit)}{usual}."
    return Finding(rule, severity, message, None, current)


def evaluate_rule(rule: AnyRule, points: Sequence[Point], now: float) -> Optional[Finding]:
    if isinstance(rule, AnomalyRule):
        return evaluate_anomaly(rule, points, now)
    return evaluate(rule, points, now)


class IncidentEngine:
    def __init__(
        self, store: Store, rules: Sequence[AnyRule] = DEFAULT_RULES, resolve_after_s: float = 60.0,
        attribute: Optional[Callable[[str, float], Optional[List[Cause]]]] = None,
    ) -> None:
        self.store = store
        self.rules = list(rules)
        # An incident closes only after its rule has been quiet this long, so it doesn't flap.
        self.resolve_after_s = resolve_after_s
        # (incident kind, now) -> likely causes, or None for kinds without attribution.
        self.attribute = attribute

    def run_once(self, now: Optional[float] = None) -> List[Tuple[str, str]]:
        """Evaluate every rule. Returns what changed, e.g. [("opened", "cpu_overload")]."""
        now = time.time() if now is None else now
        changes: List[Tuple[str, str]] = []
        for rule in self.rules:
            finding = evaluate_rule(rule, self.store.series(rule.metric, now - rule.window_s, now), now)
            current = self.store.open_incident(rule.kind)
            if finding and current:
                self.store.update_incident(
                    current["id"], finding.severity, finding.message, finding.eta_seconds, finding.value, now)
                self._attach_causes(current["id"], rule.kind, now)
                changes.append(("updated", rule.kind))
            elif finding:
                incident_id = self.store.create_incident(
                    rule.kind, rule.source, finding.severity, rule.title, finding.message,
                    finding.eta_seconds, finding.value, now)
                self._attach_causes(incident_id, rule.kind, now)
                changes.append(("opened", rule.kind))
            elif current and now - current["updated_ts"] >= self.resolve_after_s:
                self.store.resolve_incident(current["id"], now)
                changes.append(("resolved", rule.kind))
        return changes

    def _attach_causes(self, incident_id: int, kind: str, now: float) -> None:
        if self.attribute is None:
            return
        try:
            causes = self.attribute(kind, now)
        except Exception:
            log.exception("attribution for %s failed", kind)
            return
        if not causes:
            return
        # Once the culprit exits, a fresh look no longer sees it. Keep the clear answer we had.
        if not is_clear(causes) and is_clear([Cause.from_row(r) for r in self.store.incident_causes(incident_id)]):
            return
        self.store.set_incident_causes(incident_id, [(c.app, c.metric, c.increase, c.share) for c in causes], now)


async def predictor_loop(engine: IncidentEngine, interval: float) -> None:
    while True:
        try:
            for action, kind in engine.run_once():
                if action != "updated":
                    log.info("incident %s: %s", action, kind)
        except Exception:
            log.exception("prediction run failed")
        await asyncio.sleep(interval)
