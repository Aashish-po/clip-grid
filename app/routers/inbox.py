"""Build the review inbox from completed clips.

Exclude rejected and posted clips, then check each destination to avoid
offering clips that already have a pending or published post.
"""

from __future__ import annotations

from typing import Any

from fastapi import (
    APIRouter,
)

from app import (
    jobs,
    posting,
    safe,
)

router = APIRouter()


# ================================================================ Inbox API


@router.get("/api/inbox")
def list_inbox() -> dict[str, Any]:
    all_jobs = jobs.list_jobs()
    inbox: list[dict[str, Any]] = []
    for job in all_jobs:
        for clip in job["clips"]:
            if (
                clip.get("status") == "done"
                and not clip.get("posted")
                and not clip.get("rejected")
            ):
                already_queued = False
                for post_list in clip.get("posts", {}).values():
                    state = post_list.get("state", post_list.get("status"))
                    if state in (
                        posting.OPEN_STATES
                        + (posting.PENDING_REVIEW, posting.PUBLISHED)
                    ):
                        already_queued = True
                        break
                if not already_queued:
                    transcript = clip.get("transcript") or jobs.spoken_in(job, clip)
                    inbox.append(
                        {
                            "jobId": job["id"],
                            "clipId": clip["id"],
                            "clipVersion": int(clip.get("version", 0)),
                            "clip": {**clip, "transcript": transcript},
                            "creator": job["creator"],
                            "sourceKind": jobs.source_kind(job),
                            "title": clip.get("title") or clip.get("hook") or "Clip",
                            "score": clip.get("score", 0),
                            "duration": clip.get("end", 0) - clip.get("start", 0),
                            "file": clip.get("file"),
                            "cover": clip.get("cover"),
                            "thumb": clip.get("thumb"),
                            "start": clip.get("start"),
                            "end": clip.get("end"),
                            "transcript": transcript,
                        }
                    )
    inbox.sort(key=lambda x: -float(x["score"]))
    failures = [
        {
            "id": j["id"],
            "title": j.get("title") or j["source"].get("name"),
            "error": safe.friendly(j["error"]) if j.get("error") else None,
        }
        for j in all_jobs
        if j.get("status") == "error"
    ]
    return {"clips": inbox, "failures": failures}
