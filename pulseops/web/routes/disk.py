"""Which folders use the disk and how much each grew. Folder names only, never file names."""
import time
from typing import List, Optional

from fastapi import APIRouter, Depends, Request

from pulseops.accounts import Session
from pulseops.web.deps import require_user

router = APIRouter(prefix="/api/disk", tags=["disk"])

GROWTH_WINDOW_S = 24 * 3600
MIN_HISTORY_S = 3600  # growth over less than an hour says little


def growth(points: List[tuple]) -> tuple:
    """(bytes added, since when) over the last 24 hours, or (None, None) with too little history."""
    if len(points) < 2 or points[-1][0] - points[0][0] < MIN_HISTORY_S:
        return None, None
    return points[-1][1] - points[0][1], points[0][0]


@router.get("/folders")
def folders(request: Request, _: Session = Depends(require_user)) -> dict:
    store, scanner = request.app.state.store, request.app.state.folders
    interval = request.app.state.folder_interval
    now = time.time()
    history = store.folder_history(now - GROWTH_WINDOW_S)
    latest = store.latest()
    items = []
    for row in store.latest_folder_sizes():
        if now - row["ts"] > 2 * interval + 3600:
            continue  # gone, or no longer measured
        added, since = growth(history.get(row["folder"], []))
        items.append({"folder": row["folder"], "bytes": row["bytes"], "files": row["files"],
                      "measured_ts": row["ts"], "growth_bytes": added, "since_ts": since})
    items.sort(key=lambda i: -i["bytes"])

    def value(name: str) -> Optional[float]:
        return latest[name]["value"] if name in latest else None

    return {
        "enabled": scanner is not None,
        "running": bool(scanner and scanner.running),
        "remaining": scanner.remaining() if scanner else 0,
        "cycle_started": scanner.cycle_started if scanner else None,
        "cycle_finished": scanner.cycle_finished if scanner else None,
        "skipped": list(scanner.skipped) if scanner else [],
        "unreadable": scanner.unreadable if scanner else 0,
        "interval_s": interval,
        "disk": {"used_gb": value("disk.used_gb"), "total_gb": value("disk.total_gb")},
        "items": items,
    }
