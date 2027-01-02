"""v1 sources probe endpoint ."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import APIRouter

from ... import media
from ...api import errors
from ...api.v1.common import ReadPrincipal
from ...ingest.base import SourceRef
from .schemas import SourceProbeOut

router = APIRouter(prefix="/sources", tags=["public_api"])
logger = logging.getLogger(__name__)


def sanitize_log(value: object, max_len: int = 200) -> str:
    text = str(value)
    cleaned = "".join(ch if ch.isprintable() else " " for ch in text)
    return cleaned[:max_len]


@router.get("/probe", response_model=SourceProbeOut)
async def probe_source(url: str, p: ReadPrincipal) -> dict[str, Any]:
    """Probe a media URL for title, duration and kind."""
    if not url or len(url) > 1024:
        raise errors.invalid_request("Provide a source url.", "url")
    # Resolve through the DS-07 source registry first. Provider kinds whose
    # probe needs a connection/token are skipped here (existing media.preview
    # keeps serving the yt-dlp path unchanged).
    try:
        from app.ingest import registry as ingest_registry

        src = ingest_registry.resolve(url)
    except (OSError, ValueError):
        src = None
    if src is not None and getattr(src, "kind", "") not in ("public_mp4",):
        ref = SourceRef(kind=src.kind, value=url, auth=None)
        try:
            probed = src.probe(ref)
            return {
                "title": probed.get("title", ""),
                "uploader": "",
                "duration": probed.get("duration_s", 0.0),
                "kind": "video",
            }
        except TypeError:
            logger.debug("probe source %s type error: skipped", sanitize_log(url))
        except (OSError, ValueError, RuntimeError, KeyError):
            logger.debug("probe source %s skipped: falling back", sanitize_log(url))
    try:
        info = media.preview(url)
    except ValueError as exc:
        raise errors.invalid_request(str(exc), "url") from exc
    except (OSError, httpx.HTTPError) as exc:
        raise errors.ApiError(
            400, "invalid_request", "Could not read that link."
        ) from exc
    return {
        "title": info.get("title", ""),
        "uploader": info.get("uploader", ""),
        "duration": info.get("duration"),
        "kind": info.get("kind", "video"),
    }
