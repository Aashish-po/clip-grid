"""HTTP helpers shared by job, live and Scheduler routes."""

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from . import jobs


class ContractHTTPError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.detail = detail
        self.meta = meta


def _job_or_404(jid: str) -> Any:
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    if not job:
        raise HTTPException(404, "No such video")
    return job


def _clip_or_404(job: Any, cid: str) -> Any:
    clip = next((c for c in job["clips"] if c.get("id") == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    return clip


def _wire_time(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")
