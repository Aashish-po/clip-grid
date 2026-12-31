"""v1 schedule endpoints ."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ... import db, posting
from ...api import errors
from ...api.v1.common import PublishPrincipal, ReadPrincipal
from .schemas import ScheduleActionOut, ScheduleListOut

router = APIRouter(prefix="/schedule", tags=["public_api"])


@router.get("", response_model=ScheduleListOut)
async def list_schedule(p: ReadPrincipal) -> dict[str, Any]:
    """List the caller's scheduled jobs."""
    with db.engine.connect() as conn:
        posts = conn.execute(
            db.posts.select().where(db.posts.c.user_id == p.user_id)
        ).fetchall()
    return {
        "jobs": [
            {
                "id": str(r.id),
                "state": r.state,
                "platform": r.platform,
                "scheduled_at": float(r.scheduled_at or 0),
            }
            for r in posts
        ],
        "total": len(posts),
    }


@router.post("/{pid}/approve", response_model=ScheduleActionOut)
async def approve_schedule(pid: str, p: PublishPrincipal) -> dict[str, Any]:
    """Approve a scheduled job."""
    try:
        post_id = int(pid)
    except ValueError:
        raise errors.invalid_request("The schedule id must be a number.", "pid")
    with db.engine.begin() as conn:
        found = conn.execute(
            db.posts.select().where(
                db.posts.c.id == post_id,
                db.posts.c.user_id == p.user_id,
            )
        ).first()
        if not found:
            raise errors.ApiError(404, "not_found", "Job not found")
        conn.execute(
            db.posts.update()
            .where(
                db.posts.c.id == post_id,
                db.posts.c.user_id == p.user_id,
            )
            .values(state=posting.SCHEDULED)
        )
    return {"approved": pid, "status": posting.SCHEDULED}


@router.post("/{pid}/cancel", response_model=ScheduleActionOut)
async def cancel_schedule(pid: str, p: PublishPrincipal) -> dict[str, Any]:
    """Cancel a scheduled job."""
    try:
        post_id = int(pid)
    except ValueError:
        raise errors.invalid_request("The schedule id must be a number.", "pid")
    with db.engine.begin() as conn:
        found = conn.execute(
            db.posts.select().where(
                db.posts.c.id == post_id,
                db.posts.c.user_id == p.user_id,
            )
        ).first()
        if not found:
            raise errors.ApiError(404, "not_found", "Job not found")
        conn.execute(
            db.posts.update()
            .where(
                db.posts.c.id == post_id,
                db.posts.c.user_id == p.user_id,
            )
            .values(state=posting.CANCELLED)
        )
    return {"approved": None, "status": posting.CANCELLED}
