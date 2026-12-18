"""Request dependencies: who is signed in, and are they allowed to do this."""
from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Depends, HTTPException, Request
from starlette.responses import Response

from pulseops.accounts import SESSION_MAX_S, Session
from pulseops.web.security import check_origin

SESSION_COOKIE = "pulseops_session"
CSRF_HEADER = "x-csrf-token"
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def current_session(request: Request) -> Optional[Session]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 128:
        return None
    return request.app.state.accounts.get_session(token)


def require_user(request: Request) -> Session:
    """Any signed-in user. Changes also need the session's CSRF token in a header."""
    session = current_session(request)
    if session is None:
        raise HTTPException(401, "Please sign in.")
    if request.method in UNSAFE_METHODS:
        check_origin(request)
        sent = request.headers.get(CSRF_HEADER, "").encode()
        if not hmac.compare_digest(sent, session.csrf_token.encode()):
            raise HTTPException(403, "Your session token is missing or out of date. Reload the page.")
    return session


def require_admin(session: Session = Depends(require_user)) -> Session:
    if not session.user.is_admin:
        raise HTTPException(403, "Only admins can do this.")
    return session


def set_session_cookie(response: Response, token: str, secure: bool) -> None:
    # HttpOnly: invisible to JavaScript. SameSite=Strict: never sent from other sites.
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_MAX_S, httponly=True, secure=secure, samesite="strict", path="/"
    )


def clear_session_cookie(response: Response, secure: bool) -> None:
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=secure, samesite="strict", path="/")
