"""HTML pages. The dashboard itself is only served to signed-in users."""
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse

from pulseops.web.deps import current_session

STATIC = Path(__file__).resolve().parents[2] / "static"
router = APIRouter(include_in_schema=False)


@router.get("/")
def dashboard(request: Request):
    if current_session(request) is None:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "index.html")


@router.get("/login")
def login_page(request: Request):
    if current_session(request) is not None:
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "login.html")


@router.get("/reset")
def reset_page():
    return FileResponse(STATIC / "reset.html")
