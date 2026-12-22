"""Incident history with filters and search."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from pulseops.accounts import Session
from pulseops.web.deps import require_user

router = APIRouter(prefix="/api", tags=["incidents"])


@router.get("/incidents")
def incidents(
    request: Request,
    status: Literal["open", "resolved", "all"] = "all",
    severity: Optional[Literal["warning", "critical"]] = None,
    source: Optional[Literal["system", "api", "database", "services", "hosts"]] = None,
    q: Optional[str] = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    _: Session = Depends(require_user),
) -> dict:
    items, total = request.app.state.store.incidents(status, severity, source, q, limit, offset)
    return {"items": items, "total": total}


@router.get("/incidents/{incident_id}")
def incident(request: Request, incident_id: int = Path(ge=1, le=2 ** 53), _: Session = Depends(require_user)) -> dict:
    """One incident with its likely causes."""
    row = request.app.state.store.incident(incident_id)
    if row is None:
        raise HTTPException(404, "No such incident.")
    return row
