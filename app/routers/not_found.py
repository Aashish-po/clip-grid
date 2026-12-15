"""Handle unmatched paths under /app.

Return the frontend shell so client routing can resolve deep links and
display the missing-page view for unknown destinations.
"""

from __future__ import annotations

from fastapi import (
    APIRouter,
    Request,
)
from fastapi.responses import (
    Response,
)

from app.spa import _spa_fallback

router = APIRouter()


@router.get("/app/{rest:path}")
def app_page(request: Request, rest: str = "") -> Response:
    return _spa_fallback(request, shared=False)
