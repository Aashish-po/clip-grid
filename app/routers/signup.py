"""Register accounts and confirm email ownership.

The signup form creates an account, and separate routes resend verification
messages and process links opened from email.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Request,
)
from fastapi.responses import (
    RedirectResponse,
    Response,
)

from app import (
    auth,
    config,
)
from app.http_helpers import (
    _ip,
    _me,
    _signed_in,
)
from app.spa import _spa_fallback

router = APIRouter()


@router.get("/signup")
def auth_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


@router.post("/api/auth/signup")
def signup(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    if not config.ACCOUNTS:
        raise HTTPException(404, "Sign-up is not available.")
    try:
        auth.throttle("signup:" + _ip(request), 8, 3600)
        user, first = auth.signup(
            str(body.get("email", "")),
            str(body.get("password", "")),
            str(body.get("name", "")),
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    if user is not None and not auth.is_verified(user.id):
        auth.send_verify(user)
    return _signed_in(request, user, first)


@router.post("/api/auth/resend-verification")
def resend_verification(request: Request) -> dict[str, Any]:
    u = _me(request)
    if not u:
        raise HTTPException(401, "Please sign in.")
    if auth.is_verified(u.id):
        return {"verified": True}
    try:
        auth.throttle("verify:" + u.id, 3, 900)
    except auth.AuthError as e:
        raise HTTPException(429, "We've sent a few already.") from e
    from app import mailer

    return {"sent": auth.send_verify(u), "mail_ready": mailer.ready()}


@router.get("/auth/verify")
def verify_email(request: Request, t: str = "") -> RedirectResponse:
    try:
        auth.verify_link(t)
    except auth.AuthError as e:
        return RedirectResponse("/app?verify_error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/app?verified=1", status_code=303)
