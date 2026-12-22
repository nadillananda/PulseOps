"""Apps: per-app memory and CPU, growth, history and processes. Read-only, like everything here."""
import time
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from pulseops.accounts import Session
from pulseops.collectors.processes import MAX_NAME, AppStat, AppTracker, Snapshot
from pulseops.forecast import bucketize
from pulseops.web.csvexport import csv_response, utc
from pulseops.web.deps import require_user

router = APIRouter(prefix="/api", tags=["apps"])

SPARK_S = 30 * 60
SPARK_POINTS = 30
MAX_POINTS = 360
SORT_KEYS = {
    "memory": lambda s: s.rss_mb,
    "cpu": lambda s: s.cpu_percent,
    "growth": lambda s: float("-inf") if s.growth_mb_per_min is None else s.growth_mb_per_min,
}
AppName = Query(..., min_length=1, max_length=MAX_NAME)


@router.get("/apps")
def apps(
    request: Request,
    sort: Literal["memory", "cpu", "growth"] = "memory",
    growing: bool = False,
    q: Optional[str] = Query(None, max_length=100),
    limit: int = Query(200, ge=1, le=200),
    _: Session = Depends(require_user),
) -> dict:
    tracker: AppTracker = request.app.state.apps
    snap = tracker.latest
    if snap is None:
        return {"ts": None, "total_mb": None, "used_mb": None, "other_mb": None, "unreadable": 0,
                "total": 0, "items": []}
    items = filtered(snap, sort, growing, q)
    return {
        "ts": snap.ts,
        "total_mb": snap.total_mb,
        "used_mb": snap.used_mb,
        "other_mb": other_mb(snap),
        "unreadable": snap.unreadable,
        "total": len(items),
        "items": [{**app_item(s, snap), "history": spark(tracker, s.app, snap.ts)} for s in items[:limit]],
    }


@router.get("/apps/export")
def apps_export(
    request: Request,
    sort: Literal["memory", "cpu", "growth"] = "memory",
    growing: bool = False,
    q: Optional[str] = Query(None, max_length=100),
    _: Session = Depends(require_user),
) -> Response:
    """The Apps list as CSV, with the same filters as the page. System & other is the last row."""
    snap = request.app.state.apps.latest
    header = ["app", "processes", "memory_mb", "memory_percent", "cpu_percent", "growth_mb_per_min", "growing",
              "running_since_utc"]
    rows = []
    if snap is not None:
        for s in filtered(snap, sort, growing, q):
            item = app_item(s, snap)
            rows.append([s.app, s.processes, item["rss_mb"], item["mem_percent"], item["cpu_percent"],
                         "" if item["growth_mb_per_min"] is None else item["growth_mb_per_min"],
                         "yes" if s.growing else "no", utc(s.started_ts)])
        if not growing and not q:
            other = other_mb(snap)
            rows.append(["System & other", "", other, round(100 * other / snap.total_mb, 2) if snap.total_mb else "",
                         "", "", "", ""])
    return csv_response("apps", header, rows)


@router.get("/apps/series")
def app_series(
    request: Request,
    app: str = AppName,
    minutes: float = Query(60, gt=0, le=24 * 60),
    _: Session = Depends(require_user),
) -> dict:
    """Memory and CPU history of one app, in the same [[ts, value]] shape as /api/metrics/series."""
    now = time.time()
    since = now - minutes * 60
    # Stored samples cover the long range; the in-memory history fills in apps too small to be stored.
    points = {r["ts"]: (r["rss_mb"], r["cpu_percent"]) for r in request.app.state.store.app_series(app, since, now)}
    for ts, rss, cpu in request.app.state.apps.points(app, since):
        points.setdefault(ts, (rss, cpu))
    stamps = sorted(points)
    out = {}
    for index, key in enumerate(("rss_mb", "cpu_percent")):
        series = [(ts, points[ts][index]) for ts in stamps]
        if len(series) > MAX_POINTS:
            series = bucketize(series, minutes * 60 / MAX_POINTS)
        out[key] = [[round(t, 3), round(v, 3)] for t, v in series]
    return out


@router.get("/apps/processes")
def app_processes(request: Request, app: str = AppName, session: Session = Depends(require_user)) -> List[dict]:
    """The app's processes at the last scan. Never command lines; the OS user only for admins."""
    snap = request.app.state.apps.latest
    if snap is None:
        return []
    procs = sorted((p for p in snap.processes if p.app == app), key=lambda p: p.rss_mb, reverse=True)[:500]
    out = []
    for p in procs:
        row = {"pid": p.pid, "name": p.name, "rss_mb": round(p.rss_mb, 1),
               "cpu_percent": round(p.cpu_percent, 2), "started_ts": p.started_ts}
        if session.user.is_admin:
            row["user"] = p.user
        out.append(row)
    return out


def filtered(snap: Snapshot, sort: str, growing: bool, q: Optional[str]) -> List[AppStat]:
    items = snap.apps
    if growing:
        items = [s for s in items if s.growing]
    if q:
        needle = q.casefold()
        items = [s for s in items if needle in s.app.casefold()]
    return sorted(items, key=SORT_KEYS[sort], reverse=True)


def app_item(s: AppStat, snap: Snapshot) -> dict:
    return {
        "app": s.app,
        "processes": s.processes,
        "rss_mb": round(s.rss_mb, 1),
        "mem_percent": round(100 * s.rss_mb / snap.total_mb, 2) if snap.total_mb else 0.0,
        "cpu_percent": round(s.cpu_percent, 2),
        "growth_mb_per_min": None if s.growth_mb_per_min is None else round(s.growth_mb_per_min, 2),
        "growing": s.growing,
        "started_ts": s.started_ts,
    }


def other_mb(snap: Snapshot) -> float:
    """Used memory no visible app accounts for (kernel, caches, other users' processes)."""
    return round(max(0.0, snap.used_mb - sum(s.rss_mb for s in snap.apps)), 1)


def spark(tracker: AppTracker, app: str, now: float) -> List[float]:
    points = [(t, rss) for t, rss, _ in tracker.points(app, now - SPARK_S)]
    if len(points) > SPARK_POINTS:
        points = bucketize(points, SPARK_S / SPARK_POINTS)
    return [round(v, 1) for _, v in points]


def apps_top(tracker: AppTracker, n: int = 5) -> Optional[dict]:
    """For the live stream: the biggest apps plus any growing one."""
    snap = tracker.latest
    if snap is None:
        return None
    chosen = snap.apps[:n] + [s for s in snap.apps[n:] if s.growing]
    return {"ts": snap.ts, "items": [app_item(s, snap) for s in chosen]}
