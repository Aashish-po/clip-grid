"""Collect library entries across the current user's jobs.

Keep job and clip IDs together for editor links and count clips that lack
an ID so the client can explain missing entries.
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from app import account, jobs, posting
from app.api_contracts import ContractHTTPError, _clip_or_404, _job_or_404

router = APIRouter(tags=["library"])


@router.get("/api/library")
def list_library(response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    clips: list[dict[str, Any]] = []
    unaddressable_count = 0

    for raw_job in jobs.list_jobs():
        job = jobs.public(raw_job)
        source = job.get("source") or {}
        for clip in job.get("clips", []):
            if clip.get("rejected"):
                continue
            clip_id = clip.get("id")
            if not clip_id:
                unaddressable_count += 1
                continue

            start = clip.get("start") or 0
            end = clip.get("end") or 0
            clips.append(
                {
                    "jobId": job["id"],
                    "clipId": clip_id,
                    "clipVersion": clip.get("version") or 0,
                    "clip": clip,
                    "creator": job.get("creator"),
                    "title": clip.get("title")
                    or clip.get("hook")
                    or job.get("title")
                    or "Untitled",
                    "score": clip.get("score") or 0,
                    "duration": max(0, end - start) or job.get("duration", 0),
                    "start": start,
                    "end": end,
                    "status": clip.get("status"),
                    "ratio": clip.get("ratio"),
                    "tags": clip.get("tags"),
                    "sourceUrl": source.get("url"),
                    "sourceKind": jobs.source_kind(raw_job),
                }
            )

    return {"clips": clips, "unaddressableCount": unaddressable_count}


@router.delete("/api/library/{jid}/{cid}")
def delete_library_clip(jid: str, cid: str) -> dict[str, Any]:
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    if clip.get("status") in ("queued", "rendering"):
        raise ContractHTTPError(
            409,
            "CLIP_BUSY",
            "This clip is still being made. Wait for it to finish first.",
        )
    if not posting.cancel_clip_deliveries(job["id"], clip["id"]):
        raise ContractHTTPError(
            409,
            "DELIVERY_ALREADY_QUEUED",
            "This clip already has a delivery. Manage it from the Scheduler.",
        )
    try:
        deleted = account.delete_clip(job["id"], clip["id"])
    except account.Busy as exc:
        raise ContractHTTPError(409, "CLIP_BUSY", str(exc)) from exc
    if not deleted:
        raise HTTPException(404, "No such clip")
    return {"jobId": job["id"], "clipId": clip["id"], "deleted": True}
