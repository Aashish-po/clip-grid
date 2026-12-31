"""Single source of every public-API error code .

Every error response on /api/v1 has the same body shape:

    {"error": {"code": ..., "message": ..., ...}}
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

V1_PREFIX = "/api/v1"


class ErrorDetail(BaseModel):
    code: str
    message: str
    reset_at: str | None = None
    retry_after: int | None = None
    required_scope: str | None = None
    estimated_credits: int | None = None
    field: str | None = None


class ErrorBody(BaseModel):
    error: ErrorDetail


class ApiError(Exception):
    """A public-API error with a stable, machine-readable code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra

    def model(self) -> ErrorBody:
        return ErrorBody(
            error=ErrorDetail(code=self.code, message=self.message, **self.extra)
        )

    def body(self) -> dict[str, Any]:
        return self.model().model_dump(exclude_none=True)

    def response(self) -> JSONResponse:
        return JSONResponse(self.body(), status_code=self.status)


def invalid_key(
    message: str = "That API key is missing, unknown, revoked or expired.",
) -> ApiError:
    return ApiError(401, "invalid_key", message)


def insufficient_scope(required: str) -> ApiError:
    return ApiError(
        403,
        "insufficient_scope",
        f"This key lacks the required scope: {required}.",
        required_scope=required,
    )


def rate_limited(retry_after: int, reset_at: str | None = None) -> ApiError:
    return ApiError(
        429,
        "rate_limited",
        "Too many requests with this key. Wait and retry.",
        retry_after=retry_after,
        reset_at=reset_at,
    )


def monthly_credit_cap(reset_at: str) -> ApiError:
    # Deliberate divergence: 403, not 429. Agent frameworks treat 429 as
    # transient and retry forever; a monthly cap is not transient.
    return ApiError(
        403,
        "monthly_credit_cap",
        "The monthly credit cap for this key's owner is reached.",
        reset_at=reset_at,
    )


def concurrency_cap(retry_after: int, reset_at: str | None = None) -> ApiError:
    return ApiError(
        403,
        "concurrency_cap",
        "Too many jobs are in flight for this key. Wait for one to finish.",
        retry_after=retry_after,
        reset_at=reset_at,
    )


def spend_ceiling_exceeded(estimated_credits: int) -> ApiError:
    return ApiError(
        403,
        "spend_ceiling_exceeded",
        "maxCredits is below the quoted cost of this call.",
        estimated_credits=estimated_credits,
    )


def idempotency_conflict() -> ApiError:
    return ApiError(
        409,
        "idempotency_conflict",
        "This Idempotency-Key was already used with a different request body.",
    )


def invalid_request(message: str, field: str | None = None) -> ApiError:
    extra: dict[str, Any] = {}
    if field:
        extra["field"] = field
    return ApiError(422, "invalid_request", message, **extra)


def queue_saturated(retry_after: int) -> ApiError:
    return ApiError(
        503,
        "queue_saturated",
        "The server has no worker capacity right now. Retry shortly.",
        retry_after=retry_after,
    )


def is_api_error(exc: Exception) -> bool:
    return isinstance(exc, ApiError)


async def api_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """FastAPI exception handler turning ApiError into the v1 body shape."""
    if not isinstance(exc, ApiError):
        raise exc
    return exc.response()


def as_http_exception(exc: ApiError) -> HTTPException:
    """Bridge for code paths that still raise HTTPException."""
    return HTTPException(status_code=exc.status, detail=exc.body())
