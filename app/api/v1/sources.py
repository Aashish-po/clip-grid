"""v1 sources probe endpoint ."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ... import media
from ...api import errors
from ...api.v1.common import ReadPrincipal
from .schemas import SourceProbeOut

router = APIRouter(prefix="/sources", tags=["public_api"])


@router.get("/probe", response_model=SourceProbeOut)
async def probe_source(url: str, p: ReadPrincipal) -> dict[str, Any]:
    """Probe a media URL for title, duration and kind."""
    if not url or len(url) > 1024:
        raise errors.invalid_request("Provide a source url.", "url")
    try:
        info = media.preview(url)
    except ValueError as exc:
        raise errors.invalid_request(str(exc), "url") from exc
    except Exception as exc:
        raise errors.ApiError(
            400, "invalid_request", "Could not read that link."
        ) from exc
    return {
        "title": info.get("title", ""),
        "uploader": info.get("uploader", ""),
        "duration": info.get("duration"),
        "kind": info.get("kind", "video"),
    }
