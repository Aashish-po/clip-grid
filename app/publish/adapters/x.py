"""X (Twitter) publish adapter (DS-03).

Implements ``PublishAdapter`` against the X v2 Tweets API and chunked media
upload endpoint. Registration in ``app.publish.registry`` is gated on
``CLIPGRID_PUBLISH_X_BUDGET_USD > 0`` in addition to
``CLIPGRID_PUBLISH_ADAPTERS``.

Rate-limit responses (HTTP 429) map directly to ``PublishError(code="RATE")``
without an internal retry loop so the shared outbox owns backoff and retry.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

from app.publish.base import (
    Capabilities,
    Platform,
    PublishAdapter,
    PublishError,
    PublishMode,
    PublishResult,
)
from app.publish.capabilities import for_platform

logger = logging.getLogger(__name__)

UPLOAD_URL = "https://api.x.com/2/media/upload"
UPLOAD_INIT_URL = f"{UPLOAD_URL}/initialize"
TWEETS_URL = "https://api.x.com/2/tweets"
CHUNK_BYTES = 4 * 1024 * 1024
_TIMEOUT = httpx.Timeout(60.0, connect=15.0)


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or "").strip()[:300]
    if isinstance(data, dict):
        detail = data.get("detail") or data.get("title") or data.get("error")
        if detail:
            return str(detail)[:300]
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                return str(first.get("message") or first)[:300]
    return (resp.text or "").strip()[:300]


def _raise_for_response(resp: httpx.Response, context: str) -> None:
    code = resp.status_code
    if 200 <= code < 300:
        return
    msg = _error_text(resp) or f"HTTP {code}"
    low = msg.lower()
    if code == 401:
        raise PublishError(f"X auth failed ({context}): {msg}", code="AUTH")
    if code == 403:
        if any(
            tok in low
            for tok in ("review", "tier", "enrolled", "access level", "not allowed")
        ):
            raise PublishError(
                f"X access requires review or higher tier ({context}): {msg}",
                code="REVIEW",
            )
        raise PublishError(f"X permission denied ({context}): {msg}", code="SCOPE")
    if code == 429:
        raise PublishError(f"X rate limit reached ({context}): {msg}", code="RATE")
    if code in (400, 413, 415, 422):
        if "policy" in low or "spam" in low or "violat" in low:
            raise PublishError(f"X policy rejection ({context}): {msg}", code="POLICY")
        raise PublishError(f"X rejected media ({context}): {msg}", code="MEDIA")
    if code >= 500:
        raise PublishError(f"X temporary error ({context}): {msg}", code="TRANSIENT")
    raise PublishError(f"X error ({context}): {msg}", code="UNKNOWN")


def _auth_headers(acc: Mapping[str, Any]) -> dict[str, str]:
    token = str(acc.get("access_token") or acc.get("token") or "").strip()
    if not token:
        raise PublishError("X account is missing an access token.", code="AUTH")
    return {"Authorization": f"Bearer {token}"}


def _clip_duration(clip: Mapping[str, Any]) -> float | None:
    if clip.get("duration") is not None:
        try:
            return float(clip["duration"])
        except (TypeError, ValueError):
            return None
    if clip.get("start") is not None and clip.get("end") is not None:
        try:
            return float(clip["end"]) - float(clip["start"])
        except (TypeError, ValueError):
            return None
    return None


def _request(
    client: httpx.Client | None,
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    try:
        if client is not None:
            return client.request(method, url, **kwargs)
        with httpx.Client(timeout=_TIMEOUT) as owned:
            return owned.request(method, url, **kwargs)
    except (httpx.HTTPError, OSError) as exc:
        raise PublishError(f"X network error: {exc}", code="TRANSIENT") from exc


class XAdapter(PublishAdapter):
    """Publish clips to X (Twitter) using the v2 API and chunked video upload."""

    platform = Platform.X.value

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_status_polls: int = 10,
    ) -> None:
        self._client = client
        self._sleep = sleep_fn
        self._max_status_polls = max(0, int(max_status_polls))

    def capabilities(self) -> Capabilities:
        return for_platform(Platform.X)

    def requires_reauth(self, acc: Mapping[str, Any]) -> bool:
        return bool(acc.get("needs_reauth")) or not bool(
            acc.get("access_token") or acc.get("token")
        )

    def preflight(
        self,
        clip: dict[str, Any],
        caps: Capabilities,
        *,
        acc: Mapping[str, Any] | None = None,
    ) -> list[str]:
        reasons: list[str] = []
        if not isinstance(clip.get("file"), str) or not clip.get("file"):
            reasons.append("no clip file")
        if clip.get("status") != "done":
            reasons.append("clip not finished")
        dur = _clip_duration(clip)
        if dur is not None:
            min_s = float(caps.get("min_duration_s", 0))
            max_s = float(caps.get("max_duration_s", 140))
            if dur <= 0:
                reasons.append("invalid duration")
            elif dur < min_s:
                reasons.append(f"duration below minimum ({min_s:g}s)")
            elif dur > max_s:
                reasons.append(f"duration exceeds X limit ({max_s:g}s)")
        aspect = clip.get("aspectRatio") or clip.get("ratio")
        allowed_aspects = caps.get("aspects") or ()
        if aspect and allowed_aspects and str(aspect) not in allowed_aspects:
            reasons.append(f"unsupported aspect ratio: {aspect}")
        size_bytes = clip.get("size_bytes")
        max_bytes = caps.get("max_bytes")
        if size_bytes is not None and max_bytes is not None:
            try:
                if int(size_bytes) > int(max_bytes):
                    reasons.append("clip exceeds X maximum file size")
            except (TypeError, ValueError):
                logger.debug(
                    "Skipping X size limit preflight check due to invalid values: size_bytes=%r, max_bytes=%r",
                    size_bytes,
                    max_bytes,
                )
        if acc is not None and self.requires_reauth(acc):
            reasons.append("X account needs reconnection")
        return reasons

    def publish(
        self,
        acc: dict[str, Any],
        *,
        path: str | Path,
        title: str,
        caption: str,
        mode: str,
        publish_at: float | None = None,
        board: str | None = None,
        on_progress: Callable[[float], None] | None = None,
        tags: Sequence[str] = (),
        job_id: str = "",
    ) -> PublishResult:

        del publish_at, board, tags, job_id
        mode_norm = str(mode or "").strip().lower()
        if mode_norm in (PublishMode.DRAFT.value, PublishMode.PRIVATE.value):
            raise PublishError(
                f"X does not support {mode_norm!r} publishing mode.",
                code="MEDIA",
            )
        headers = _auth_headers(acc)
        media_path = Path(path)
        if not media_path.is_file():
            raise PublishError(f"Clip file not found: {media_path}", code="MEDIA")
        caps = self.capabilities()
        with media_path.open("rb") as media_file:
            total_bytes = os.fstat(media_file.fileno()).st_size
            if total_bytes <= 0:
                raise PublishError("Clip file is empty.", code="MEDIA")
            if total_bytes > int(caps["max_bytes"]):
                raise PublishError("Clip file exceeds X maximum size.", code="MEDIA")

            # 1. INIT (X API v2)
            init_resp = _request(
                self._client,
                "POST",
                UPLOAD_INIT_URL,
                headers={**headers, "Content-Type": "application/json"},
                json={
                    "total_bytes": total_bytes,
                    "media_type": "video/mp4",
                    "media_category": "tweet_video",
                },
            )
            _raise_for_response(init_resp, "media init")
            init_body = init_resp.json() if init_resp.content else {}
            init_data = init_body.get("data") if isinstance(init_body, dict) else {}
            media_id = str((init_data or {}).get("id") or "")
            if not media_id:
                raise PublishError("X media init did not return data.id.", code="MEDIA")

            # 2. APPEND (X API v2)
            append_url = f"{UPLOAD_URL}/{media_id}/append"
            for segment, offset in enumerate(range(0, total_bytes, CHUNK_BYTES)):
                expected_bytes = min(CHUNK_BYTES, total_bytes - offset)
                chunk = media_file.read(expected_bytes)
                if len(chunk) != expected_bytes:
                    raise PublishError(
                        "X clip file changed during upload.", code="MEDIA"
                    )
                append_resp = _request(
                    self._client,
                    "POST",
                    append_url,
                    headers=headers,
                    data={"segment_index": str(segment)},
                    files={"media": ("chunk.mp4", chunk, "application/octet-stream")},
                )
                _raise_for_response(append_resp, "media append")
                if on_progress is not None:
                    on_progress(min(1.0, (offset + len(chunk)) / total_bytes))

        # 3. FINALIZE (X API v2)
        fin_resp = _request(
            self._client,
            "POST",
            f"{UPLOAD_URL}/{media_id}/finalize",
            headers=headers,
        )
        _raise_for_response(fin_resp, "media finalize")
        fin_body = fin_resp.json() if fin_resp.content else {}
        fin_data = (
            fin_body.get("data")
            if isinstance(fin_body, dict) and isinstance(fin_body.get("data"), dict)
            else fin_body
        )
        proc = fin_data.get("processing_info") if isinstance(fin_data, dict) else None
        polls = 0
        while isinstance(proc, dict) and proc.get("state") in (
            "pending",
            "in_progress",
        ):
            if polls >= self._max_status_polls:
                raise PublishError(
                    "X media processing timed out before completion.",
                    code="TRANSIENT",
                )
            wait_s = max(0.0, min(60.0, float(proc.get("check_after_secs") or 1.0)))
            self._sleep(wait_s)
            status_resp = _request(
                self._client,
                "GET",
                UPLOAD_URL,
                headers=headers,
                params={"command": "STATUS", "media_id": media_id},
            )
            _raise_for_response(status_resp, "media status")
            status_body = status_resp.json() if status_resp.content else {}
            status_data = (
                status_body.get("data")
                if isinstance(status_body, dict)
                and isinstance(status_body.get("data"), dict)
                else status_body
            )
            proc = (
                status_data.get("processing_info")
                if isinstance(status_data, dict)
                else None
            )
            polls += 1
        if isinstance(proc, dict) and proc.get("state") == "failed":
            err = proc.get("error") or {}
            raise PublishError(
                f"X media processing failed: {err.get('message') or 'unknown'}",
                code="MEDIA",
            )

        # 4. Create tweet (no retry inside adapter on 429; outbox owns retry)
        text = (caption or title or "").strip()[: int(caps["caption_max_chars"])]
        tweet_resp = _request(
            self._client,
            "POST",
            TWEETS_URL,
            headers={**headers, "Content-Type": "application/json"},
            json={"text": text, "media": {"media_ids": [media_id]}},
        )
        _raise_for_response(tweet_resp, "create tweet")
        tweet_body = tweet_resp.json()
        tweet_data = tweet_body.get("data") if isinstance(tweet_body, dict) else {}
        tweet_id = str((tweet_data or {}).get("id") or "")
        if not tweet_id:
            raise PublishError("X did not return a tweet id.", code="UNKNOWN")

        return PublishResult(
            remote_id=tweet_id,
            url=f"https://x.com/i/web/status/{tweet_id}",
            remote_handle=tweet_id,
            mode=PublishMode.DIRECT.value,
            state="published",
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        if acc is None or not remote_handle or not remote_handle.strip():
            return {"exists": False, "state": "unknown"}
        headers = _auth_headers(acc)
        resp = _request(
            self._client,
            "GET",
            f"{TWEETS_URL}/{remote_handle}",
            headers=headers,
        )
        if resp.status_code == 404:
            return {"exists": False, "state": "missing"}
        _raise_for_response(resp, "remote_state")
        return {"exists": True, "state": "published"}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        clean_ids = [str(i).strip() for i in ids if str(i).strip()]
        if not clean_ids:
            return {}
        headers = _auth_headers(acc)
        resp = _request(
            self._client,
            "GET",
            TWEETS_URL,
            headers=headers,
            params={
                "ids": ",".join(clean_ids[:100]),
                "tweet.fields": "public_metrics",
            },
        )
        _raise_for_response(resp, "views")
        body = resp.json() if resp.content else {}
        out: dict[str, Any] = {}
        for item in body.get("data") or []:
            if not isinstance(item, dict):
                continue
            tid = item.get("id")
            metrics = item.get("public_metrics") or {}
            if tid is not None and "impression_count" in metrics:
                out[str(tid)] = int(metrics["impression_count"])
        return out
