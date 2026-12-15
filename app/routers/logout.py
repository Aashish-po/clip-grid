"""Handle the sign-out page and session cleanup.

The browser loads the page with GET and submits a separate POST to end
the current session.
"""

from __future__ import annotations

from fastapi import (
    APIRouter,
    Request,
)
from fastapi.responses import (
    JSONResponse,
    RedirectResponse,
    Response,
)

from app import (
    auth,
    config,
)
from app.spa import _spa_fallback

router = APIRouter()


@router.get("/logout")
def logout_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", status_code=303)
    return _spa_fallback(request, shared=False)


@router.post("/api/auth/logout")
def logout(request: Request) -> JSONResponse:
    auth.end_session(request.cookies.get(auth.COOKIE, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp
