"""Handle visits to the site root.

Local installations open the dashboard directly. Sites with accounts enabled
serve the shared landing page.
"""

from __future__ import annotations

from fastapi import (
    APIRouter,
    Request,
)
from fastapi.responses import (
    RedirectResponse,
    Response,
)

from app import (
    config,
)
from app.spa import _spa_fallback

router = APIRouter()


@router.get("/")
def landing(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)
