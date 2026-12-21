"""Metrics, rules and the live event stream."""
import asyncio
import json
import re
import time
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from pulseops.accounts import Session
from pulseops.forecast import bucketize
from pulseops.predictors import DEFAULT_RULES, MEMORY_PRESSURE
from pulseops.web.deps import current_session, require_user
from pulseops.web.routes.apps import apps_top

router = APIRouter(prefix="/api", tags=["metrics"])

METRIC_NAME = re.compile(r"^[\x20-\x7e]{1,200}$")  # printable ASCII, e.g. "api.route_p95_ms:GET /users/:id"
MAX_SERIES = 24
SESSION_RECHECK_S = 30


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/metrics/latest")
def latest(request: Request, _: Session = Depends(require_user)) -> dict:
    return request.app.state.store.latest()


@router.get("/metrics/series")
def series(
    request: Request,
    names: List[str] = Query(..., alias="name"),
    minutes: float = Query(30, gt=0, le=48 * 60),
    max_points: int = Query(360, ge=10, le=2000),
    _: Session = Depends(require_user),
) -> dict:
    """History for up to 24 metrics: /api/metrics/series?name=cpu.percent&name=mem.percent"""
    if len(names) > MAX_SERIES or not all(METRIC_NAME.match(n) for n in names):
        raise HTTPException(422, "Invalid metric names.")
    store, now = request.app.state.store, time.time()
    out = {}
    for name in dict.fromkeys(names):
        points = store.series(name, now - minutes * 60, now)
        if len(points) > max_points:
            points = bucketize(points, minutes * 60 / max_points)
        out[name] = [[round(t, 3), round(v, 3)] for t, v in points]
    return out


@router.get("/rules")
def rules(_: Session = Depends(require_user)) -> list:
    # Anomaly rules have no fixed threshold: they compare against recent history.
    return [
        {"kind": r.kind, "title": r.title, "metric": r.metric, "source": r.source, "unit": r.unit,
         "threshold": getattr(r, "threshold", None), "horizon_s": getattr(r, "horizon_s", None)}
        for r in (*DEFAULT_RULES, MEMORY_PRESSURE)
    ]


@router.get("/stream")
async def stream(request: Request, _: Session = Depends(require_user)) -> StreamingResponse:
    """Server-sent events: latest metrics, open incidents and the top apps every sample interval."""
    store, tracker = request.app.state.store, request.app.state.apps
    interval = request.app.state.settings.sample_interval

    async def events():
        checked = time.monotonic()
        while not await request.is_disconnected():
            if time.monotonic() - checked > SESSION_RECHECK_S:
                checked = time.monotonic()
                if current_session(request) is None:  # signed out or expired meanwhile
                    yield "event: signed-out\ndata: {}\n\n"
                    return
            open_incidents, _ = store.incidents(status="open", limit=100)
            payload = {"now": time.time(), "metrics": store.latest(), "incidents": open_incidents,
                       "apps_top": apps_top(tracker)}
            yield f"data: {json.dumps(payload)}\n\n"
            await asyncio.sleep(interval)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
