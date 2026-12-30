"""Public API v1 schemas. Stable across /api/v1."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    reset_at: str | None = None  # RFC 3339 UTC; quota caps only
    retry_after: int | None = None  # seconds; transient conditions only
    required_scope: str | None = None
    estimated_credits: int | None = None
    field: str | None = None


class ErrorBody(BaseModel):
    error: ErrorDetail


class SourceRef(BaseModel):
    url: str | None = Field(None, min_length=5, max_length=512)
    upload_id: str | None = Field(None, min_length=1, max_length=64)

    def is_valid(self) -> bool:
        return bool(self.url or self.upload_id)


class JobSubmit(BaseModel):
    source: SourceRef
    creator_id: str | None = Field(None, max_length=64)
    template_id: str | None = Field(None, max_length=64)
    layout: str | None = Field(None, max_length=32)
    count: int = Field(default=5, ge=1, le=20)


class JobAccepted(BaseModel):
    job_id: str
    status: Literal["queued", "running"]
    poll: str
    estimated_credits: int  # 0 when the operation is free (local pipeline)


class JobStatus(BaseModel):
    job_id: str
    status: str
    created: float
    clips: list[dict[str, Any]] = []
    error: str | None = None
    stage: str | None = None


class CreatorOut(BaseModel):
    id: Any
    name: str
    platform: str
    channel_url: str


class TemplateOut(BaseModel):
    id: str
    name: str
    look: dict[str, Any]


class ScheduleItem(BaseModel):
    id: int
    state: str
    platform: str
    scheduled_at: float | None = None


class UsageOut(BaseModel):
    """Introspection: agrees with the enforcement path to within one request."""

    requests_used: int
    requests_remaining: int | None  # None = unlimited
    requests_reset_at: str | None = None
    credits_used: int
    credits_remaining: int | None
    credits_reset_at: str | None = None
    in_flight_jobs: int
    concurrency_cap: int | None


class KeyCreateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: ["read"])


class KeyCreatedOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    secret: str  # shown exactly once
    expires_at: float | None = None


class KeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    created_at: float
    last_used_at: float | None = None
    expires_at: float | None = None
    revoked_at: float | None = None


class WebhookEvent(BaseModel):
    """The signed outbound envelope (API-06)."""

    id: str  # evt_<ulid>, unique and stable across retries
    type: str  # "job.completed", "post.published", "post.failed"
    created_at: str
    data: dict[str, Any]
