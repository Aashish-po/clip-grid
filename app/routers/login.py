"""Handle sign-in and external identity provider callbacks.

The login page can submit local credentials or complete a provider flow
through the GitHub, Google or Apple callback routes.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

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


@router.get("/login")
def auth_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


@router.get("/auth/github/start")
def github_start() -> RedirectResponse:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    try:
        url, _ = auth.github_url(next_path="/app")
        return RedirectResponse(url, 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=github", 303)


@router.get("/auth/github/callback")
def github_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/app?oauth_error=github", 303)
    try:
        user, _first, _nxt = auth.github_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError as e:
        return RedirectResponse(
            "/app?" + urlencode({"oauth_error": f"github: {e}"}), status_code=303
        )
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=github", 303)


@router.get("/auth/google/callback")
def google_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/login?error=google", 303)
    try:
        user, _first, _nxt = auth.google_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError:
        return RedirectResponse("/login?error=google", 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/login?error=google", 303)


@router.get("/auth/apple/start")
def apple_start() -> RedirectResponse:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    try:
        url, _ = auth.apple_url(next_path="/app")
        return RedirectResponse(url, 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=apple", 303)


@router.get("/auth/apple/callback")
def apple_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/app?oauth_error=apple", 303)
    try:
        user, _first, _nxt = auth.apple_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError as e:
        return RedirectResponse(
            "/app?" + urlencode({"oauth_error": f"apple: {e}"}), status_code=303
        )
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=apple", 303)


@router.post("/api/auth/login")
def login(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    if not config.ACCOUNTS:
        raise HTTPException(404, "Sign-in is not available.")
    email = str(body.get("email", "")).strip().lower()
    try:
        auth.throttle("login-ip:" + _ip(request), 9, 600)
        if email:
            auth.throttle("login-email:" + email[:254], 12, 600)
        user = auth.login(email, str(body.get("password", "")))
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return _signed_in(request, user, False)
