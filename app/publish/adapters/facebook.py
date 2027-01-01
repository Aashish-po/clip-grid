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
from collections.abc import Callable, Mapping, Sequence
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


def _raise_for_response(resp: httpx.Response, context: str) -> None:
    code = resp.status_code
    if 200 <= code < 300:
        return
    msg = _error_text(resp) or f"HTTP {code}"
    low = msg.lower()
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
            schedule=False,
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
        path: Path,
        title: str,
        caption: str,
        mode: str,
        publish_at: float | None = None,
        board: str | None = None,
        on_progress: Callable[[float], None] | None = None,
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
        upload_url = GRAPH_REELS.format(page_id=page_id)

        form_data: dict[str, str] = {
            "media_type": "REELS",
            "caption": caption[:2200],
            "privacy": json.dumps({"value": privacy}),
        }
        files: dict[str, Any] | None = None

        if total_bytes <= 64 * 1024 * 1024:
            files = {"video": (file_path.name, data, "video/mp4")}
        else:
            chunk_size = 64 * 1024 * 1024
            form_data["upload"] = json.dumps(
                {
                    "chunk_size": str(chunk_size),
                    "total_bytes": str(total_bytes),
                    "upload_phase": "start",
                }
            )

        try:
            resp = httpx.post(
                upload_url,
                headers=auth_headers,
                data=form_data,
                files=files,
                timeout=300,
            )
        except httpx.HTTPError as exc:
            raise PublishError(
                f"Facebook upload network error: {exc}", code="TRANSIENT"
            ) from exc

        _raise_for_response(resp, "media upload")

        if on_progress is not None:
            on_progress(1.0)

        resp_data = resp.json() if resp.content else {}
        media_id = resp_data.get("id") or resp_data.get("media_id")
        if not media_id:
            raise PublishError(
                f"Facebook did not return a media_id: {resp.text[:300]}", code="MEDIA"
            )

        reel_url = f"https://www.facebook.com/{page_id}/reels/{media_id}"

        return PublishResult(
            remote_id=str(media_id),
            url=reel_url,
            remote_handle=str(media_id),
            mode=mode,
            state="published",
        )

    def remote_state(self, acc: dict[str, Any], remote_handle: str) -> dict[str, Any]:
        """Check the publishing status of a Facebook reel by its media_id."""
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
            return {"exists": False, "state": "error"}

        _raise_for_response(resp, "remote_state")

        resp_data = resp.json() if resp.content else {}
        status = resp_data.get("status", {})
        state = (
            status.get("state", "unknown") if isinstance(status, dict) else "unknown"
        )

        return {"exists": True, "state": state}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        """Fetch reel insights (impressions, engagement) for the given media IDs."""
        if not ids:
            return {}

        page_id = _resolve_page_id(acc)
        if not page_id:
            return None

        token = str(acc.get("access_token") or acc.get("token") or "")
        auth_headers = {"Authorization": f"Bearer {token}"}

        out: dict[str, Any] = {}
        for i in range(0, len(ids), 100):
            batch = ids[i : i + 100]
            try:
                resp = httpx.get(
                    GRAPH_INSIGHTS.format(page_id=page_id),
                    params={
                        "metric": "reel_impressions,reel_engagement",
                        "ids": ",".join(batch),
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
                entry_id = str(entry.get("id", ""))
                if entry_id and entry_id in batch:
                    values = entry.get("values") or [{}]
                    metrics = (
                        values[0].get("metric_data", {})
                        if isinstance(values[0], dict)
                        else {}
                    ) or {}
                    out[entry_id] = {
                        "impressions": metrics.get("reel_impressions", 0),
                        "engagement": metrics.get("reel_engagement", 0),
                    }

        return out or None
