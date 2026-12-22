"""Incident rules and the engine that turns their findings into incidents."""
from __future__ import annotations

import asyncio
import logging
import statistics
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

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
    latest_only: bool = False  # judge the newest sample alone (e.g. a count of failed checks in a row)
    note: str = ""  # replaces the "metric is X (limit Y)" part of the message; {value} is the value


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


@dataclass(frozen=True)
class AppLeakRule:
    """One app climbing fast while total memory is still far from its limit: an early leak warning.

    Fires for an app marked Growing that would add `min_ram_share_per_hour` of all RAM within an
    hour. Not while a memory exhaustion incident is open: that one already names the app.
    """

    kind_prefix: str = "app_leak:"
    min_ram_share_per_hour: float = 0.10
    limit_percent: float = 95.0  # where memory_exhaustion draws the line, for the ETA
    source: str = "system"
    metric: str = "app.rss_mb"
    unit: str = " MB"


@dataclass(frozen=True)
class PressureRule:
    """Memory exhaustion on macOS, from the kernel's own memory pressure.

    macOS keeps memory ~80 % "used" on purpose and compresses when it runs short, so used % says
    little there. Critical when macOS itself reports critical pressure (red in Activity Monitor).
    Predicted when macOS is already at warning (yellow) and free memory is trending down to
    ~10 % within the horizon. Yellow on its own is normal compression, not an incident.
    """

    kind: str = "memory_exhaustion"
    title: str = "Memory exhaustion"
    metric: str = "mem.pressure"  # 100 - the kernel's free percentage
    level_metric: str = "mem.pressure_level"  # 1 normal, 2 warning, 4 critical
    threshold: float = 90.0  # free memory down to 10 %
    window_s: float = 15 * 60
    horizon_s: float = 30 * 60
    bucket_s: float = 15
    critical_s: float = 30
    min_r2: float = 0.6
    unit: str = "%"
    source: str = "system"


PRESSURE_WARNING, PRESSURE_CRITICAL = 2.0, 4.0

AnyRule = Union[Rule, AnomalyRule, AppLeakRule, PressureRule]
APP_LEAK = AppLeakRule()
MEMORY_PRESSURE = PressureRule()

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
    Rule("redis_memory", "Redis memory near maxmemory", "redis.memory_percent", 90.0,
         window_s=15 * 60, horizon_s=30 * 60, bucket_s=15, source="services"),
    Rule("redis_clients", "Redis clients near maxclients", "redis.clients_percent", 90.0,
         window_s=15 * 60, horizon_s=30 * 60, bucket_s=15, source="services"),
    Rule("redis_unreachable", "Redis unreachable", "redis.unreachable", 1.0,
         window_s=5 * 60, horizon_s=0, bucket_s=0, breach_s=30, forecast=False, unit="", source="services"),
)


def http_rules(checks: Sequence, slow_ms: float = 2000.0) -> Tuple[Rule, ...]:
    """Per health check: down after two failed checks in a row, or slow on average for two minutes."""
    out: List[Rule] = []
    for c in checks:
        out.append(Rule(f"http_down:{c.name}", f"{c.name} is down", f"http.down:{c.name}", 2.0, window_s=10 * 60,
                        horizon_s=0, bucket_s=0, forecast=False, unit="", source="services", latest_only=True,
                        note="{value:.0f} checks in a row got no answer or an error status"))
        out.append(Rule(f"http_slow:{c.name}", f"{c.name} is slow", f"http.latency_ms:{c.name}", slow_ms,
                        window_s=10 * 60, horizon_s=0, bucket_s=0, breach_s=120, forecast=False, unit="ms",
                        source="services"))
    return tuple(out)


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

    recent = [points[-1][1]] if rule.latest_only else [v for t, v in points if t >= now - rule.breach_s]
    if recent and sum(recent) / len(recent) >= rule.threshold:
        value = sum(recent) / len(recent)
        if rule.note:
            detail = ": " + rule.note.format(value=value)
        else:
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


