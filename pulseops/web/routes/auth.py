"""Sign in, sign out, change password and reset password."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from pulseops.accounts import InvalidResetToken, Session, WrongPassword
from pulseops.web.deps import clear_session_cookie, current_session, require_user, set_session_cookie
from pulseops.web.schemas import LoginIn, PasswordChangeIn, ResetIn
from pulseops.web.security import check_origin, client_ip

log = logging.getLogger("pulseops.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])


def _too_many(seconds: int) -> HTTPException:
    return HTTPException(429, "Too many attempts. Try again later.", headers={"Retry-After": str(seconds)})


@router.get("/status")
def status(request: Request) -> dict:
    """Tells the sign-in page whether an admin still has to be created."""
    return {"setup_required": request.app.state.accounts.count_users() == 0}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict:
    check_origin(request)
    accounts, throttle = request.app.state.accounts, request.app.state.throttle
    ip = client_ip(request)
    wait = throttle.retry_after(ip, body.username)
    if wait:
        raise _too_many(wait)

    user = accounts.authenticate(body.username, body.password)
    if user is None:
        throttle.failed(ip, body.username)
        log.warning("failed sign-in for %r from %s", body.username, ip)
        raise HTTPException(401, "Invalid username or password.")
    throttle.succeeded(ip, body.username)

    previous = current_session(request)
    if previous:
        accounts.end_session(previous.token_hash)
    token, session = accounts.create_session(user)  # always a fresh token
    set_session_cookie(response, token, request.app.state.settings.secure_cookies)
    log.info("%s signed in from %s", user.username, ip)
    return {"user": user.public(), "csrf_token": session.csrf_token}


@router.post("/logout")
def logout(request: Request, response: Response, session: Session = Depends(require_user)) -> dict:
    request.app.state.accounts.end_session(session.token_hash)
    clear_session_cookie(response, request.app.state.settings.secure_cookies)
    return {"ok": True}


@router.get("/me")
def me(session: Session = Depends(require_user)) -> dict:
    return {"user": session.user.public(), "csrf_token": session.csrf_token}


@router.post("/password")
def change_password(body: PasswordChangeIn, request: Request, session: Session = Depends(require_user)) -> dict:
    throttle, ip = request.app.state.throttle, client_ip(request)
    wait = throttle.retry_after(ip, session.user.username)
    if wait:
        raise _too_many(wait)
    try:
        request.app.state.accounts.change_password(
            session.user, body.current_password, body.new_password, keep_session=session.token_hash)
    except WrongPassword:
        throttle.failed(ip, session.user.username)
        raise
    return {"ok": True}


@router.post("/sessions/end-others")
def end_other_sessions(request: Request, session: Session = Depends(require_user)) -> dict:
    return {"ended": request.app.state.accounts.end_other_sessions(session)}


@router.post("/reset")
def reset_password(body: ResetIn, request: Request) -> dict:
    check_origin(request)
    throttle, ip = request.app.state.throttle, client_ip(request)
    wait = throttle.retry_after(ip, "password-reset")
    if wait:
        raise _too_many(wait)
    try:
        user = request.app.state.accounts.reset_password(body.token, body.new_password)
    except InvalidResetToken:
        throttle.failed(ip, "password-reset")
        raise
    log.info("password reset for %s", user.username)
    return {"ok": True}
