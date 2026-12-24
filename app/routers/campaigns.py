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
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    Response,
)
from starlette.datastructures import UploadFile as StarletteUploadFile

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


@router.get("/api/campaigns/earnings")
def get_campaign_earnings(
    status: str = "",
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
    campaign_key: str = "",
) -> JSONResponse:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        summary = campaigns.earnings_summary(
            status=status,
            date_from=date_from,
            date_to=date_to,
            campaign_key=campaign_key,
        )
        return JSONResponse(summary, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/campaigns/earnings.csv")
def export_campaign_earnings_csv(
    status: str = "",
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
    campaign_key: str = "",
) -> Response:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        body = campaigns.earnings_csv(
            status=status,
            date_from=date_from,
            date_to=date_to,
            campaign_key=campaign_key,
        )
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="clipgrid-earnings.csv"',
            "Cache-Control": "no-store",
        },
    )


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


_KEY_HEX = {ch: ch for ch in "0123456789abcdef"}
_KEY_DASH = {"-": "-"}
_SUB_ID_RE = re.compile(r"^sub_[0-9a-f]{8,24}$")


def _campaign_key_or_400(key: str) -> str:
    checked = (key or "").strip().lower()
    if not re.fullmatch(
        r"(?:[0-9a-f]{8}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        checked,
    ):
        raise HTTPException(400, "Invalid campaign key")
    return "".join(_KEY_HEX[ch] if ch in _KEY_HEX else _KEY_DASH[ch] for ch in checked)


def _sub_id_or_400(sub_id: str) -> str:
    checked = (sub_id or "").strip().lower()
    if not _SUB_ID_RE.fullmatch(checked):
        raise HTTPException(404, "No such submission")
    return "sub_" + "".join(_KEY_HEX[ch] for ch in checked[4:])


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


@router.post("/api/campaigns/{key}/generate-clips")
def generate_campaign_clips(key: str, body: dict[str, Any] = Body(...)) -> JSONResponse:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        result = campaigns.start_clip_job(key, body)
        return JSONResponse(result, status_code=202)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/campaigns/{key}/submissions")
def list_campaign_submissions(key: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        return {"campaign": key, "submissions": campaigns.list_submissions(key)}
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e


@router.post("/api/campaigns/{key}/submissions")
async def create_campaign_submission(key: str, request: Request) -> JSONResponse:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    content_type = (request.headers.get("content-type") or "").lower()
    uploaded: StarletteUploadFile | None = None
    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            raw_file = form.get("file")
            if not isinstance(raw_file, StarletteUploadFile):
                raise ValueError("Attach a video clip file in the 'file' field.")
            uploaded = raw_file
            max_bytes = config.MAX_CLIP_MB * 1024 * 1024
            data = await uploaded.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise HTTPException(
                    413,
                    f"That clip is too big. The limit is {config.MAX_CLIP_MB} MB.",
                )
            meta = {
                name: form.get(name)
                for name in ("platform", "post_url", "source_url", "render_vertical")
                if name in form
            }
            saved = campaigns.create_submission_from_upload(
                key, uploaded.filename or "clip.mp4", data, meta
            )
            disk_usage_cache.pop(ctx.uid(), None)
            return JSONResponse(saved, status_code=201)

        try:
            raw_body = await request.json()
        except ValueError as e:
            raise ValueError("Send a valid JSON body or multipart clip upload.") from e
        if not isinstance(raw_body, dict):
            raise TypeError("JSON body must be an object.")
        saved = campaigns.create_submission_from_job(key, raw_body)
        return JSONResponse(saved, status_code=201)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign or clip") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e
    except campaigns.StorageFull as e:
        raise HTTPException(507, str(e)) from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e
    finally:
        if uploaded is not None:
            await uploaded.close()


@router.post("/api/campaigns/{key}/join")
def join_campaign(
    key: str,
    body: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    payload = body if isinstance(body, dict) else {}
    auto_import = bool(payload.get("auto_import", True))
    try:
        return campaigns.join_campaign(key, auto_import=auto_import)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, "Campaigns are temporarily unavailable.") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/api/campaigns/{key}/join", status_code=204)
def leave_campaign(key: str) -> Response:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        campaigns.leave_campaign(key)
        return Response(status_code=204)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign membership") from e
    except campaigns.Conflict as e:
        raise HTTPException(409, str(e)) from e


@router.patch("/api/campaigns/{key}/submissions/{sub_id}")
def update_campaign_submission(
    key: str,
    sub_id: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        return campaigns.update_submission(key, sub_id, body)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such submission") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/campaigns/{key}/submissions/{sub_id}/video")
def get_campaign_submission_video(key: str, sub_id: str) -> Response:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        found = campaigns.submission_video_file(key, sub_id)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such submission") from e
    if found is None:
        raise HTTPException(404, "No video file for this submission")
    path, media_type = found
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.delete("/api/campaigns/{key}/submissions/{sub_id}")
def delete_campaign_submission(key: str, sub_id: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    if not campaigns.delete_submission(key, sub_id):
        raise HTTPException(404, "No such submission")
    disk_usage_cache.pop(ctx.uid(), None)
    return {"ok": True}