def evaluate_pressure(rule: PressureRule, pressure: Sequence[Point], levels: Sequence[Point],
                      now: float) -> Optional[Finding]:
    if not pressure or not levels or now - levels[-1][0] > STALE_AFTER_S:
        return None
    free = 100.0 - pressure[-1][1]
    recent = [v for t, v in levels if t >= now - rule.critical_s]
    if recent and min(recent) >= PRESSURE_CRITICAL:
        message = (f"{rule.title}: macOS reports critical memory pressure; only {free:.0f}% of memory is "
                   f"free and apps may be paused or asked to quit.")
        return Finding(rule, "critical", message, 0.0, pressure[-1][1])
    if levels[-1][1] < PRESSURE_WARNING:
        return None
    fc = forecast_threshold(bucketize(pressure, rule.bucket_s), rule.threshold, min_r2=rule.min_r2)
    if fc is None or fc.eta_seconds > rule.horizon_s:
        return None
    severity = "critical" if fc.eta_seconds <= rule.horizon_s / 3 else "warning"
    outlook = ("free memory is already down to about 10%" if fc.eta_seconds < 1
               else f"projected to fall to about 10% free in ~{humanize_seconds(fc.eta_seconds)}")
    message = (f"{rule.title}: macOS is under memory pressure and free memory is falling "
               f"{fc.slope_per_min:.2f}%/min ({free:.0f}% free now); {outlook}.")
    return Finding(rule, severity, message, fc.eta_seconds, fc.current)


def evaluate_rule(rule: AnyRule, points: Sequence[Point], now: float) -> Optional[Finding]:
    if isinstance(rule, AnomalyRule):
        return evaluate_anomaly(rule, points, now)
    return evaluate(rule, points, now)


def evaluate_app_leaks(rule: AppLeakRule, snapshot, now: float) -> Dict[str, Tuple[str, Finding]]:
    """kind -> (title, finding) for every app leaking fast enough. `snapshot` is the latest app scan."""
    if snapshot is None or now - snapshot.ts > STALE_AFTER_S or not snapshot.total_mb:
        return {}
    out: Dict[str, Tuple[str, Finding]] = {}
    for app in snapshot.apps:
        growth = app.growth_mb_per_min
        if not app.growing or growth is None or growth * 60 < rule.min_ram_share_per_hour * snapshot.total_mb:
            continue
        room_mb = rule.limit_percent / 100 * snapshot.total_mb - snapshot.used_mb
        eta = max(0.0, room_mb / (growth / 60))
        title = f"Memory leak in {app.app}"
        message = (f"{title}: it uses {_mb(app.rss_mb)} and is growing {growth:.0f} MB/min "
                   f"(+{_mb(growth * 60)} per hour) while total memory is "
                   f"{100 * snapshot.used_mb / snapshot.total_mb:.0f}%; at this rate memory reaches "
                   f"{rule.limit_percent:.0f}% in ~{humanize_seconds(eta)}.")
        out[rule.kind_prefix + app.app] = (title, Finding(rule, "warning", message, eta, app.rss_mb))
    return out


def _mb(value: float) -> str:
    return f"{value / 1024:.1f} GB" if value >= 1024 else f"{value:.0f} MB"


HOST_KINDS = frozenset({"cpu_overload", "disk_full", "memory_exhaustion", "host_down"})  # "<kind>@<host>"
APP_LEAK_KIND = "app_leak"  # the settings key for every "Memory leak in <app>" incident
HORIZON_LIMITS_S = (5 * 60, 7 * 24 * 3600)


@dataclass(frozen=True)
class RuleSetting:
    """What an admin changed. None keeps the default."""

    threshold: Optional[float] = None
    horizon_s: Optional[float] = None
    enabled: bool = True


def threshold_limits(rule: AnyRule) -> Optional[Tuple[float, float]]:
    """Allowed range when an admin changes the limit, or None when the limit is fixed."""
    if isinstance(rule, AppLeakRule):
        return (1.0, 100.0)  # % of RAM per hour
    if isinstance(rule, Rule) and rule.latest_only:
        return (1.0, 10.0)  # failed checks in a row
    if isinstance(rule, (Rule, PressureRule)) and rule.unit == "%":
        return (1.0, 100.0)
    if isinstance(rule, Rule) and rule.unit == "ms":
        return (50.0, 60_000.0)
    return None


