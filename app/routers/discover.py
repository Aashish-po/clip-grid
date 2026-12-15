"""Supply the Discover page with channels and streams.

Separate endpoints handle live listings, featured creators, search results
and the images displayed alongside them.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from fastapi import (
    APIRouter,
    HTTPException,
)
from fastapi.responses import (
    Response,
)

from app import (
    config,
    ctx,
    discover,
)
from app.http_helpers import (
    _feature_off,
    _lookup,
    _throttle,
)

router = APIRouter()


@router.get("/api/discover/img")
def discover_image(u: str = "", w: str = "640") -> Response:
    _feature_off(config.DISCOVER or config.CAMPAIGNS)
    _throttle("img:" + ctx.uid(), 600, 60)
    try:
        data, media_type = discover.image(u, w)
    except discover.BadImage as e:
        raise HTTPException(404, "Not Found") from e
    max_age = 240 if "previews-" in urlparse(u).path else 3600
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": f"private, max-age={max_age}"},
    )


@router.get("/api/discover/live")
def discover_live(lang: str = "en", kind: str = "all") -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover:" + ctx.uid(), 40, 60)
    try:
        return _lookup(discover.top_live, lang, kind)
    except discover.Unavailable as e:
        raise HTTPException(503, "Discover is temporarily unavailable.") from e


@router.get("/api/discover/famous")
def discover_famous() -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover:" + ctx.uid(), 40, 60)
    try:
        return _lookup(discover.famous)
    except discover.Unavailable as e:
        raise HTTPException(503, "Discover is temporarily unavailable.") from e


@router.get("/api/discover/search")
def discover_search(q: str = "") -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover-search:" + ctx.uid(), 30, 60)
    try:
        return _lookup(discover.search, q)
    except discover.Unavailable as e:
        raise HTTPException(503, "Discover is temporarily unavailable.") from e
