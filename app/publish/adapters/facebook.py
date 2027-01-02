"""Facebook Page Reels adapter for ClipGrid publishing.

Implements ``PublishAdapter`` against the Facebook Graph API v27.0
``/{page-id}/reels`` endpoint for Page Reel uploads.

Uses Meta app credentials from config (``CLIPGRID_FB_APP_ID`` / ``CLIPGRID_FB_SECRET``).
Maps mode to privacy: DIRECT=PUBLIC, DRAFT=DRAFT, PRIVATE=SELF_ONLY.
Requires public HTTPS URL and a clip job when posting to Instagram.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx

from app.publish.base import (
    Capabilities,
    PublishAdapter,
    PublishError,
    PublishMode,
    PublishResult,
)

logger = logging.getLogger(__name__)

GRAPH_API = "https://graph.facebook.com/v27.0"
GRAPH_REELS = f"{GRAPH_API}/{{page_id}}/reels"
GRAPH_INSIGHTS = f"{GRAPH_API}/{{page_id}}/insights"
GRAPH_MEDIA_STATUS = f"{GRAPH_API}/{{media_id}}"


def _resolve_page_id(acc: Mapping[str, Any]) -> str:
    raw = acc.get("page_id") or acc.get("id") or ""
    return str(raw).replace("ig_", "").replace("fb_", "").strip()


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or "").strip()[:300]
    if isinstance(data, dict):
        detail = data.get("error", {}).get("message") or data.get("detail")
        if detail:
            return str(detail)[:300]
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0]
            if isinstance(first, dict):
                return str(first.get("message") or first)[:300]
    return (resp.text or "").strip()[:300]


def _graph_error_code(data: dict[str, Any]) -> int | None:
    """Extract the Graph API numeric error code from a response body, if present."""
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        code = err.get("code")
        if isinstance(code, int):
            return code
    return None


def _raise_for_response(resp: httpx.Response, context: str) -> None:
    code = resp.status_code
    if 200 <= code < 300:
        return
    try:
        body = resp.json()
    except ValueError:
        body = {}
    graph_code = _graph_error_code(body) if isinstance(body, dict) else None
    msg = _error_text(resp) or f"HTTP {code}"
    low = msg.lower()
    # Graph error code takes precedence for recovery routing.
    if graph_code == 190:
        raise PublishError(
            f"Facebook auth failed ({context}): invalid OAuth token; reconnect the account.",
            code="AUTH",
        )
    if graph_code in (4, 17, 368, 190):
        if graph_code in (4, 17):
            raise PublishError(
                f"Facebook rate limit reached ({context}): {msg}", code="RATE"
            )
        raise PublishError(
            f"Facebook permission denied ({context}): {msg}", code="SCOPE"
        )
    if code == 401:
        raise PublishError(f"Facebook auth failed ({context}): {msg}", code="AUTH")
    if code == 403:
        if any(
            tok in low
            for tok in ("review", "tier", "enrolled", "access level", "not allowed")
        ):
            raise PublishError(
                f"Facebook access requires review or higher tier ({context}): {msg}",
                code="REVIEW",
            )
        raise PublishError(
            f"Facebook permission denied ({context}): {msg}", code="SCOPE"
        )
    if code == 429:
        raise PublishError(
            f"Facebook rate limit reached ({context}): {msg}", code="RATE"
        )
    if code in (400, 413, 415, 422):
        if "policy" in low or "spam" in low or "violat" in low:
            raise PublishError(
                f"Facebook policy rejection ({context}): {msg}", code="POLICY"
            )
        raise PublishError(f"Facebook rejected media ({context}): {msg}", code="MEDIA")
    if code >= 500:
        raise PublishError(
            f"Facebook temporary error ({context}): {msg}", code="TRANSIENT"
        )
    raise PublishError(f"Facebook error ({context}): {msg}", code="UNKNOWN")


class FacebookAdapter(PublishAdapter):
    """Adapter for the Facebook Page (instagram login config) platform.

    Publishes clips as Facebook Page Reels via the Graph API v27.0
    ``/{page-id}/reels`` endpoint. Uses meta app credentials from config.
    Maps mode to privacy: DIRECT=PUBLIC, DRAFT=DRAFT, PRIVATE=SELF_ONLY.
    Requires public HTTPS URL and a clip job when posting to Instagram.
    """

    platform: str = "facebook"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            max_duration_s=90,
            aspects=("9:16",),
            caption_field="description",
            caption_max_chars=2200,
            modes=[PublishMode.DIRECT.value, PublishMode.DRAFT.value],
            publish_modes=(PublishMode.DIRECT.value,),
            privacy=["public", "unlisted", "private"],
            schedule=True,
            tags=False,
            board=False,
            requires_public_url=True,
            supports_native_schedule=True,
            supports_caption_file=False,
            board_required=False,
            scopes=("pages_manage_posts", "pages_read_engagement", "publish_video"),
            review_consequence=(
                "App Review per permission, and a Page admin must grant the app"
            ),
        )

    def requires_reauth(self, acc: Mapping[str, Any]) -> bool:
        return bool(acc.get("status") == "needs_reauth") or not bool(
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

        raw_dur = clip.get("duration")
        if raw_dur is None and "start" in clip and "end" in clip:
            try:
                raw_dur = float(clip["end"]) - float(clip["start"])
            except (TypeError, ValueError):
                raw_dur = None
        if raw_dur is not None:
            try:
                dur = float(raw_dur)
            except (TypeError, ValueError):
                dur = None
            if (
                dur is not None
                and dur > 0
                and dur > float(caps.get("max_duration_s", 90))
            ):
                reasons.append(
                    f"duration exceeds Facebook Reel limit of 90s ({dur:.0f}s)"
                )

        aspect = clip.get("aspectRatio") or clip.get("ratio")
        if aspect and str(aspect).lower() != "9:16":
            reasons.append(f"unsupported aspect ratio: {aspect}")

        size_bytes = clip.get("size_bytes")
        max_bytes = int(caps.get("max_bytes", 200 * 1024 * 1024))
        if size_bytes is not None and int(size_bytes) > max_bytes:
            reasons.append("clip exceeds Facebook maximum file size")

        if acc is not None and not acc.get("is_page_admin", False):
            reasons.append("Page admin not present in account")
        return reasons

    def publish(
        self,
        acc: dict[str, Any],
        *,
        path: Any,
        title: str,
        caption: str,
        mode: str,
        publish_at: Any = None,
        board: Any = None,
        on_progress: Any = None,
        tags: Sequence[str] = (),
        job_id: str = "",
    ) -> PublishResult:
        """Upload a clip as a Facebook Page Reel via the Graph API."""
        page_id = _resolve_page_id(acc)
        if not page_id:
            raise PublishError(
                "Facebook account has no page_id configured.", code="MEDIA"
            )

        mode_lower = mode.lower()
        if mode_lower == PublishMode.DRAFT.value:
            privacy = "DRAFT"
        elif mode_lower == PublishMode.PRIVATE.value:
            privacy = "SELF_ONLY"
        else:
            privacy = "PUBLIC"

        file_path = Path(path)
        if not file_path.is_file():
            raise PublishError(f"Clip file not found: {file_path}", code="MEDIA")
        data = file_path.read_bytes()
        total_bytes = len(data)
        if total_bytes == 0:
            raise PublishError("Clip file is empty.", code="MEDIA")

        token = str(acc.get("access_token") or acc.get("token") or "")
        auth_headers = {"Authorization": f"Bearer {token}"}

        # Use the documented /{page_id}/video_reels endpoint with start/upload/finish
        import time as _time

        reels_endpoint = f"{GRAPH_API}/{page_id}/video_reels"
        scheduled_ts: int | None = None
        if publish_at is not None:
            try:
                ts_val = int(float(publish_at))
            except (TypeError, ValueError):
                ts_val = 0
            if ts_val > int(_time.time()):
                scheduled_ts = ts_val

        # 1. INIT (upload_phase=start as top-level parameter)
        default_chunk_size = 64 * 1024 * 1024
        init_resp = httpx.post(
            reels_endpoint,
            headers=auth_headers,
            json={
                "upload_phase": "start",
                "chunk_size": default_chunk_size,
                "total_bytes": total_bytes,
            },
            timeout=30,
        )
        _raise_for_response(init_resp, "video_reels init")
        init_body = init_resp.json() if init_resp.content else {}
        video_id = str(init_body.get("video_id") or init_body.get("media_id") or "")
        upload_url = str(init_body.get("upload_url") or "")
        chunk_size = int(init_body.get("chunk_size") or 64 * 1024 * 1024)
        total_chunks = int(
            init_body.get("total_chunks") or -(-total_bytes // chunk_size)
        )
        chunk_size = int(init_body.get("chunk_size") or default_chunk_size)
        total_chunks = int(
            init_body.get("total_chunks") or -(-total_bytes // chunk_size)
        )

        if not video_id or not upload_url:
            raise PublishError(
                f"Facebook video_reels init did not return video_id and upload_url: {init_resp.text[:300]}",
                code="MEDIA",
            )

        # 2. APPEND raw binary chunks to rupload upload_url
        for n in range(total_chunks):
            first = n * chunk_size
            last = min(first + chunk_size - 1, total_bytes - 1)
            chunk = data[first : last + 1]
            append_resp = httpx.post(
                upload_url,
                headers={
                    "Authorization": f"OAuth {token}",
                    "offset": str(first),
                    "file_size": str(total_bytes),
                    "Content-Type": "application/octet-stream",
                },
                content=chunk,
                timeout=300,
            )
            _raise_for_response(append_resp, f"video_reels append {n}")
            if on_progress is not None:
                on_progress(min(1.0, (n + 1) / total_chunks))

        # 3. FINISH on /{page_id}/video_reels
        if scheduled_ts is not None:
            video_state = "SCHEDULED"
        elif mode_lower == PublishMode.DRAFT.value:
            video_state = "DRAFT"
        else:
            video_state = "PUBLISHED"

        finish_payload: dict[str, Any] = {
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": video_state,
            "description": caption[:2200],
            "privacy": json.dumps({"value": privacy}),
        }
        if scheduled_ts is not None:
            finish_payload["scheduled_publish_time"] = scheduled_ts

        fin_resp = httpx.post(
            reels_endpoint,
            headers=auth_headers,
            json=finish_payload,
            timeout=30,
        )
        _raise_for_response(fin_resp, "video_reels finish")
        fin_body = fin_resp.json() if fin_resp.content else {}
        status = str(fin_body.get("status") or video_state).upper()

        final_url = ""
        if status in ("PUBLISHED", "PROCESSED"):
            # Graph returns the permalink/publication info
            final_url = f"https://www.facebook.com/{page_id}/reels/{video_id}"

        return PublishResult(
            remote_id=video_id,
            url=final_url,
            remote_handle=video_id,
            mode=mode,
            state=status.lower() if status else "published",
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        """Check the publishing status of a Facebook reel by its media_id."""
        acc = acc or {}
        remote_handle = str(remote_handle or "")
        if not remote_handle:
            return {"exists": False, "state": "unknown"}

        token = str(acc.get("access_token") or acc.get("token") or "")
        auth_headers = {"Authorization": f"Bearer {token}"}

        try:
            resp = httpx.get(
                GRAPH_MEDIA_STATUS.format(media_id=remote_handle),
                params={"fields": "status"},
                headers=auth_headers,
                timeout=30,
            )
        except httpx.HTTPError as exc:
            logger.debug("Facebook remote_state network error: %s", exc)
            # Lookup failure/timeout must never be treated as confirmed absence.
            return {"exists": None, "state": "error"}

        _raise_for_response(resp, "remote_state")

        resp_data = resp.json() if resp.content else {}
        status_obj = resp_data.get("status") if isinstance(resp_data, dict) else {}
        raw_state = "unknown"
        if isinstance(status_obj, dict):
            vs = status_obj.get("video_status")
            if isinstance(vs, dict):
                raw_state = str(vs.get("state") or "unknown")
            elif isinstance(vs, str) and vs:
                raw_state = vs
            pub_phase = status_obj.get("publishing_phase")
            if raw_state.lower() in ("ready", "unknown") and isinstance(
                pub_phase, dict
            ):
                ps = str(pub_phase.get("status") or "").lower()
                if ps in ("complete", "published"):
                    raw_state = "PUBLISHED"
                elif ps in ("in_progress", "processing"):
                    raw_state = "IN_PROGRESS"
                elif ps in ("error", "failed"):
                    raw_state = "ERROR"

        # Normalize documented video_status and publishing_phase values.
        norm_map = {
            "ready": "published",
            "published": "published",
            "complete": "published",
            "failed": "failed",
            "error": "failed",
            "in_progress": "processing",
            "processing": "processing",
            "uploading": "processing",
        }
        norm = norm_map.get(raw_state.lower(), "unknown")
        return {"exists": True, "state": norm}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        """Fetch reel video insights (plays, social actions) for the given video IDs."""
        if not ids:
            return {}

        page_id = _resolve_page_id(acc)
        if not page_id:
            return None

        token = str(acc.get("access_token") or acc.get("token") or "")
        auth_headers = {"Authorization": f"Bearer {token}"}

        out: dict[str, Any] = {}
        for media_id in ids:
            try:
                resp = httpx.get(
                    f"{GRAPH_API}/{media_id}/video_insights",
                    params={
                        "metric": "fb_reels_total_plays,post_video_social_actions",
                    },
                    headers=auth_headers,
                    timeout=30,
                )
            except httpx.HTTPError as exc:
                logger.debug("Facebook views network error: %s", exc)
                continue
            _raise_for_response(resp, "views")

            resp_data = resp.json() if resp.content else {}
            for entry in resp_data.get("data", []) or []:
                metric_name = str(entry.get("name") or "")
                values = entry.get("values") or [{}]
                raw_val = values[0].get("value", 0) if values else 0
                if metric_name == "fb_reels_total_plays":
                    cur = out.setdefault(
                        media_id, {"plays": 0, "impressions": 0, "engagement": 0}
                    )
                    cur["plays"] = int(raw_val or 0)
                    cur["impressions"] = int(raw_val or 0)
                elif metric_name == "post_video_social_actions":
                    cur = out.setdefault(
                        media_id, {"plays": 0, "impressions": 0, "engagement": 0}
                    )
                    if isinstance(raw_val, dict):
                        cur["engagement"] = sum(
                            int(v)
                            for v in raw_val.values()
                            if isinstance(v, (int, float))
                        )
                    else:
                        cur["engagement"] = int(raw_val or 0)

        return out or None
