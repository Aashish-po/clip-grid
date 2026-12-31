"""v1 jobs endpoints: submit, get, list, cancel jobs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request, status
from fastapi.responses import JSONResponse

from ... import config, jobs
from ...api import errors, idempotency
from ...api.v1.common import ReadPrincipal, WritePrincipal
from ...api.v1.schemas import JobAccepted, JobStatus
from . import schemas

router = APIRouter(prefix="/jobs", tags=["public_api"])


@router.get("", response_model=list[JobStatus])
async def list_jobs(p: ReadPrincipal) -> list[dict[str, Any]]:
    """List the caller's jobs."""
    rows = jobs.list_jobs()
    return [_job_status(j) for j in rows]


@router.get("/{jid}", response_model=JobStatus)
async def get_job(jid: str, p: ReadPrincipal) -> dict[str, Any]:
    """Get a single job's status."""
    job = jobs.get(jid)
    if not job:
        raise errors.ApiError(404, "not_found", "No such job.")
    return _job_status(job)


@router.post("", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def submit_job(
    request: Request,
    p: WritePrincipal,
    idem_key: str | None = Header(default=None, alias="Idempotency-Key"),
    wait: int | None = None,
) -> JSONResponse:
    """Submit a new clipping job (async; returns job_id + poll URL)."""
    if not idem_key:
        raise errors.invalid_request(
            "Idempotency-Key header is required.", "Idempotency-Key"
        )

    body = await request.json()
    fp = idempotency.fingerprint("POST", str(request.url.path), body)

    # Replay: return the stored response exactly once.
    stored = idempotency.lookup(p.user_id, idem_key, fp)
    if stored is not None:
        code, response = stored
        return JSONResponse(
            response, status_code=code, headers={"Idempotency-Replayed": "true"}
        )

    idempotency.check_fingerprint(p.user_id, idem_key, fp)

    # Validate the submit payload.
    try:
        payload = schemas.JobSubmit.model_validate(body)
    except Exception as exc:
        raise errors.invalid_request(str(exc)) from exc

    if not payload.source.is_valid():
        raise errors.invalid_request(
            "Provide source.url or source.upload_id.", "source"
        )

    # Estimate credits: local pipeline is free (0).
    estimated = 0

    options: dict[str, Any] = {"max_clips": payload.count}
    if payload.layout:
        options["layout"] = payload.layout
    if payload.template_id:
        options["template"] = payload.template_id

    source: dict[str, Any] = (
        {"type": "url", "url": payload.source.url}
        if payload.source.url
        else {"upload_id": payload.source.upload_id}
    )

    try:
        job = jobs.create(
            source=source,
            options=options,
            enqueue=True,
            creator=payload.creator_id,
        )
    except errors.ApiError:
        raise
    except Exception as exc:
        raise errors.ApiError(400, "invalid_request", str(exc)) from exc

    job_id = str(job["id"])
    accepted = JobAccepted(
        job_id=job_id,
        status="queued",
        poll=f"{config.API_V1_PREFIX}/jobs/{job_id}",
        estimated_credits=estimated,
    ).model_dump()
    idempotency.store(p.user_id, idem_key, fp, status.HTTP_202_ACCEPTED, accepted)
    if wait:
        import asyncio

        deadline = __import__("time").time() + min(int(wait), 30)
        while __import__("time").time() < deadline:
            current = jobs.get(job_id)
            if current and current.get("status") not in ("queued", "running"):
                accepted["status"] = str(current.get("status"))
                break
            await asyncio.sleep(1)
    return JSONResponse(accepted, status_code=status.HTTP_202_ACCEPTED)


@router.post("/{jid}/cancel", response_model=JobStatus)
async def cancel_job(jid: str, p: WritePrincipal) -> dict[str, Any]:
    """Cancel a queued or running job."""
    job = jobs.get(jid)
    if not job:
        raise errors.ApiError(404, "not_found", "No such job.")
    # Best-effort cancel: mark and leave it to the worker/cleanup path.
    if job.get("status") in ("completed", "done", "failed"):
        return _job_status(job)
    jobs.cancel(jid)
    return _job_status({**job, "status": "cancelled"})


def _job_status(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": job.get("id", ""),
        "status": job.get("status", "queued"),
        "created": float(job.get("created", 0)),
        "clips": job.get("clips", []),
        "error": job.get("error"),
        "stage": job.get("stage"),
    }
