"""User management. Every endpoint here is admin-only."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from pulseops.accounts import RESET_TTL_S, Session
from pulseops.web.deps import require_admin
from pulseops.web.schemas import UserCreateIn, UserUpdateIn

log = logging.getLogger("pulseops.users")
router = APIRouter(prefix="/api/users", tags=["users"])
UserId = Path(ge=1, le=2_147_483_647)


def _get(request: Request, user_id: int):
    user = request.app.state.accounts.get_user(user_id)
    if user is None:
        raise HTTPException(404, "User not found.")
    return user


@router.get("")
def list_users(request: Request, _: Session = Depends(require_admin)) -> list:
    return request.app.state.accounts.list_users()


@router.post("", status_code=201)
def create_user(body: UserCreateIn, request: Request, admin: Session = Depends(require_admin)) -> dict:
    user = request.app.state.accounts.create_user(body.username, body.password, body.role)
    log.info("%s created user %s (%s)", admin.user.username, user.username, user.role)
    return user.public()


@router.patch("/{user_id}")
def update_user(body: UserUpdateIn, request: Request, user_id: int = UserId,
                admin: Session = Depends(require_admin)) -> dict:
    if user_id == admin.user.id:
        raise HTTPException(400, "You can't change your own role or status.")
    _get(request, user_id)
    user = request.app.state.accounts.update_user(user_id, role=body.role, is_active=body.is_active)
    log.info("%s updated user %s: role=%s active=%s", admin.user.username, user.username, user.role, user.is_active)
    return {**user.public(), "is_active": user.is_active}


@router.delete("/{user_id}", status_code=204)
def delete_user(request: Request, user_id: int = UserId, admin: Session = Depends(require_admin)) -> None:
    if user_id == admin.user.id:
        raise HTTPException(400, "You can't delete your own account.")
    user = _get(request, user_id)
    request.app.state.accounts.delete_user(user_id)
    log.info("%s deleted user %s", admin.user.username, user.username)


@router.post("/{user_id}/reset-link")
def reset_link(request: Request, user_id: int = UserId, admin: Session = Depends(require_admin)) -> dict:
    """One-time link the admin passes on to the user. The token sits after '#',
    so browsers never send it to a server or put it in a Referer header."""
    user = _get(request, user_id)
    token = request.app.state.accounts.create_reset_token(user)
    base = request.app.state.settings.public_url or str(request.base_url).rstrip("/")
    log.info("%s issued a password reset link for %s", admin.user.username, user.username)
    return {"url": f"{base}/reset#token={token}", "expires_in": RESET_TTL_S}
