from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import IntegrityError

from app import creators as creators_legacy
from app import ctx, jobs
from app.db import creators_table, engine

router = APIRouter(prefix="/api/creators", tags=["creators"])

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


@router.get("", response_model=list[CreatorOut])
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


@router.post("", response_model=CreatorOut, status_code=status.HTTP_201_CREATED)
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
        creators_legacy.create(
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


@router.patch("/{creator_id}", response_model=CreatorOut)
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
            for c in creators_legacy.all_creators():
                if c.get("name") == current["name"]:
                    creators_legacy.update(c["id"], legacy_data)
                    break
    except (OSError, ValueError):
        pass  # Legacy update is best-effort for sync

    return creator


@router.delete("/{creator_id}", status_code=status.HTTP_204_NO_CONTENT)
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
        for c in creators_legacy.all_creators():
            if c.get("name") == current["name"]:
                creators_legacy.delete(c["id"])
                break
    except (OSError, ValueError):
        pass  # Legacy delete is best-effort for sync


@router.post("/{creator_id}/clip-latest")
def clip_creator_latest_page(
    creator_id: int, body: TriggerClipRequest | None = None
) -> dict[str, Any]:
    req = body or TriggerClipRequest()
    return _enqueue_creator_job(
        creator_id=creator_id,
        mode="page",
        max_clips=req.max_clips,
    )


@router.post("/{creator_id}/clip-live")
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
