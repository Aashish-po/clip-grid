"""Manage live capture and playback for the Live Console.

Stream routes expose status, settings and manual clipping. Playback routes
serve buffered segments and proxy upstream HLS playlists.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import re
import socket
import uuid
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote, urljoin, urlparse, urlunparse

import httpx
from fastapi import (
    APIRouter,
    Body,
    HTTPException,
    Query,
    Request,
)
from fastapi.responses import (
    FileResponse,
    Response,
    StreamingResponse,
)
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, update

from app import (
    auth,
    config,
    creators,
    ctx,
    jobs,
    profiles,
)
from app import live as live_mod
from app.api_contracts import ContractHTTPError, _job_or_404
from app.db import engine, live_streams_table
from app.live_manifest import _detect_platform, _resolve_manifest_url

router = APIRouter(prefix="/api/live", tags=["live"])


def _sanitize_for_log(value: Any) -> str:
    """Return a single-line, log-safe representation of user-controlled input."""
    return str(value).replace("\r", "").replace("\n", "")


log = logging.getLogger("clipgrid.live")

# Cache refreshed master manifests for 25 minutes so signed CDN URLs don't expire mid-stream.
MANIFEST_TTL = 25 * 60
_MANIFEST_CACHE_MAX = 1000
_manifest_cache: dict[str, tuple[str, float]] = {}

# Idempotency cache for (user_id, stream_id, request_id) clip requests.
_CLIP_REQUEST_CACHE_MAX = 5000
_clip_request_cache: dict[tuple[str, str, str], dict[str, Any]] = {}


def _cache_manifest(stream_id: str, hls_url: str, ts: float) -> None:
    _manifest_cache[stream_id] = (hls_url, ts)
    if len(_manifest_cache) > _MANIFEST_CACHE_MAX:
        now = ts
        for key in [
            k for k, (_, t) in _manifest_cache.items() if now - t > MANIFEST_TTL
        ]:
            _manifest_cache.pop(key, None)
        while len(_manifest_cache) > _MANIFEST_CACHE_MAX:
            _manifest_cache.pop(next(iter(_manifest_cache)))


def _cache_clip_request(key: tuple[str, str, str], result: dict[str, Any]) -> None:
    _clip_request_cache[key] = result
    while len(_clip_request_cache) > _CLIP_REQUEST_CACHE_MAX:
        _clip_request_cache.pop(next(iter(_clip_request_cache)))


def _require_uid() -> str:
    uid = ctx.uid_or_none()
    if not uid:
        raise HTTPException(status_code=401, detail="Please sign in.")
    return uid


def _session_owned(session: Any) -> bool:
    """True if the session belongs to the signed-in user.

    Sessions recorded before ownership was tracked have no ``user`` on the job;
    those stay reachable (they predate multi-user rows). A session that names a
    different owner is never touched.
    """
    if session is None:
        return False
    job = session.job if isinstance(getattr(session, "job", None), dict) else {}
    owner = job.get("user")
    uid = ctx.uid_or_none()
    return not owner or not uid or str(owner) == uid


# ---------------------------------------------------------------------------
# Request / Response Schemas
# ---------------------------------------------------------------------------


class ConnectLiveStreamRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    title: str | None = Field(default=None, max_length=255)
    creator_id: str | None = Field(default=None, max_length=64)


class InstantLiveClipRequest(BaseModel):
    duration_sec: int = Field(default=60, ge=10, le=600)
    request_id: Optional[str] = Field(default=None, max_length=128)  # noqa: UP045
    hls_url: str | None = None
    source_url: str | None = None
    aspect_ratio: Literal["9:16", "1:1", "16:9"] = "9:16"


class LiveAiSettingsRequest(BaseModel):
    # Accept both camelCase (status-response style) and snake_case keys.
    model_config = ConfigDict(populate_by_name=True)

    analysisEveryMin: int | None = Field(
        default=None,
        ge=1,
        le=60,
        validation_alias=AliasChoices("analysisEveryMin", "ai_every_min"),
    )
    autoClip: bool | None = Field(
        default=None, validation_alias=AliasChoices("autoClip", "auto_clip")
    )
    minScore: int | None = Field(
        default=None,
        ge=config.CLIP_SCORE_FLOOR,
        le=100,
        validation_alias=AliasChoices("minScore", "min_score"),
    )


# ---------------------------------------------------------------------------
# SSRF Validation & URL Helpers
# ---------------------------------------------------------------------------


def _is_blocked_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.strip("[]"))
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_public_host(host: str, port: int) -> tuple[list[Any], str]:
    """DNS-resolve ``host`` and reject any non-public resolved address.

    Returns ``(addr_infos, first_ip)`` so callers can pin connections to the
    verified public IP instead of re-resolving at request time.
    """
    try:
        addr_infos = socket.getaddrinfo(host, port)
    except socket.gaierror as exc:
        raise HTTPException(
            status_code=502, detail=f"DNS resolution failed: {exc}"
        ) from exc
    if not addr_infos:
        raise HTTPException(status_code=502, detail="DNS returned no addresses")
    for info in addr_infos:
        if _is_blocked_ip(str(info[4][0])):
            raise HTTPException(
                status_code=403, detail="Blocked non-public upstream IP"
            )
    return addr_infos, str(addr_infos[0][4][0])


def _validate_public_http_url(raw_url: str) -> str:
    """Validate that `raw_url` uses http/https and resolves strictly to public IP addresses.

    Returns a canonical URL rebuilt from the checked scheme, host, port, path
    and query only, so userinfo and fragments in the supplied URL can never
    reach the upstream request.
    """
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Invalid upstream stream URL")
    try:
        port = parsed.port
    except ValueError:
        raise HTTPException(
            status_code=400, detail="Invalid upstream stream URL"
        ) from None
    default_port = 443 if parsed.scheme == "https" else 80

    host = parsed.hostname.lower()
    if (
        host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}  # nosec B104
        or host.endswith((".local", ".internal"))
    ):
        raise HTTPException(status_code=403, detail="Upstream host is not permitted")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is not None and _is_blocked_ip(str(ip_literal)):
        raise HTTPException(status_code=403, detail="Upstream host is not permitted")

    _resolve_public_host(host, port or default_port)

    host_header = f"[{host}]" if ":" in host else host
    netloc = (
        host_header if not port or port == default_port else f"{host_header}:{port}"
    )
    return urlunparse((parsed.scheme, netloc, parsed.path, "", parsed.query, ""))


async def _validate_httpx_redirect_hop(request: httpx.Request) -> None:
    """Validate every outbound request and 30x redirect hop against SSRF rules."""
    _validate_public_http_url(str(request.url))


_proxy_client = httpx.AsyncClient(
    timeout=httpx.Timeout(15.0, connect=5.0),
    follow_redirects=True,
    max_redirects=5,
    event_hooks={"request": [_validate_httpx_redirect_hop]},
    headers={
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    },
)


def _row_to_dict(row: Any) -> dict[str, Any]:
    return dict(row._mapping)


# ---------------------------------------------------------------------------
# Live Session & Telemetry Helpers
# ---------------------------------------------------------------------------


def _find_active_live_session(
    stream_id: str, source_url: str = ""
) -> live_mod.Session | None:
    sessions = getattr(live_mod, "SESSIONS", None)
    if not isinstance(sessions, dict):
        return None

    direct = sessions.get(stream_id)
    if direct and not direct.finished and not direct.user_stopped:
        return direct  # type: ignore[no-any-return]

    norm_url = live_mod.normalize(source_url) if source_url else ""
    for session in sessions.values():
        if session.finished or session.user_stopped:
            continue
        job_obj = session.job if isinstance(session.job, dict) else {}
        if (
            job_obj.get("id") == stream_id
            or (job_obj.get("source") or {}).get("stream_id") == stream_id
        ):
            return session  # type: ignore[no-any-return]
        if (
            norm_url
            and live_mod.normalize(str((job_obj.get("source") or {}).get("url", "")))
            == norm_url
        ):
            return session  # type: ignore[no-any-return]

    return None


def _find_owned_session(
    stream_id: str, source_url: str = ""
) -> live_mod.Session | None:
    session = _find_active_live_session(stream_id, source_url)
    return session if _session_owned(session) else None


def _buffer_playlist_url(stream_id: str) -> str:
    """Local rolling-buffer playlist URL when no upstream HLS manifest is playable."""
    session = _find_owned_session(stream_id)
    if session is not None and session.segments:
        return f"/api/live/streams/{stream_id}/buffer.m3u8"
    return ""


def _get_or_start_live_session(
    stream_id: str,
    source_url: str,
    title: str = "Live Stream",
    creator_id: str | None = None,
    user_id: str | None = None,
) -> live_mod.Session:
    """Return the active live_mod.Session for `stream_id`, starting one if not yet recording."""
    existing = _find_active_live_session(stream_id, source_url)
    if existing is not None:
        if _session_owned(existing):
            return existing
        raise ValueError("That live stream belongs to someone else.")

    norm_url = live_mod.normalize(source_url)
    uid = user_id or ctx.uid_or_none() or next(iter(auth.user_ids()), "default")
    with ctx.as_user(uid):
        creator_cfg = (creators.get(creator_id) if creator_id else None) or {
            **creators.DEFAULTS,
            "id": creator_id or stream_id,
            "name": title,
            "channel": norm_url,
        }
        job = jobs.create(
            {
                "type": "live",
                "url": norm_url,
                "name": title,
                "stream_id": stream_id,
            },
            {},
            enqueue=False,
            creator=creator_id,
            kind="live",
        )
        old_id = job["id"]
        if old_id != stream_id:
            with jobs._lock:
                jobs._jobs.pop(old_id, None)
                jobs._by_user.get(job["user"], {}).pop(old_id, None)
                job["id"] = stream_id
                jobs._jobs[stream_id] = job
                jobs._by_user.setdefault(job["user"], {})[stream_id] = job
        job.update(status="live", stage="Connecting to the stream")
        jobs.save(job)
        session = live_mod.Session(job, creator_cfg)
        session.start()
        return session


def _collect_live_job_telemetry(
    stream_id: str,
    fallback_buffer_sec: int,
    source_url: str = "",
) -> dict[str, Any]:
    """Aggregate real bufferSeconds, words, verdicts, and clip status from live.SESSIONS & jobs.all_jobs()."""
    buffer_seconds: float | None = None
    words_count = 0
    pending_clips = 0
    verdicts: list[dict[str, Any]] = []
    manual_requests: list[dict[str, Any]] = []
    level: list[float] = []
    chat: list[float] = []
    checks = 0
    skipped = 0
    tokens = 0
    analysis_every_min = 1
    auto_clip = True

    session = _find_owned_session(stream_id, source_url)
    if session is not None:
        if session.segments:
            buffer_seconds = float(
                max(0.0, session.segments[-1][2] - session.segments[0][1])
            )
        words_count = len(session.words)
        verdicts = list(reversed(session.verdicts))
        level = [round(x) for x in session.db[-60:]]
        sec = int(session.samples / live_mod.SR)
        if session.chat_on or session.chat_total:
            chat = [session.chat.get(t, 0) for t in range(max(0, sec - 60), sec)]
        checks = session.checks
        skipped = session.skipped
        tokens = session.tokens
        analysis_every_min = int(session.settings.get("ai_every_min", 1)) or 1
        auto_clip = bool(session.settings.get("auto_clip", True))
        pending_clips += len(session.manual)
        manual_requests.extend(
            dict(r) for r in list(session.manual_requests.values())[-50:]
        )

    all_jobs = jobs.all_jobs() if hasattr(jobs, "all_jobs") else []
    seen_req_ids = {r.get("requestId") for r in manual_requests if r.get("requestId")}

    for raw_job in all_jobs:
        job = raw_job if isinstance(raw_job, dict) else raw_job.__dict__
        if (
            job.get("user")
            and ctx.uid_or_none()
            and str(job["user"]) != ctx.uid_or_none()
        ):
            continue
        source = job.get("source") or {}
        if source.get("stream_id") != stream_id and job.get("id") != stream_id:
            continue

        job_status = (job.get("status") or "").lower()
        live_snap = job.get("live") if isinstance(job.get("live"), dict) else {}
        meta = job.get("meta") or job.get("progress_meta") or live_snap
        if not isinstance(meta, dict):
            meta = {}

        if buffer_seconds is None:
            raw_buf = (
                meta.get("buffer_sec")
                if "buffer_sec" in meta
                else meta.get("buffer_seconds")
            )
            if isinstance(raw_buf, (int, float)):
                buffer_seconds = float(raw_buf)

        if not words_count and isinstance(meta.get("words"), int):
            words_count = meta["words"]

        for clip in job.get("clips") or []:
            if not isinstance(clip, dict):
                continue
            c_status = (clip.get("status") or "").lower()
            if c_status in {"queued", "rendering"}:
                pending_clips += 1

        if source.get("live_window_sec"):
            clips = job.get("clips") or []
            first_clip = clips[0] if clips and isinstance(clips[0], dict) else None
            first_clip_id = first_clip.get("id") if first_clip else None
            clip_status = (first_clip.get("status") or "").lower() if first_clip else ""

            if (
                job_status in {"queued", "pending", "running", "processing"}
                and not clips
            ):
                pending_clips += 1

            req_id = source.get("request_id")
            if req_id and req_id not in seen_req_ids:
                seen_req_ids.add(req_id)
                if clip_status == "done" or job_status in {
                    "done",
                    "completed",
                    "succeeded",
                }:
                    mapped_state = "completed"
                elif clip_status == "error" or job_status in {"failed", "error"}:
                    mapped_state = "failed"
                elif clip_status == "rendering" or job_status in {
                    "running",
                    "processing",
                }:
                    mapped_state = "processing"
                else:
                    mapped_state = "queued"

                manual_requests.append(
                    {
                        "requestId": req_id,
                        "seconds": int(source.get("live_window_sec") or 60),
                        "state": mapped_state,
                        "clipId": first_clip_id,
                        "error": (first_clip.get("error") if first_clip else None)
                        or job.get("error"),
                    }
                )

    return {
        "hasActiveSession": session is not None,
        "bufferSeconds": round(buffer_seconds, 1)
        if buffer_seconds is not None
        else fallback_buffer_sec,
        "words": words_count,
        "pendingClips": pending_clips,
        "verdicts": verdicts,
        "manualRequests": manual_requests[-50:],
        "level": level,
        "chat": chat,
        "checks": checks or len(verdicts),
        "skipped": skipped,
        "tokens": tokens,
        "analysisEveryMin": analysis_every_min,
        "autoClip": auto_clip,
    }


# ---------------------------------------------------------------------------
# Stream CRUD & Status Routes
# ---------------------------------------------------------------------------


def _creator_by_channel() -> dict[str, dict[str, Any]]:
    """Match live source URLs to saved creators, so each stream can show its real logo."""
    by_url: dict[str, dict[str, Any]] = {}
    for creator in creators.all_creators():
        urls = list((creator.get("channels") or {}).values())
        if creator.get("channel"):
            urls.append(creator["channel"])
        for raw in urls:
            key = live_mod.normalize(str(raw)) if raw else ""
            if key:
                by_url.setdefault(key, creator)
    return by_url


@router.get("/streams")
def list_live_streams() -> list[dict[str, Any]]:
    uid = _require_uid()
    with engine.connect() as conn:
        rows = conn.execute(
            select(live_streams_table)
            .where(live_streams_table.c.user_id == uid)
            .order_by(live_streams_table.c.started_at.desc())
        ).all()
    results = [_row_to_dict(r) for r in rows]
    known_ids = {r["id"] for r in results}
    known_urls = {
        live_mod.normalize(r["source_url"]) for r in results if r.get("source_url")
    }
    by_channel = _creator_by_channel()

    def attach_creator(
        stream: dict[str, Any], creator_obj: dict[str, Any] | None
    ) -> None:
        if not creator_obj:
            return
        stream["creator_id"] = creator_obj.get("id")
        if profiles.needs_refresh(creator_obj):
            profiles.refresh(str(creator_obj["id"]))

    for row in results:
        attach_creator(
            row,
            by_channel.get(live_mod.normalize(str(row.get("source_url") or ""))),
        )

    # Include active sessions started from Discover (Live now) or Creators
    for session in live_mod.active_mine():
        job = session.job if isinstance(session.job, dict) else {}
        jid = str(job.get("id") or "")
        src = job.get("source") or {}
        src_url = str(src.get("url") or "")
        norm_src = live_mod.normalize(src_url) if src_url else ""
        if not jid or jid in known_ids or (norm_src and norm_src in known_urls):
            continue

        creator_obj = creators.get(str(job.get("creator") or "")) or {}
        if creator_obj and profiles.needs_refresh(creator_obj):
            profiles.refresh(str(creator_obj["id"]))
        hls_url = ""
        try:
            hls_url, _ = _resolve_manifest_url(norm_src)
        except Exception:
            # Best-effort: one bad manifest must not fail the whole list.
            log.debug("Failed to resolve manifest for %s", norm_src, exc_info=True)
            hls_url = ""

        results.insert(
            0,
            {
                "id": jid,
                "platform": _detect_platform(norm_src),
                "source_url": norm_src,
                "hls_url": hls_url,
                "title": str(src.get("name") or job.get("name") or "Live Recording"),
                "creator_id": creator_obj.get("id"),
                "creator_name": str(
                    creator_obj.get("name") or src.get("name") or "Creator"
                ),
                "thumbnail_url": creator_obj.get("avatar") or None,
                "viewer_count": None,
                "status": "live",
                "started_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            },
        )
    # Streams started from Discover/Creators may have no upstream manifest;
    # fall back to the local rolling buffer so the player still works.
    for r in results:
        if not r.get("hls_url"):
            r["hls_url"] = _buffer_playlist_url(str(r["id"]))
    return results


@router.post("/streams", status_code=201)
def connect_live_stream(payload: ConnectLiveStreamRequest) -> dict[str, Any]:
    normalized_url = live_mod.normalize(payload.url)
    normalized_url = _validate_public_http_url(normalized_url)

    hls_url = ""
    meta: dict[str, Any] = {}
    try:
        hls_url, meta = _resolve_manifest_url(normalized_url)
    except Exception as exc:  # noqa: BLE001
        # Best-effort: continue without a resolved manifest; the recorder can still start.
        log.warning(
            "HLS manifest unavailable for %s (%s); starting recorder session anyway",
            normalized_url,
            exc,
        )

    now = datetime.now(UTC)
    stream_id = f"live_{uuid.uuid4().hex[:10]}"
    title = payload.title or meta.get("title") or "Live Stream"
    creator_name = meta.get("uploader") or meta.get("channel") or "Live Creator"

    record = {
        "id": stream_id,
        "user_id": _require_uid(),
        "platform": _detect_platform(normalized_url),
        "source_url": normalized_url,
        "hls_url": hls_url,
        "title": title,
        "creator_name": creator_name,
        "thumbnail_url": meta.get("thumbnail"),
        "viewer_count": meta.get("concurrent_view_count"),
        "status": "live",
        "started_at": now,
        "updated_at": now,
    }

    with engine.begin() as conn:
        conn.execute(live_streams_table.insert().values(**record))

    _cache_manifest(stream_id, hls_url, now.timestamp())

    try:
        _get_or_start_live_session(
            stream_id=stream_id,
            source_url=normalized_url,
            title=title,
            creator_id=payload.creator_id,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        # Stream metadata row is saved; playback & proxy remain available even if recorder start is deferred
        log.debug("Failed to start live session for %s: %s", stream_id, exc)

    creator_obj = (
        creators.get(payload.creator_id)
        if payload.creator_id
        else _creator_by_channel().get(normalized_url)
    )
    if creator_obj:
        record["creator_id"] = creator_obj.get("id")
        if profiles.needs_refresh(creator_obj):
            profiles.refresh(str(creator_obj["id"]))

    return record


@router.get("/streams/{stream_id}")
def get_live_stream(
    stream_id: str, refresh_manifest: bool = Query(default=False)
) -> dict[str, Any]:
    uid = _require_uid()
    with engine.connect() as conn:
        row = conn.execute(
            select(live_streams_table).where(
                live_streams_table.c.id == stream_id,
                live_streams_table.c.user_id == uid,
            )
        ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Live stream not found")

    data = _row_to_dict(row)
    if refresh_manifest and data.get("source_url"):
        try:
            fresh_hls, meta = _resolve_manifest_url(data["source_url"])
            now = datetime.now(UTC)
            with engine.begin() as conn:
                conn.execute(
                    update(live_streams_table)
                    .where(
                        live_streams_table.c.id == stream_id,
                        live_streams_table.c.user_id == uid,
                    )
                    .values(
                        hls_url=fresh_hls,
                        viewer_count=meta.get(
                            "concurrent_view_count", data.get("viewer_count")
                        ),
                        updated_at=now,
                    )
                )
            data["hls_url"] = fresh_hls
            data["updated_at"] = now
            _cache_manifest(stream_id, fresh_hls, now.timestamp())
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"Manifest refresh failed: {exc}"
            ) from exc

    if not data.get("hls_url"):
        data["hls_url"] = _buffer_playlist_url(stream_id)
    return data


@router.get("/streams/{stream_id}/status")
@router.get("/{stream_id}/status")
def get_live_stream_status(stream_id: str) -> dict[str, Any]:
    uid = _require_uid()
    with engine.connect() as conn:
        row = conn.execute(
            select(live_streams_table).where(
                live_streams_table.c.id == stream_id,
                live_streams_table.c.user_id == uid,
            )
        ).first()
    data: dict[str, Any]
    if not row:
        session = live_mod.mine(stream_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Live stream not found")
        src_url = str((session.job.get("source") or {}).get("url") or "")
        data = {
            "id": stream_id,
            "source_url": src_url,
            "status": "live"
            if not (session.ended or session.user_stopped or session.finished)
            else "ended",
            "started_at": datetime.now(UTC),
        }
    else:
        data = _row_to_dict(row)

    now = datetime.now(UTC)
    started_at_raw = data.get("started_at") or now
    started_at: datetime
    if isinstance(started_at_raw, datetime):
        started_at = started_at_raw
    elif isinstance(started_at_raw, str):
        try:
            started_at = datetime.fromisoformat(
                started_at_raw.removesuffix("Z") + "+00:00"
                if started_at_raw.endswith("Z")
                else started_at_raw
            )
        except ValueError:
            started_at = now
    else:
        started_at = now
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    elapsed = max(0, int((now - started_at).total_seconds()))
    is_live_row = data.get("status") == "live"

    fallback_buffer = 0
    source_url_raw = data.get("source_url") or ""
    source_url = source_url_raw if isinstance(source_url_raw, str) else ""
    telemetry = _collect_live_job_telemetry(
        stream_id=stream_id,
        fallback_buffer_sec=fallback_buffer,
        source_url=source_url,
    )
    is_recording = is_live_row or telemetry["hasActiveSession"]
    session = live_mod.SESSIONS.get(stream_id)
    if session is not None and _session_owned(session):
        is_recording = not (
            getattr(session, "ended", False) or session.user_stopped or session.finished
        )
    else:
        job = jobs.get(stream_id)
        if job is not None and job.get("status") in {"done", "error", "cancelled"}:
            is_recording = False

    return {
        "jobId": stream_id,
        "state": "recording" if is_recording else "ended",
        "isRecording": is_recording,
        "observedAt": now.isoformat(),
        "elapsedSeconds": elapsed,
        "bufferSeconds": telemetry["bufferSeconds"] if is_recording else 0,
        "analysisEveryMin": telemetry["analysisEveryMin"],
        "autoClip": telemetry["autoClip"],
        "pendingClips": telemetry["pendingClips"],
        "level": telemetry["level"],
        "chat": telemetry["chat"],
        "verdicts": telemetry["verdicts"],
        "manualRequests": telemetry["manualRequests"],
        "checks": telemetry["checks"],
        "skipped": telemetry["skipped"],
        "tokens": telemetry["tokens"],
        "words": telemetry["words"],
        "limits": {
            "maxClipSeconds": 90,
            "analysisEveryMinOptions": [1, 3, 5, 10],
        },
    }


@router.get("/streams/{stream_id}/buffer.m3u8")
def local_buffer_playlist(stream_id: str) -> Response:
    session = _find_owned_session(stream_id)
    if session is None:
        raise HTTPException(status_code=404, detail="No active buffer session")
    with session.lock:
        segs = list(session.segments[-12:])
        total = len(session.segments)
    if not segs:
        raise HTTPException(status_code=404, detail="Buffer warming up")

    durations = [max(1.0, round(end_t - start_t, 2)) for _, start_t, end_t in segs]
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{max(1, math.ceil(max(durations)))}",
        f"#EXT-X-MEDIA-SEQUENCE:{max(0, total - len(segs))}",
    ]
    for (seg_path, _, _), dur in zip(segs, durations, strict=True):
        lines.append(f"#EXTINF:{dur},")
        lines.append(f"/api/live/streams/{stream_id}/buffer/{seg_path.name}")
    return Response(
        content="\n".join(lines) + "\n",
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/streams/{stream_id}/buffer/{filename}")
def local_buffer_segment(stream_id: str, filename: str) -> FileResponse:
    session = _find_owned_session(stream_id)
    if session is None:
        raise HTTPException(status_code=404, detail="No active buffer session")
    safe_name = Path(filename).name
    buf_dir = session.buf.resolve()
    target = (buf_dir / safe_name).resolve()
    if not target.is_relative_to(buf_dir) or not target.is_file():
        raise HTTPException(status_code=404, detail="Segment not found")
    return FileResponse(target, media_type="video/mp2t")


@router.patch("/streams/{stream_id}/settings")
@router.patch("/streams/{stream_id}/ai-settings")
def update_live_ai_settings(
    stream_id: str, payload: LiveAiSettingsRequest
) -> dict[str, Any]:
    session = _find_owned_session(stream_id)
    if session is None:
        raise HTTPException(status_code=404, detail="No active recording session")
    with session.lock:
        if payload.analysisEveryMin is not None:
            session.settings["ai_every_min"] = int(payload.analysisEveryMin)
        if payload.autoClip is not None:
            session.settings["auto_clip"] = bool(payload.autoClip)
        if payload.minScore is not None:
            session.settings["min_score"] = int(payload.minScore)
        try:
            min_score = int(session.settings.get("min_score") or 0)
        except (TypeError, ValueError):
            min_score = 0
        settings = {
            "analysisEveryMin": int(session.settings.get("ai_every_min", 1)) or 1,
            "autoClip": bool(session.settings.get("auto_clip", True)),
            "minScore": min_score,
            "ai_every_min": int(session.settings.get("ai_every_min", 1)) or 1,
            "auto_clip": bool(session.settings.get("auto_clip", True)),
            "min_score": min_score,
        }
    return {"ok": True, "settings": settings}


@router.post("/streams/{stream_id}/clip")
@router.post("/{stream_id}/clip")
def clip_live_stream_window(
    stream_id: str, payload: InstantLiveClipRequest
) -> dict[str, Any]:
    uid = _require_uid()
    cache_key = (uid, stream_id, payload.request_id) if payload.request_id else None
    if cache_key:
        cached = _clip_request_cache.get(cache_key)
        if cached:
            return {**cached, "replayed": True}

    with engine.connect() as conn:
        row = conn.execute(
            select(live_streams_table).where(
                live_streams_table.c.id == stream_id,
                live_streams_table.c.user_id == uid,
            )
        ).first()

    owned_session = _find_owned_session(stream_id)
    if (
        not row
        and owned_session is None
        and not (payload.source_url or payload.hls_url)
    ):
        raise HTTPException(status_code=404, detail="Live stream not found")

    stream_data = _row_to_dict(row) if row else {}
    target_url = payload.source_url or stream_data.get("source_url") or payload.hls_url
    if not target_url:
        raise HTTPException(
            status_code=400, detail="No stream URL associated with this live session"
        )

    session = owned_session or _find_owned_session(stream_id, target_url)
    if session is None:
        try:
            session = _get_or_start_live_session(
                stream_id=stream_id,
                source_url=target_url,
                title=stream_data.get("title") or "Live Stream",
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=404, detail="Live stream not found"
            ) from exc

    try:
        clip_req = session.clip_last(
            seconds=float(payload.duration_sec),
            request_id=payload.request_id,
            aspect_ratio=payload.aspect_ratio,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    result = {
        "job_id": str(session.job["id"]),
        "stream_id": stream_id,
        "status": clip_req.get("state", "queued"),
        "duration_sec": payload.duration_sec,
        "request_id": clip_req.get("requestId"),
        "clip_id": clip_req.get("clipId"),
        "replayed": bool(clip_req.get("replayed", False)),
    }
    if cache_key:
        _cache_clip_request(cache_key, result)
    return result


@router.delete("/streams/{stream_id}", status_code=204)
def disconnect_live_stream(stream_id: str) -> Response:
    session = _find_owned_session(stream_id)
    if session is not None:
        try:
            session.stop("Disconnected from Live Console")
        except (OSError, RuntimeError, ValueError) as exc:
            safe_stream_id = _sanitize_for_log(stream_id)
            log.debug("Failed to stop live session for %s: %s", safe_stream_id, exc)

    with engine.begin() as conn:
        result = conn.execute(
            delete(live_streams_table).where(
                live_streams_table.c.id == stream_id,
                live_streams_table.c.user_id == _require_uid(),
            )
        )
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Live stream not found")
    _manifest_cache.pop(stream_id, None)
    return Response(status_code=204)


@router.delete("/streams", status_code=204)
def clear_all_live_streams() -> Response:
    uid = _require_uid()

    stream_ids: list[str] = []
    seen: set[str] = set()
    with engine.connect() as conn:
        rows: Iterable[Any] = conn.execute(
            select(live_streams_table.c.id).where(live_streams_table.c.user_id == uid)
        ).scalars()
        for row in rows:
            sid = str(row)
            if sid not in seen:
                seen.add(sid)
                stream_ids.append(sid)
    sessions = getattr(live_mod, "SESSIONS", None)
    if isinstance(sessions, dict):
        for session in sessions.values():
            if not _session_owned(session):
                continue
            job = session.job if isinstance(getattr(session, "job", None), dict) else {}
            sid = str(job.get("id") or "")
            if sid and sid not in seen:
                seen.add(sid)
                stream_ids.append(sid)

    for sid in stream_ids:
        session = _find_owned_session(sid)
        if (
            session is None
            or getattr(session, "finished", False)
            or getattr(session, "user_stopped", False)
        ):
            continue
        try:
            session.stop("Disconnected from Live Console")
        except (OSError, RuntimeError, ValueError) as exc:
            log.debug("Failed to stop live session for %s: %s", sid, exc)

    with engine.begin() as conn:
        conn.execute(
            delete(live_streams_table).where(live_streams_table.c.user_id == uid)
        )
    for sid in stream_ids:
        _manifest_cache.pop(sid, None)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# HLS Manifest & Segment CORS Proxy
# ---------------------------------------------------------------------------

_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')


def _build_proxied_url(raw_uri: str, base_manifest_url: str, proxy_origin: str) -> str:
    """Resolve relative HLS paths against the upstream manifest URL and route through proxy endpoints.

    Note: Variant sub-playlists intentionally omit `stream_id` so MANIFEST_TTL auto-refresh only
    targets the top-level master playlist URL and never clobbers variant sub-playlists.
    """
    absolute_url = urljoin(base_manifest_url, raw_uri.strip())
    encoded = quote(absolute_url, safe="")
    parsed_path = urlparse(absolute_url).path.lower()
    if parsed_path.endswith(".m3u8"):
        return f"{proxy_origin}/api/live/proxy.m3u8?url={encoded}"
    return f"{proxy_origin}/api/live/proxy/segment?url={encoded}"


def _rewrite_m3u8(content: str, base_manifest_url: str, proxy_origin: str) -> str:
    rewritten_lines: list[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped:
            rewritten_lines.append(line)
            continue

        if stripped.startswith("#"):
            # Rewrite URI="..." attributes inside #EXT-X-KEY, #EXT-X-MAP, #EXT-X-MEDIA, etc.
            if 'URI="' in line:
                line = _URI_ATTR_RE.sub(
                    lambda m: (
                        f'URI="{_build_proxied_url(m.group(1), base_manifest_url, proxy_origin)}"'
                    ),
                    line,
                )
            rewritten_lines.append(line)
            continue

        rewritten_lines.append(
            _build_proxied_url(stripped, base_manifest_url, proxy_origin)
        )

    return "\n".join(rewritten_lines) + "\n"


@router.get("/proxy.m3u8")
async def proxy_hls_manifest(
    request: Request,
    url: str = Query(..., description="Upstream HLS manifest URL"),
    stream_id: str | None = Query(
        default=None,
        description="Optional stream ID for master playlist auto-refresh",
    ),
) -> Response:
    target_url = _validate_public_http_url(url)

    # Auto-refresh expired signed master manifest URLs when stream_id is provided
    if stream_id:
        now_ts = datetime.now(UTC).timestamp()
        cached = _manifest_cache.get(stream_id)
        if cached and (now_ts - cached[1]) < MANIFEST_TTL:
            target_url = cached[0]
        else:
            uid = ctx.uid_or_none()
            with engine.connect() as conn:
                row = conn.execute(
                    select(live_streams_table).where(
                        live_streams_table.c.id == stream_id,
                        live_streams_table.c.user_id == uid,
                    )
                ).first()
            if row:
                data = _row_to_dict(row)
                if data.get("source_url"):
                    try:
                        fresh_hls, _ = _resolve_manifest_url(data["source_url"])
                        target_url = fresh_hls
                        _cache_manifest(stream_id, fresh_hls, now_ts)
                        with engine.begin() as conn:
                            conn.execute(
                                update(live_streams_table)
                                .where(
                                    live_streams_table.c.id == stream_id,
                                    live_streams_table.c.user_id == uid,
                                )
                                .values(
                                    hls_url=fresh_hls,
                                    updated_at=datetime.now(UTC),
                                )
                            )
                    except (OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
                        safe_stream_id = stream_id.replace("\r", "").replace("\n", "")
                        log.debug(
                            "Failed to refresh manifest for %s: %s",
                            safe_stream_id,
                            exc,
                        )
                        target_url = data.get("hls_url") or target_url

    target_url = _validate_public_http_url(target_url)

    try:
        # target_url is rebuilt and DNS-validated by _validate_public_http_url
        # (public IPs only, no userinfo), and every redirect hop is revalidated
        # by _validate_httpx_redirect_hop, so the upstream request cannot be
        # retargeted at a private or internal address.
        # codeql[py/full-ssrf]
        upstream = await _proxy_client.get(target_url)
        upstream.raise_for_status()
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Upstream manifest returned {exc.response.status_code}",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Upstream manifest error: {exc}"
        ) from exc

    final_url = str(upstream.url)
    proxy_origin = str(request.base_url).rstrip("/")
    rewritten = _rewrite_m3u8(upstream.text, final_url, proxy_origin)

    return Response(
        content=rewritten,
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@router.get("/proxy/segment")
async def proxy_hls_segment(
    url: str = Query(..., description="Upstream .ts / .m4s / key segment URL"),
) -> StreamingResponse:
    target_url = _validate_public_http_url(url)

    req = _proxy_client.build_request("GET", target_url)
    upstream_resp = None
    try:
        upstream_resp = await _proxy_client.send(req, stream=True)
        upstream_resp.raise_for_status()
    except HTTPException:
        if upstream_resp is not None:
            await upstream_resp.aclose()
        raise
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if upstream_resp is not None:
            await upstream_resp.aclose()
        raise HTTPException(
            status_code=status_code,
            detail=f"Upstream segment returned {status_code}",
        ) from exc
    except httpx.HTTPError as exc:
        if upstream_resp is not None:
            await upstream_resp.aclose()
        raise HTTPException(
            status_code=502, detail=f"Upstream segment error: {exc}"
        ) from exc

    content_type = upstream_resp.headers.get("content-type", "video/mp2t")

    async def _stream_chunks() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_resp.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await upstream_resp.aclose()

    return StreamingResponse(
        _stream_chunks(),
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=60"},
    )


@router.patch("/{jid}/settings")
def update_live_settings(jid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if set(body) != {"analysisEveryMin"}:
        raise ContractHTTPError(
            422, "INVALID_SETTING", "Choose a supported live setting."
        )
    every = body["analysisEveryMin"]
    supported = {1, 3, 5, 10, 15, 30}
    if isinstance(every, bool) or not isinstance(every, int) or every not in supported:
        raise ContractHTTPError(
            422,
            "INVALID_SETTING",
            "Choose one of the available AI check intervals.",
            {"analysisEveryMinOptions": sorted(supported)},
        )
    job = _job_or_404(jid)
    session = live_mod.mine(jid)
    if session is None:
        raise ContractHTTPError(
            409, "LIVE_NOT_RECORDING", "This recording is no longer active."
        )
    with session.lock:
        if session.ended or session.user_stopped or session.finished:
            raise ContractHTTPError(
                409, "LIVE_NOT_RECORDING", "This recording is no longer active."
            )
        try:
            creators.update(str(job.get("creator") or ""), {"ai_every_min": every})
        except KeyError as error:
            raise ContractHTTPError(
                404, "RESOURCE_NOT_FOUND", "This recording was not found."
            ) from error
        session.settings["ai_every_min"] = every
    return {"jobId": jid, "analysisEveryMin": every}