def has_horizon(rule: AnyRule) -> bool:
    return isinstance(rule, PressureRule) or (isinstance(rule, Rule) and rule.forecast and rule.horizon_s > 0)


def apply_setting(rule: AnyRule, setting: Optional[RuleSetting]) -> AnyRule:
    if setting is None:
        return rule
    if isinstance(rule, AppLeakRule) and setting.threshold is not None:
        return replace(rule, min_ram_share_per_hour=setting.threshold / 100)
    changes = {}
    if setting.threshold is not None and threshold_limits(rule):
        changes["threshold"] = setting.threshold
    if setting.horizon_s is not None and has_horizon(rule):
        changes["horizon_s"] = setting.horizon_s
    return replace(rule, **changes) if changes else rule


def rule_kind(rule: AnyRule) -> str:
    return APP_LEAK_KIND if isinstance(rule, AppLeakRule) else rule.kind


class IncidentEngine:
    def __init__(
        self, store: Store, rules: Sequence[AnyRule] = DEFAULT_RULES, resolve_after_s: float = 60.0,
        attribute: Optional[Callable[[str, float], Optional[List[Cause]]]] = None,
        apps: Optional[Callable[[], object]] = None,
    ) -> None:
        self.store = store
        self.rules = list(rules)
        # An incident closes only after its rule has been quiet this long, so it doesn't flap.
        self.resolve_after_s = resolve_after_s
        # (incident kind, now) -> likely causes, or None for kinds without attribution.
        self.attribute = attribute
        # () -> the latest app snapshot, for app leak incidents. None turns them off.
        self.apps = apps
        self.last_ids: Dict[str, int] = {}  # kind -> id of the incident the last change was about
        self.settings: Dict[str, RuleSetting] = {}
        self.host_rules: List[AnyRule] = []  # per remote agent, set by the agent watcher
        self.reload_settings()

    def set_host_rules(self, rules: Sequence[AnyRule]) -> None:
        self.host_rules = list(rules)

    def reload_settings(self) -> None:
        """Pick up limits changed from the dashboard (stored, so they survive restarts)."""
        self.settings = {kind: RuleSetting(row["threshold"], row["horizon_s"], bool(row["enabled"]))
                         for kind, row in self.store.rule_settings().items()}

    def enabled(self, kind: str) -> bool:
        setting = self.settings.get(kind)
        return setting is None or setting.enabled

    def current_rules(self, now: Optional[float] = None) -> List[AnyRule]:
        """The rules as they apply now on this machine, with admins' changes, including disabled ones."""
        now = time.time() if now is None else now
        rules = [apply_setting(r, self.settings.get(r.kind)) for r in (*self._effective_rules(now), *self.host_rules)]
        if self.apps is not None:
            rules.append(apply_setting(APP_LEAK, self.settings.get(APP_LEAK_KIND)))
        return rules

    def run_once(self, now: Optional[float] = None) -> List[Tuple[str, str]]:
        """Evaluate every rule. Returns what changed, e.g. [("opened", "cpu_overload")]."""
        now = time.time() if now is None else now
        changes: List[Tuple[str, str]] = []
        for rule in self.current_rules(now):
            if isinstance(rule, AppLeakRule):
                continue  # handled per app below
            if not self.enabled(rule.kind):
                finding = None  # switched off: any open incident resolves after the quiet period
            elif isinstance(rule, PressureRule):
                since = now - rule.window_s
                finding = evaluate_pressure(rule, self.store.series(rule.metric, since, now),
                                            self.store.series(rule.level_metric, since, now), now)
            else:
                finding = evaluate_rule(rule, self.store.series(rule.metric, now - rule.window_s, now), now)
            self._apply(rule.kind, rule.source, rule.title, finding, now, changes)
        if self.apps is not None:
            self._app_leaks(now, changes)
        self._close_orphans(now, changes)
        return changes

    def _close_orphans(self, now: float, changes: List[Tuple[str, str]]) -> None:
        """A host that was removed or switched off has no rules any more; its open incidents still close."""
        kinds = {r.kind for r in self.host_rules}
        for incident in self.store.incidents(status="open", limit=200)[0]:
            kind = incident["kind"]
            if kind.partition("@")[0] in HOST_KINDS and "@" in kind and kind not in kinds:
                self._apply(kind, incident["source"], incident["title"], None, now, changes)

    def _effective_rules(self, now: float) -> List[AnyRule]:
        """On macOS (memory pressure is being recorded) memory exhaustion follows the pressure."""
        if not self.store.series(MEMORY_PRESSURE.level_metric, now - STALE_AFTER_S, now):
            return self.rules
        return [MEMORY_PRESSURE if isinstance(r, Rule) and r.kind == MEMORY_PRESSURE.kind else r
                for r in self.rules]

    def _apply(self, kind: str, source: str, title: str, finding: Optional[Finding], now: float,
               changes: List[Tuple[str, str]]) -> None:
        current = self.store.open_incident(kind)
        if finding and current:
            self.store.update_incident(
                current["id"], finding.severity, finding.message, finding.eta_seconds, finding.value, now)
            self._attach_causes(current["id"], kind, now)
            worse = current["severity"] == "warning" and finding.severity == "critical"
            changes.append(("escalated" if worse else "updated", kind))
            self.last_ids[kind] = current["id"]
        elif finding:
            incident_id = self.store.create_incident(
                kind, source, finding.severity, title, finding.message, finding.eta_seconds, finding.value, now)
            self._attach_causes(incident_id, kind, now)
            changes.append(("opened", kind))
            self.last_ids[kind] = incident_id
        elif current and now - current["updated_ts"] >= self.resolve_after_s:
            self.store.resolve_incident(current["id"], now)
            changes.append(("resolved", kind))
            self.last_ids[kind] = current["id"]

    def _app_leaks(self, now: float, changes: List[Tuple[str, str]]) -> None:
        # A memory exhaustion incident already names the culprit; one alert is enough.
        rule = apply_setting(APP_LEAK, self.settings.get(APP_LEAK_KIND))
        quiet = not self.enabled(APP_LEAK_KIND) or self.store.open_incident("memory_exhaustion")
        findings = {} if quiet else evaluate_app_leaks(rule, self.apps(), now)
        open_kinds = {i["kind"] for i in self.store.incidents(status="open", limit=200)[0]
                      if i["kind"].startswith(APP_LEAK.kind_prefix)}
        for kind in sorted(open_kinds | set(findings)):
            title, finding = findings.get(kind, (None, None))
            self._apply(kind, APP_LEAK.source, title or "", finding, now, changes)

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
        # Once the culprit exits, or the surge is being released, a fresh look sees little of it.
        # Keep the clear answer we had unless the new one is clear and explains a rise as big.
        saved = [Cause.from_row(r) for r in self.store.incident_causes(incident_id)]
        if is_clear(saved) and (not is_clear(causes) or _rise(causes) < 0.5 * _rise(saved)):
            return
        self.store.set_incident_causes(incident_id, [(c.app, c.metric, c.increase, c.share) for c in causes], now)


def _rise(causes: Sequence[Cause]) -> float:
    """Size of the rise a set of causes explains (its apps plus System & other)."""
    return sum(c.increase for c in causes)


async def predictor_loop(engine: IncidentEngine, interval: float, notifier=None) -> None:
    while True:
        try:
            changes = engine.run_once()
            for action, kind in changes:
                if action != "updated":
                    log.info("incident %s: %s", action, kind)
            if notifier is not None:
                notifier.incident_changes(changes, lambda event, kind: engine.store.incident(engine.last_ids[kind]))
        except Exception:
            log.exception("prediction run failed")
        await asyncio.sleep(interval)
