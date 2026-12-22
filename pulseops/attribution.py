"""Which apps are behind an incident: each app's share of the rise (PRD 5.5).

A cause with `app=None` is "System & other": the part no visible app explains. When that part is
more than half, the answer is "cause unclear" rather than blaming the biggest app.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Mapping, Optional, Sequence, Tuple

from pulseops.collectors.database import CLIENTS_PREFIX
from pulseops.store import Store

MEMORY_WINDOW_S = 30 * 60
CPU_WINDOW_S = 5 * 60
DB_WINDOW_S = 30 * 60
TOP = 5
UNCLEAR_ABOVE = 0.5  # "System & other" share above this means the visible apps don't explain it
LEAK_PREFIX = "app_leak:"


@dataclass(frozen=True)
class Cause:
    app: Optional[str]  # None = System & other
    metric: str  # "memory" (MB) | "cpu" (% of the machine) | "connections"
    increase: float
    share: float  # 0..1

    @classmethod
    def from_row(cls, row: Mapping) -> "Cause":
        return cls(row["app"], row["metric"], row["increase"], row["share"])


def is_clear(causes: Sequence[Cause]) -> bool:
    if not causes:
        return False
    other = sum(c.share for c in causes if c.app is None)
    return other <= UNCLEAR_ABOVE


def share_of_rise(baseline: Mapping[str, float], current: Mapping[str, float],
                  total_increase: float, metric: str) -> List[Cause]:
    """Top apps by their part of `total_increase`. Apps that shrank count as 0."""
    if total_increase <= 0:
        return []
    increases = {app: current.get(app, 0.0) - baseline.get(app, 0.0) for app in {*baseline, *current}}
    rising = sorted(((app, d) for app, d in increases.items() if d > 0), key=lambda x: (-x[1], x[0]))
    # Apps can add up to more than the machine's rise: shared memory counts once per process, and macOS
    # compresses other apps while one grows. Then shares are split among the apps so they total 100 %.
    whole = max(total_increase, sum(d for _, d in rising))
    return _with_other([Cause(app, metric, d, d / whole) for app, d in rising], total_increase, metric)


def _with_other(causes: List[Cause], total: float, metric: str) -> List[Cause]:
    # Shared memory is counted once per process, so app totals can exceed the machine's: cap at 100 %.
    explained = min(1.0, sum(c.share for c in causes))
    top = causes[:TOP]
    if explained < 1.0:
        top.append(Cause(None, metric, total * (1.0 - explained), 1.0 - explained))
    return sorted(top, key=lambda c: -c.share)


def memory_causes(totals: Sequence[Tuple[float, float, Optional[float]]],
                  apps: Mapping[str, Sequence[Tuple[float, float, float]]]) -> List[Cause]:
    """Totals are (ts, used MB, cpu %) per scan; apps are (ts, rss MB, cpu %) at the same timestamps."""
    if len(totals) < 2:
        return []
    low = _trough([(t, used) for t, used, _ in totals])
    t0, t1 = low[0], totals[-1][0]
    baseline = {app: _at(points, t0) for app, points in apps.items()}
    current = {app: _at(points, t1) for app, points in apps.items()}
    return share_of_rise(baseline, current, totals[-1][1] - low[1], "memory")


def cpu_causes(totals: Sequence[Tuple[float, float, Optional[float]]],
               apps: Mapping[str, Sequence[Tuple[float, float, float]]]) -> List[Cause]:
    """Average CPU of each app over the window as a share of the machine's average."""
    scans = [t for t in totals if t[2] is not None]
    if not scans:
        return []
    machine = sum(t[2] for t in scans) / len(scans)
    if machine <= 0:
        return []
    stamps = {t[0] for t in scans}
    averages = {app: sum(p[2] for p in points if p[0] in stamps) / len(scans) for app, points in apps.items()}
    causes = [Cause(app, "cpu", avg, min(1.0, avg / machine)) for app, avg in averages.items() if avg > 0]
    causes.sort(key=lambda c: (-c.share, c.app))
    return _with_other(causes, machine, "cpu")


def db_causes(series: Mapping[str, Sequence[Tuple[float, float]]],
              connections: Sequence[Tuple[float, float]], tolerance_s: float = 60.0) -> List[Cause]:
    """Connections per client group (application, user, host) against the total's rise."""
    if len(connections) < 2:
        return []
    low = _trough(connections)
    t0, t1 = low[0], connections[-1][0]
    baseline, current = {}, {}
    for name, points in series.items():
        label = name[len(CLIENTS_PREFIX):]
        before = min(points, key=lambda p: abs(p[0] - t0), default=None)
        if before and abs(before[0] - t0) <= tolerance_s:
            baseline[label] = before[1]
        if points and points[-1][0] >= t1 - tolerance_s:
            current[label] = points[-1][1]
    return share_of_rise(baseline, current, connections[-1][1] - low[1], "connections")


def _trough(points: Sequence[Tuple[float, float]]) -> Tuple[float, float]:
    """The lowest point before the latest one: the rise is measured from there, so a window that
    starts during an earlier surge (or before a restart) doesn't hide the current one."""
    return min(points[:-1], key=lambda p: p[1])


def _at(points: Sequence[Tuple[float, float, float]], ts: float) -> float:
    for t, rss, _ in points:
        if t == ts:
            return rss
    return 0.0  # not running at that moment


class Attributor:
    """Works out likely causes for the incident kinds that have them."""

    def __init__(self, store: Store, tracker=None) -> None:
        self.store = store
        self.tracker = tracker

    def __call__(self, kind: str, now: float) -> Optional[List[Cause]]:
        if kind == "memory_exhaustion" and self.tracker is not None:
            return memory_causes(*self.tracker.window(now - MEMORY_WINDOW_S))
        if kind.startswith(LEAK_PREFIX) and self.tracker is not None:
            # A leak warning gets the same breakdown, led by the app it is about even if another grew more.
            app = kind[len(LEAK_PREFIX):]
            return sorted(memory_causes(*self.tracker.window(now - MEMORY_WINDOW_S)), key=lambda c: c.app != app)
        if kind == "cpu_overload" and self.tracker is not None:
            return cpu_causes(*self.tracker.window(now - CPU_WINDOW_S))
        if kind == "db_connections":
            since = now - DB_WINDOW_S
            series = self.store.series_by_prefix(CLIENTS_PREFIX, since, now)
            return db_causes(series, self.store.series("db.connections", since, now))
        return None
