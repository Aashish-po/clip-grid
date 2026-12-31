"""v1 clips endpoints ."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ... import jobs
from ...api import errors
from ...api.v1.common import ReadPrincipal
from .schemas import ClipDetailOut, ClipOut

router = APIRouter(prefix="/clips", tags=["public_api"])


@router.get("", response_model=list[ClipOut])
async def list_clips(p: ReadPrincipal) -> list[dict[str, Any]]:
    """List clips across the caller's jobs."""
    out: list[dict[str, Any]] = []
    for job in jobs.list_jobs():
        for clip in job.get("clips", []):
            out.append(
                {
                    "job_id": job.get("id"),
                    "id": clip.get("id"),
                    "title": clip.get("title", ""),
                    "start": clip.get("start"),
                    "end": clip.get("end"),
                    "status": clip.get("status", ""),
                }
            )
    return out


@router.get("/{jid}/{cid}", response_model=ClipDetailOut)
async def get_clip(jid: str, cid: str, p: ReadPrincipal) -> dict[str, Any]:
    """Get a single clip."""
    job = jobs.get(jid)
    if not job:
        raise errors.ApiError(404, "not_found", "No such job.")
    clip = next((c for c in job.get("clips", []) if c.get("id") == cid), None)
    if not clip:
        raise errors.ApiError(404, "not_found", "No such clip.")
    return {"job_id": jid, **clip}
