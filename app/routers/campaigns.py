"""Manage campaigns and their branding.

Alongside campaign edits, these routes store and serve logos, record campaign
use and return usage figures.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    File,
    HTTPException,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    Response,
)

from app import (
    campaigns,
    config,
    ctx,
)
from app.http_helpers import (
    _feature_off,
    _lookup,
    _throttle,
    disk_usage_cache,
)

router = APIRouter()


# ================================================================ campaigns


@router.get("/api/campaigns")
def list_campaigns() -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        return _lookup(campaigns.merged)
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e


@router.get("/api/campaigns/{cid}")
def get_campaign(cid: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        return _lookup(campaigns.detail_for_user, cid)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e


@router.post("/api/campaigns")
def create_campaign(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    imported_id = str(body.get("imported_id") or "").strip()
    try:
        imported = campaigns.detail(imported_id) if imported_id else None
        if imported_id and imported is None:
            raise campaigns.NotFound(imported_id)
        return campaigns.own_create(body, imported)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such public campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


def _campaign_key_or_400(key: str) -> str:
    checked = (key or "").strip()
    if not re.fullmatch(
        r"(?:[0-9a-f]{8}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        checked,
    ):
        raise HTTPException(400, "Invalid campaign key")
    return checked


@router.put("/api/campaigns/{key}")
def update_campaign(key: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        return campaigns.own_update(key, body)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/api/campaigns/{key}")
def delete_campaign(key: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    if not campaigns.own_delete(key):
        raise HTTPException(404, "No such campaign")
    return {"ok": True}


@router.post("/api/campaigns/{key}/logo")
async def upload_campaign_logo(
    key: str, file: UploadFile = File(...)
) -> dict[str, Any]:
    try:
        _feature_off(config.CAMPAIGNS)
        key = _campaign_key_or_400(key)
        if campaigns.get_own(key) is None:
            raise campaigns.NotFound(key)
        max_bytes = config.MAX_LOGO_MB * 1024 * 1024
        data = await file.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(
                413, f"That picture is too big. The limit is {config.MAX_LOGO_MB} MB."
            )
        saved = campaigns.set_logo(key, data)
        disk_usage_cache.pop(ctx.uid(), None)
        return saved
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.StorageFull as e:
        raise HTTPException(507, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await file.close()


@router.get("/api/campaigns/{key}/logo")
def get_campaign_logo(key: str) -> Response:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        logo = campaigns.logo_file(key)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    if logo is None:
        raise HTTPException(404, "No campaign logo")
    path, media_type = logo
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.post("/api/campaigns/{key}/use")
def use_campaign(key: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    creator_id = str(body.get("creator_id") or "")
    try:
        return campaigns.use(key, creator_id)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign or creator") from e


@router.get("/api/campaigns/{key}/usage")
def campaign_usage(key: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    try:
        return campaigns.usage(key)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
