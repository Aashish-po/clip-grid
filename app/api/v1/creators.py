"""v1 creators endpoints ."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ... import creators
from ...api import errors
from ...api.v1.common import ReadPrincipal
from .schemas import CreatorOut

router = APIRouter(prefix="/creators", tags=["public_api"])


@router.get("", response_model=list[CreatorOut])
async def list_creators(p: ReadPrincipal) -> list[dict[str, Any]]:
    """List the caller's tracked creators."""
    rows = creators.all_creators()
    return [
        {
            "id": c.get("id"),
            "name": c.get("name", ""),
            "platform": c.get("platform", "youtube"),
            "channel_url": c.get("channel_url", ""),
            "auto_clip_live": bool(c.get("auto_clip_live")),
            "workflow_stage": c.get("workflow_stage", "idle"),
            "is_live": bool(c.get("is_live")),
            "clips_generated": int(c.get("clips_generated", 0)),
        }
        for c in rows
    ]


@router.get("/{cid}", response_model=CreatorOut)
async def get_creator(cid: str, p: ReadPrincipal) -> dict[str, Any]:
    """Get one creator by id."""
    c = creators.get(cid)
    if not c:
        raise errors.ApiError(404, "not_found", "No such creator.")
    return dict(c)
