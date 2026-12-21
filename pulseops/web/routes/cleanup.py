"""Cleanup: scan for caches, old logs, old downloads and screenshots; move chosen ones to the Trash.

Everyone signed in sees the totals. Paths, screenshots and moving things are for admins only.
"""
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import FileResponse

from pulseops.accounts import Session
from pulseops.cleanup import IMAGE_TYPES, CleanupError, home_relative
from pulseops.web.deps import require_admin, require_user
from pulseops.web.schemas import TrashIn

log = logging.getLogger("pulseops.web.cleanup")
router = APIRouter(prefix="/api/cleanup", tags=["cleanup"])
ItemId = Path(..., pattern=r"^[0-9a-f]{16}$")


def _cleanup(request: Request):
    cleanup = request.app.state.cleanup
    if cleanup is None:
        raise HTTPException(404, "Cleanup is turned off (PULSEOPS_CLEANUP=0).")
    return cleanup


@router.get("")
def summary(request: Request, session: Session = Depends(require_user)) -> dict:
    if request.app.state.cleanup is None:
        return {"enabled": False}
    return {"enabled": True, "can_clean": session.user.is_admin,
            **_cleanup(request).summary(details=session.user.is_admin)}


@router.post("/scan", status_code=202)
def scan(request: Request, admin: Session = Depends(require_admin)) -> dict:
    started = _cleanup(request).start_scan()
    if started:
        log.info("%s started a cleanup scan", admin.user.username)
    return {"started": started}


@router.post("/trash")
def trash(body: TrashIn, request: Request, admin: Session = Depends(require_admin)) -> dict:
    try:
        moved, failed = _cleanup(request).move_to_trash(body.ids)
    except CleanupError as exc:
        raise HTTPException(409, str(exc)) from None
    if moved:
        request.app.state.store.record_cleanup(time.time(), admin.user.username,
                                               [(i.category, i.path, i.size) for i in moved])
        log.info("%s moved %d item(s), %.0f MB, to the Trash", admin.user.username, len(moved),
                 sum(i.size for i in moved) / 1024 ** 2)
    return {"moved": [i.id for i in moved], "freed": sum(i.size for i in moved),
            "failed": [{"id": item_id, "reason": reason} for item_id, reason in failed]}


@router.get("/image/{item_id}")
def image(request: Request, item_id: str = ItemId, _: Session = Depends(require_admin)) -> FileResponse:
    """A screenshot from the last scan, for the gallery. Nothing else can be fetched this way."""
    path = _cleanup(request).image_path(item_id)
    if path is None:
        raise HTTPException(404, "No such screenshot.")
    return FileResponse(path, media_type=IMAGE_TYPES[path.suffix.lower()],
                        headers={"Content-Disposition": "inline"})


@router.get("/history")
def history(request: Request, _: Session = Depends(require_admin)) -> list:
    home = _cleanup(request).home
    return [{**row, "path": home_relative(row["path"], home)} for row in request.app.state.store.cleanup_history()]
