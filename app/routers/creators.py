"""Manage tracked creators and their clipping preferences.

Creator actions can start a live session, clip a recent video or update
how much publishing control the creator delegates.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import IntegrityError

from app import (
    creators,
    ctx,
    jobs,
    profiles,
    schemas,
)
from app.db import creators_table, engine
from app.http_helpers import _me
from app.live_manifest import _detect_platform, _resolve_manifest_url

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["creators"])

PlatformType = Literal["youtube", "twitch", "kick"]
WorkflowStageType = Literal["idle", "monitoring", "clipping", "ready"]


class CreatorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    platform: PlatformType
    channel_url: str = Field(..., min_length=5, max_length=512)
    auto_clip_live: bool = False


class CreatorUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    auto_clip_live: bool | None = None
    workflow_stage: WorkflowStageType | None = None


class TriggerClipRequest(BaseModel):
    max_clips: int = Field(default=5, ge=1, le=12)
    live_window_sec: int = Field(default=300, ge=30, le=3600)


class CreatorOut(BaseModel):
    id: int
    name: str
    platform: PlatformType
    channel_url: str
    auto_clip_live: bool
    workflow_stage: WorkflowStageType
    is_live: bool
    clips_generated: int
    last_checked_at: datetime | None = None
    active_job_id: str | None = None


def _row_to_dict(row: Row[Any]) -> dict[str, Any]:
    return dict(row._mapping)


def _current_uid() -> str:
    uid = ctx.uid_or_none()
    if not uid:
        raise HTTPException(status_code=401, detail="Please sign in.")
    return uid


def _fetch_creator_or_404(
    conn: Connection, creator_id: int, user_id: str
) -> dict[str, Any]:
    row = conn.execute(
        select(creators_table).where(
            creators_table.c.id == creator_id,
            creators_table.c.user_id == user_id,
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Creator {creator_id} not found")
    return _row_to_dict(row)


def _enqueue_creator_job(
    creator_id: int,
    mode: Literal["page", "live"],
    max_clips: int = 5,
    live_window_sec: int = 300,
) -> dict[str, Any]:
    user_id = _current_uid()
    with engine.begin() as conn:
        creator = _fetch_creator_or_404(conn, creator_id, user_id)

        if creator["workflow_stage"] == "clipping" and creator["active_job_id"]:
            raise HTTPException(
                status_code=409,
                detail=f"Creator already has an active clipping job ({creator['active_job_id']}).",
            )

        source_payload = {
            "url": creator["channel_url"],
            "mode": mode,
            "creator_id": creator["id"],
            "live_window_sec": live_window_sec,
        }

        job = jobs.create(
            source=source_payload,
            options={"max_clips": max_clips, "aspectRatio": "9:16"},
            enqueue=True,
        )
        job_id = str(job["id"] if isinstance(job, dict) else job.id)

        conn.execute(
            update(creators_table)
            .where(
                creators_table.c.id == creator_id,
                creators_table.c.user_id == user_id,
            )
            .values(
                workflow_stage="clipping",
                active_job_id=job_id,
                last_checked_at=datetime.now(UTC),
            )
        )

    return {
        "job_id": job_id,
        "creator_id": creator_id,
        "mode": mode,
        "workflow_stage": "clipping",
    }


@router.get("/creators", response_model=list[CreatorOut])
def list_creators(stage: WorkflowStageType | None = None) -> list[dict[str, Any]]:
    stmt = (
        select(creators_table)
        .where(creators_table.c.user_id == _current_uid())
        .order_by(creators_table.c.created_at.desc())
    )
    if stage:
        stmt = stmt.where(creators_table.c.workflow_stage == stage)

    with engine.connect() as conn:
        rows = conn.execute(stmt).all()
        return [_row_to_dict(r) for r in rows]


@router.post(
    "/creators", response_model=CreatorOut, status_code=status.HTTP_201_CREATED
)
def create_creator(payload: CreatorCreate) -> dict[str, Any]:
    normalized_url = payload.channel_url.strip().rstrip("/")
    now = datetime.now(UTC)
    user_id = _current_uid()
    values = {
        "user_id": user_id,
        "name": payload.name.strip(),
        "platform": payload.platform,
        "channel_url": normalized_url,
        "auto_clip_live": payload.auto_clip_live,
        "workflow_stage": "monitoring" if payload.auto_clip_live else "idle",
        "is_live": False,
        "clips_generated": 0,
        "active_job_id": None,
        "last_checked_at": None,
        "created_at": now,
    }

    try:
        with engine.begin() as conn:
            result = conn.execute(insert(creators_table).values(**values))
            new_id_row = result.inserted_primary_key
            if new_id_row is None:
                raise HTTPException(status_code=404, detail="Failed to create creator.")
            new_id = new_id_row[0]
            creator = _fetch_creator_or_404(conn, new_id, user_id)
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail="A creator with this channel URL is already saved.",
        )

    # Also create in legacy file-based system for sync compatibility
    try:
        creators.create(
            {
                "name": payload.name.strip(),
                "channel": normalized_url,
                "channels": {payload.platform: normalized_url},
                "auto_clip_live": payload.auto_clip_live,
            }
        )
    except (OSError, ValueError):
        pass  # Legacy create is best-effort for sync

    return creator


@router.patch("/creators/{creator_id}", response_model=CreatorOut)
def update_creator(creator_id: int, payload: CreatorUpdate) -> dict[str, Any]:
    user_id = _current_uid()
    with engine.begin() as conn:
        current = _fetch_creator_or_404(conn, creator_id, user_id)
        updates: dict[str, Any] = {}

        if payload.name is not None:
            updates["name"] = payload.name.strip()

        if payload.auto_clip_live is not None:
            updates["auto_clip_live"] = payload.auto_clip_live
            if current["workflow_stage"] != "clipping":
                updates["workflow_stage"] = (
                    "monitoring" if payload.auto_clip_live else "idle"
                )

        if payload.workflow_stage is not None:
            updates["workflow_stage"] = payload.workflow_stage

        if updates:
            conn.execute(
                update(creators_table)
                .where(
                    creators_table.c.id == creator_id,
                    creators_table.c.user_id == user_id,
                )
                .values(**updates)
            )

        creator = _fetch_creator_or_404(conn, creator_id, user_id)

    # Also update legacy file-based system for sync compatibility
    try:
        legacy_data: dict[str, Any] = {}
        if payload.name is not None:
            legacy_data["name"] = payload.name.strip()
        if payload.auto_clip_live is not None:
            legacy_data["auto_clip_live"] = payload.auto_clip_live
        if legacy_data:
            # Find legacy creator by matching name
            for c in creators.all_creators():
                if c.get("name") == current["name"]:
                    creators.update(c["id"], legacy_data)
                    break
    except (OSError, ValueError):
        pass  # Legacy update is best-effort for sync

    return creator


@router.delete("/creators/{creator_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_creator(creator_id: int) -> None:
    user_id = _current_uid()
    with engine.begin() as conn:
        current = _fetch_creator_or_404(conn, creator_id, user_id)
        conn.execute(
            delete(creators_table).where(
                creators_table.c.id == creator_id,
                creators_table.c.user_id == user_id,
            )
        )

    # Also delete from legacy file-based system for sync compatibility
    try:
        for c in creators.all_creators():
            if c.get("name") == current["name"]:
                creators.delete(c["id"])
                break
    except (OSError, ValueError):
        pass  # Legacy delete is best-effort for sync


@router.post("/creators/{creator_id}/clip-latest")
def clip_creator_latest_page(
    creator_id: int, body: TriggerClipRequest | None = None
) -> dict[str, Any]:
    req = body or TriggerClipRequest()
    return _enqueue_creator_job(
        creator_id=creator_id,
        mode="page",
        max_clips=req.max_clips,
    )


@router.post("/creators/{creator_id}/clip-live")
def clip_creator_live_stream(
    creator_id: int, body: TriggerClipRequest | None = None
) -> dict[str, Any]:
    req = body or TriggerClipRequest()
    return _enqueue_creator_job(
        creator_id=creator_id,
        mode="live",
        max_clips=req.max_clips,
        live_window_sec=req.live_window_sec,
    )


@router.put("/creators/{cid}/autonomy")
def set_creator_autonomy(
    request: Request, cid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "Creator not found")
    level = body.get("level")
    if level is None or not isinstance(level, int) or level < 0 or level > 3:
        raise HTTPException(400, "Autonomy level must be 0, 1, 2, or 3")
    creators.update(cid, {"autonomy": level})
    return {"ok": True, "autonomy": level}


# ================================================================ creators


@router.get("/creator-profiles")
def list_creator_profiles() -> list[Any]:
    rows = list(creators.all_creators())
    for creator in rows:
        if profiles.needs_refresh(creator):
            profiles.refresh(str(creator["id"]))
    return rows


@router.post("/creator-profiles")
def create_creator_profile(body: schemas.CreatorUpdate) -> dict[str, Any]:
    if not (body.name or "").strip():
        raise HTTPException(400, "Give the creator a name.")
    if not body.channel or not creators.platform_key(body.channel):
        raise HTTPException(400, "Enter a YouTube, Twitch or Kick channel URL.")
    try:
        return creators.create(body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/creators/{cid}")
def get_creator(cid: str) -> Any:
    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "No such creator")
    return creator


@router.get("/creators/{cid}/avatar")
def creator_avatar(cid: str) -> Response:
    cid = os.path.basename(cid or "")
    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "No such creator")
    channel = str(creator.get("channel") or "")
    platform = creators.platform_key(channel)
    raw_profiles = creator.get("profiles")
    entries = raw_profiles if isinstance(raw_profiles, dict) else {}
    raw_entry = entries.get(platform)
    entry = raw_entry if isinstance(raw_entry, dict) else {}
    mime = str(entry.get("pic") or "")
    data: bytes | None = None
    if platform and mime in ("image/jpeg", "image/png", "image/webp"):
        try:
            avatar_path = creators.artifact_path(cid, f"avatar-{platform}.img")
            data = avatar_path.read_bytes()
        except (OSError, ValueError):
            data = None

    if data is None:
        # First visit: fetch the channel logo now instead of waiting for a background refresh.
        if not channel or not platform:
            raise HTTPException(404, "No avatar")
        try:
            fetched = profiles.fetch(channel)
        except Exception:  # noqa: BLE001 - any lookup failure means there is no avatar to show
            raise HTTPException(404, "No avatar") from None
        pic = fetched.get("pic")
        if not (
            isinstance(pic, tuple)
            and len(pic) == 2
            and isinstance(pic[0], (bytes, bytearray))
        ):
            raise HTTPException(404, "No avatar")
        data, mime = bytes(pic[0]), str(pic[1])
        try:
            avatar_path = creators.artifact_path(cid, f"avatar-{platform}.img")
            avatar_path.write_bytes(data)
        except (OSError, ValueError):
            raise HTTPException(404, "No avatar") from None
        creators.set_profiles(
            cid,
            {
                **entries,
                platform: {
                    **entry,
                    "platform": fetched["platform"],
                    "name": fetched["name"],
                    "followers": fetched["followers"],
                    "channel": channel,
                    "pic": mime,
                    "at": time.time(),
                },
            },
        )

    return Response(
        data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.put("/creators/{cid}")
@router.put("/creator-profiles/{cid}")
def update_creator_profile(cid: str, body: schemas.CreatorUpdate) -> Any:
    try:
        return creators.update(cid, body.model_dump(exclude_unset=True))
    except KeyError as e:
        raise HTTPException(404, "No such creator") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e


@router.delete("/creator-profiles/{cid}")
def delete_creator_profile(cid: str) -> dict[str, Any]:
    if not creators.delete(cid):
        raise HTTPException(404, "No such creator")
    return {"ok": True}


@router.post("/creators/{cid}/live/start")
def start_creator_live(cid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Start a live recording session for a creator, or return the active session."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app import live as live_mod
    from app.db import engine, live_streams_table

    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "No such creator")

    existing = live_mod.active_for(cid)
    job_id = existing.job["id"] if existing else None
    if not job_id:
        url = str(body.get("url", "")).strip() or None
        try:
            job = live_mod.start_session(creator, url)
            job_id = str(job["id"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    src_url = live_mod.normalize(str(body.get("url") or creator.get("channel") or ""))
    hls_url = ""
    try:
        hls_url, _ = _resolve_manifest_url(src_url)
    except Exception:  # noqa: BLE001 - non-HLS sources simply have no manifest URL
        logger.debug("Could not resolve HLS manifest")

    with engine.begin() as conn:
        found = conn.execute(
            select(live_streams_table).where(live_streams_table.c.id == job_id)
        ).first()
        if not found:
            now = datetime.now(UTC)
            conn.execute(
                live_streams_table.insert().values(
                    id=job_id,
                    platform=_detect_platform(src_url),
                    source_url=src_url,
                    hls_url=hls_url,
                    title=f"{creator.get('name', 'Creator')} Live",
                    creator_name=creator.get("name", "Creator"),
                    thumbnail_url=creator.get("avatar"),
                    viewer_count=None,
                    status="live",
                    started_at=now,
                    updated_at=now,
                )
            )
    return {"jobId": job_id, "streamId": job_id}
