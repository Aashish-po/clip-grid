"""Zero-leak AI telemetry for ClipGrid's FastAPI backend.

Privacy by design: AIUsageLog stores only integer token counts, model/provider
identifiers, HTTP status codes, and latency—no prompt strings, completions, or
raw headers exist on the data structure.

Supports cross-provider usage normalization for OpenAI Chat Completions,
OpenAI Responses, Anthropic Messages, and Google Gemini.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, Float, Index, Integer, String, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from . import ctx

VALID_TELEMETRY_TASKS = frozenset({"scoring", "captions", "chat"})


telemetry_logger = logging.getLogger("clipgrid.ai.telemetry")


# ============================================================================
# 1. SQLAlchemy Model (Stores Metadata & Counts Only — Zero Prompt/Key Fields)
# ============================================================================


class TelemetryBase(DeclarativeBase):
    pass


class AIUsageLog(TelemetryBase):
    __tablename__ = "ai_usage_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    task: Mapped[str] = mapped_column(
        String(64), nullable=False
    )  # scoring | captions | chat
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    is_fallback: Mapped[bool] = mapped_column(default=False, nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=False,
    )

    __table_args__ = (
        Index("ix_ai_usage_user_created", "user_id", "created_at"),
        Index("ix_ai_usage_user_task_created", "user_id", "task", "created_at"),
    )


# ============================================================================
# 2. Cross-Provider Usage Normalizer
# ============================================================================


@dataclass
class NormalizedUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


def extract_token_usage(payload: dict[str, Any] | None) -> NormalizedUsage:
    """
    Extracts input, output, and cached token counts across OpenAI Chat,
    OpenAI Responses, Anthropic Messages, and Gemini response JSONs.
    Never reads or retains message/content fields.
    """
    if not isinstance(payload, dict):
        return NormalizedUsage()

    # OpenAI / Anthropic standard `usage` object
    usage = payload.get("usage")
    if isinstance(usage, dict):
        input_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        output_tok = int(
            usage.get("completion_tokens") or usage.get("output_tokens") or 0
        )
        prompt_details = (
            usage.get("prompt_tokens_details")
            or usage.get("input_tokens_details")
            or {}
        )
        if not isinstance(prompt_details, dict):
            prompt_details = {}
        cached_tok = int(
            prompt_details.get("cached_tokens")
            or usage.get("cache_read_input_tokens")
            or 0
        )
        # Anthropic reports cache reads and writes separately from uncached input.
        input_tok += int(usage.get("cache_read_input_tokens") or 0)
        input_tok += int(usage.get("cache_creation_input_tokens") or 0)
        return NormalizedUsage(
            input_tokens=input_tok,
            output_tokens=output_tok,
            cached_tokens=cached_tok,
        )

    # Google Gemini native `usageMetadata` object
    gemini_usage = payload.get("usageMetadata")
    if isinstance(gemini_usage, dict):
        sent = int(gemini_usage.get("promptTokenCount") or 0)
        total = int(gemini_usage.get("totalTokenCount") or 0)
        return NormalizedUsage(
            input_tokens=sent,
            output_tokens=max(0, total - sent)
            if total
            else int(gemini_usage.get("candidatesTokenCount") or 0)
            + int(gemini_usage.get("thoughtsTokenCount") or 0),
            cached_tokens=int(gemini_usage.get("cachedContentTokenCount") or 0),
        )

    return NormalizedUsage()


# ============================================================================
# 3. Context Manager for Timing & Status Capture
# ============================================================================


@dataclass
class AIRequestMetrics:
    user_id: str
    task: str
    provider: str
    model_id: str
    is_fallback: bool = False
    status_code: int = 200
    latency_ms: float = 0.0
    usage: NormalizedUsage = field(default_factory=NormalizedUsage)


@contextmanager
def track_ai_call(
    *,
    user_id: str,
    task: str,
    provider: str,
    model_id: str,
    is_fallback: bool = False,
) -> Iterator[AIRequestMetrics]:
    """
    Times an outbound provider call and records status + token counts even if
    an exception is raised mid-request.
    """
    metrics = AIRequestMetrics(
        user_id=user_id,
        task=task,
        provider=provider,
        model_id=model_id,
        is_fallback=is_fallback,
    )
    start = time.perf_counter()
    try:
        yield metrics
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        if status is None:
            resp = getattr(exc, "response", None)
            if resp is not None:
                status = getattr(resp, "status_code", None)
        metrics.status_code = int(status or 502)
        raise
    finally:
        metrics.latency_ms = round((time.perf_counter() - start) * 1000, 2)
        try:
            from . import db

            persist_ai_metrics(lambda: Session(db.engine), metrics)
        except Exception:  # noqa: BLE001 - preserve provider results and errors
            telemetry_logger.warning("AI telemetry unavailable")
        telemetry_logger.info(
            "ai_call user=%s task=%s provider=%s model=%s fallback=%s status=%s latency_ms=%.2f in_tok=%d out_tok=%d cached_tok=%d",
            metrics.user_id,
            metrics.task,
            metrics.provider,
            metrics.model_id,
            metrics.is_fallback,
            metrics.status_code,
            metrics.latency_ms,
            metrics.usage.input_tokens,
            metrics.usage.output_tokens,
            metrics.usage.cached_tokens,
        )


# ============================================================================
# 4. Persistence Helper (Session-Factory Agnostic)
# ============================================================================


def persist_ai_metrics(
    session_factory: Any,
    metrics: AIRequestMetrics,
) -> None:
    """
    Writes a telemetry row using the provided session factory. The factory is
    expected to return a context-managed SQLAlchemy session (sync or async).
    """
    try:
        with session_factory() as session:
            row = AIUsageLog(
                user_id=metrics.user_id,
                task=metrics.task,
                provider=metrics.provider,
                model_id=metrics.model_id,
                is_fallback=metrics.is_fallback,
                status_code=metrics.status_code,
                latency_ms=metrics.latency_ms,
                input_tokens=metrics.usage.input_tokens,
                output_tokens=metrics.usage.output_tokens,
                cached_tokens=metrics.usage.cached_tokens,
            )
            session.add(row)
            session.commit()
        ctx.bump(metrics.user_id)
    except Exception:  # noqa: BLE001 - avoid logging database parameters
        telemetry_logger.warning("Failed to persist AI usage telemetry row")


# ============================================================================
# 5. Per-User Rollup Query Helper (For Quotas & Usage Dashboard)
# ============================================================================


def get_user_usage_summary(
    session: Any,
    user_id: str,
    since: datetime,
    task: str | None = None,
) -> list[dict[str, Any]]:
    """
    Returns token totals, attempt counts, and average latency per provider/model.
    Failed fallback attempts count toward both counters.
    """
    if task is not None and task not in VALID_TELEMETRY_TASKS:
        raise ValueError(
            f"Invalid task filter '{task}'. Expected one of: {sorted(VALID_TELEMETRY_TASKS)}"
        )

    filters = [
        AIUsageLog.user_id == user_id,
        AIUsageLog.created_at >= since,
    ]
    if task is not None:
        filters.append(AIUsageLog.task == task)

    stmt = (
        select(
            AIUsageLog.provider,
            AIUsageLog.model_id,
            func.count(AIUsageLog.id).label("requests"),
            func.count()
            .filter(~AIUsageLog.status_code.between(200, 299))
            .label("failed_requests"),
            func.count().filter(AIUsageLog.is_fallback).label("fallback_requests"),
            func.sum(AIUsageLog.input_tokens).label("total_input_tokens"),
            func.sum(AIUsageLog.output_tokens).label("total_output_tokens"),
            func.sum(AIUsageLog.cached_tokens).label("total_cached_tokens"),
            func.avg(AIUsageLog.latency_ms).label("avg_latency_ms"),
        )
        .where(*filters)
        .group_by(AIUsageLog.provider, AIUsageLog.model_id)
    )

    rows = session.execute(stmt).all()
    return [
        {
            "provider": r.provider,
            "model_id": r.model_id,
            "requests": r.requests,
            "failed_requests": r.failed_requests,
            "fallback_requests": r.fallback_requests,
            "input_tokens": int(r.total_input_tokens or 0),
            "output_tokens": int(r.total_output_tokens or 0),
            "cached_tokens": int(r.total_cached_tokens or 0),
            "avg_latency_ms": round(float(r.avg_latency_ms or 0.0), 2),
        }
        for r in rows
    ]


async def get_user_tokens_last_24h(session: Any, user_id: str) -> int:
    """
    Returns the total token count (input + output) for a user in the last 24 hours.
    Uses async session for FastAPI dependency injection.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import func, select

    cutoff = datetime.now(UTC) - timedelta(hours=24)
    stmt = select(
        func.coalesce(func.sum(AIUsageLog.input_tokens + AIUsageLog.output_tokens), 0)
    ).where(
        AIUsageLog.user_id == user_id,
        AIUsageLog.created_at >= cutoff,
    )
    total = (await session.execute(stmt)).scalar_one()
    return int(total or 0)
