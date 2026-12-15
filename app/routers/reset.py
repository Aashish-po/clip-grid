"""Handle password recovery.

A user first requests a reset link, then submits the token from that link
with a replacement password.
"""

from __future__ import annotations

from typing import Any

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
    _signed_in,
)
from app.spa import _spa_fallback

router = APIRouter()


@router.get("/reset")
def reset_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


@router.post("/api/auth/forgot")
def forgot_password(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    email = str(body.get("email", "")).strip().lower()
    try:
        auth.throttle("forgot-ip:" + _ip(request), 10, 3600)
        auth.throttle("forgot:" + email, 3, 3600)
    except auth.AuthError as e:
        raise HTTPException(429, str(e)) from e
    auth.forgot(email)
    return {"ok": True}


@router.post("/api/auth/reset")
def reset_password(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    try:
        auth.throttle("reset-ip:" + _ip(request), 20, 3600)
        user = auth.reset_password(
            str(body.get("token", "")), str(body.get("password", ""))
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return _signed_in(request, user, False)
