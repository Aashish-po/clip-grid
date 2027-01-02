"""LinkedIn publish adapter .

Implements ``PublishAdapter`` against the LinkedIn REST Videos and Posts APIs
for both personal profiles (``urn:li:person:<id>``) and organization pages
(``urn:li:organization:<id>``).

When ``w_organization_social`` is absent from an account's granted scopes, the
organization path is skipped cleanly (preflight reports a reason and
``publish()`` raises ``PublishError(code="SCOPE")``) while personal profile
posting continues to work.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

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

API_BASE = "https://api.linkedin.com/rest"
LINKEDIN_VERSION = "202611"
MEMBER_SCOPE = "w_member_social"
ORG_SCOPE = "w_organization_social"
_TIMEOUT = httpx.Timeout(60.0, connect=15.0)
_LITTLE_TEXT_RESERVED = frozenset(r"\|{}@[]()<>#*_~")


def _escape_little_text(text: str) -> str:
    """Escape LinkedIn little text format reserved characters as literal text."""
    return "".join(f"\\{ch}" if ch in _LITTLE_TEXT_RESERVED else ch for ch in text)


def granted_scopes(acc: Mapping[str, Any]) -> set[str]:
    """Return normalized OAuth scopes recorded on *acc*."""
    raw = acc.get("scopes")
    if raw is None:
        return set()
    if isinstance(raw, str):
        parts = raw.replace(",", " ").split()
        return {p.strip() for p in parts if p.strip()}
    if isinstance(raw, Sequence):
        return {str(s).strip() for s in raw if str(s).strip()}
    return set()


def has_org_scope(acc: Mapping[str, Any]) -> bool:
    """Whether *acc* carries the organization posting scope."""
    return ORG_SCOPE in granted_scopes(acc)


def resolve_author_urn(acc: Mapping[str, Any]) -> tuple[str, str]:
    """Resolve ``(author_urn, target_type)`` from *acc*.

    ``target_type`` is ``"member"`` or ``"organization"``.
    Raises ``PublishError(code="MEDIA")`` when no target identifier is present.
    """
    author_urn = str(acc.get("author_urn") or "").strip()
    if author_urn.startswith("urn:li:organization:"):
        return author_urn, "organization"
    if author_urn.startswith("urn:li:person:"):
        return author_urn, "member"

    target_type = str(acc.get("target_type") or "").strip().lower()
    org_id = str(acc.get("organization_id") or acc.get("org_id") or "").strip()
    if target_type in ("organization", "org", "page") or (
        org_id and target_type != "member"
    ):
        if not org_id:
            raise PublishError(
                "LinkedIn organization account is missing organization_id.",
                code="MEDIA",
            )
        return f"urn:li:organization:{org_id}", "organization"

    member_id = str(
        acc.get("member_id")
        or acc.get("person_id")
        or acc.get("external_id")
        or acc.get("sub")
        or ""
    ).strip()
    if not member_id:
        raise PublishError(
            "LinkedIn account is missing member_id / author_urn.",
            code="MEDIA",
        )
    return f"urn:li:person:{member_id}", "member"


def can_publish_org(acc: Mapping[str, Any]) -> bool:
    """True when an account can target a LinkedIn organization page."""
    return has_org_scope(acc) and bool(
        acc.get("organization_id")
        or acc.get("org_id")
        or str(acc.get("author_urn") or "").startswith("urn:li:organization:")
    )


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return (resp.text or "").strip()[:300]
    if isinstance(data, dict):
        msg = data.get("message") or data.get("error_description") or data.get("error")
        if msg:
            return str(msg)[:300]
    return (resp.text or "").strip()[:300]


def _raise_for_response(resp: httpx.Response, context: str) -> None:
    code = resp.status_code
    if 200 <= code < 300:
        return
    msg = _error_text(resp) or f"HTTP {code}"
    low = msg.lower()
    if code == 401:
        raise PublishError(f"LinkedIn auth failed ({context}): {msg}", code="AUTH")
    if code == 403:
        if "not enough permissions" in low or "insufficient permission" in low:
            raise PublishError(
                f"LinkedIn permission denied ({context}): {msg}", code="SCOPE"
            )
        if "app review" in low or "not approved" in low or "marketing developer" in low:
            raise PublishError(
                f"LinkedIn access requires approval ({context}): {msg}",
                code="REVIEW",
            )
        raise PublishError(
            f"LinkedIn permission denied ({context}): {msg}", code="SCOPE"
        )
    if code == 429:
        raise PublishError(
            f"LinkedIn rate limit reached ({context}): {msg}", code="RATE"
        )
    if code in (400, 413, 415, 422):
        if "policy" in low or "spam" in low or "violat" in low:
            raise PublishError(
                f"LinkedIn policy rejection ({context}): {msg}", code="POLICY"
            )
        raise PublishError(f"LinkedIn rejected media ({context}): {msg}", code="MEDIA")
    if code >= 500:
        raise PublishError(
            f"LinkedIn temporary error ({context}): {msg}", code="TRANSIENT"
        )
    raise PublishError(f"LinkedIn error ({context}): {msg}", code="UNKNOWN")


def _headers(acc: Mapping[str, Any]) -> dict[str, str]:
    token = str(acc.get("access_token") or acc.get("token") or "").strip()
    if not token:
        raise PublishError("LinkedIn account is missing an access token.", code="AUTH")
    return {
        "Authorization": f"Bearer {token}",
        "Linkedin-Version": LINKEDIN_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
    }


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
        raise PublishError(f"LinkedIn network error: {exc}", code="TRANSIENT") from exc


class LinkedInAdapter(PublishAdapter):
    """Publish videos to a LinkedIn personal profile or organization page."""

    platform = Platform.LINKEDIN.value

    def __init__(self, *, client: httpx.Client | None = None) -> None:
        self._client = client

    def capabilities(self) -> Capabilities:
        return for_platform(Platform.LINKEDIN)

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
            max_s = float(caps.get("max_duration_s", 900))
            if dur <= 0:
                reasons.append("invalid duration")
            elif dur < min_s:
                reasons.append(f"duration below LinkedIn minimum ({min_s:g}s)")
            elif dur > max_s:
                reasons.append(f"duration exceeds LinkedIn limit ({max_s:g}s)")
        aspect = clip.get("aspectRatio") or clip.get("ratio")
        allowed_aspects = caps.get("aspects") or ()
        if aspect and allowed_aspects and str(aspect) not in allowed_aspects:
            reasons.append(f"unsupported aspect ratio: {aspect}")
        size_bytes = clip.get("size_bytes")
        max_bytes = caps.get("max_bytes")
        if size_bytes is not None and max_bytes is not None:
            try:
                if int(size_bytes) > int(max_bytes):
                    reasons.append("clip exceeds LinkedIn maximum file size")
            except (TypeError, ValueError):
                reasons.append("invalid clip size metadata")
        if acc is not None:
            try:
                _urn, target_type = resolve_author_urn(acc)
            except PublishError as exc:
                reasons.append(str(exc))
            else:
                scopes = granted_scopes(acc)
                if target_type == "organization" and ORG_SCOPE not in scopes:
                    reasons.append(f"missing {ORG_SCOPE} scope for organization page")
                elif target_type == "member" and scopes and MEMBER_SCOPE not in scopes:
                    reasons.append(f"missing {MEMBER_SCOPE} scope for profile posting")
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
                f"LinkedIn does not support {mode_norm!r} publishing mode.",
                code="MEDIA",
            )
        headers = _headers(acc)
        author_urn, target_type = resolve_author_urn(acc)
        scopes = granted_scopes(acc)
        if target_type == "organization" and ORG_SCOPE not in scopes:
            raise PublishError(
                f"LinkedIn organization posting requires {ORG_SCOPE}; skipping organization target.",
                code="SCOPE",
            )
        if target_type == "member" and scopes and MEMBER_SCOPE not in scopes:
            raise PublishError(
                f"LinkedIn profile posting requires {MEMBER_SCOPE}.",
                code="SCOPE",
            )

        media_path = Path(path)
        if not media_path.is_file():
            raise PublishError(f"Clip file not found: {media_path}", code="MEDIA")
        data = media_path.read_bytes()
        file_size = len(data)
        if file_size <= 0:
            raise PublishError("Clip file is empty.", code="MEDIA")
        caps = self.capabilities()
        if file_size > int(caps["max_bytes"]):
            raise PublishError("Clip file exceeds LinkedIn maximum size.", code="MEDIA")

        # 1. Initialize upload
        init_resp = _request(
            self._client,
            "POST",
            f"{API_BASE}/videos?action=initializeUpload",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "initializeUploadRequest": {
                    "owner": author_urn,
                    "fileSizeBytes": file_size,
                    "uploadCaptions": False,
                    "uploadThumbnail": False,
                }
            },
        )
        _raise_for_response(init_resp, "initializeUpload")
        init_val = (init_resp.json() or {}).get("value") or {}
        video_urn = str(init_val.get("video") or "")
        upload_token = str(init_val.get("uploadToken") or "")
        instructions = list(init_val.get("uploadInstructions") or [])
        if not video_urn or not instructions:
            raise PublishError(
                "LinkedIn initializeUpload did not return video URN or upload instructions.",
                code="MEDIA",
            )

        # 2. Upload parts
        part_ids: list[str] = []
        total_instructions = len(instructions)
        for idx, inst in enumerate(instructions):
            upload_url = str(inst.get("uploadUrl") or "")
            first = int(inst.get("firstByte", 0))
            last = int(inst.get("lastByte", file_size - 1))
            chunk = data[first : last + 1]
            put_resp = _request(
                self._client,
                "PUT",
                upload_url,
                headers={"Content-Type": "application/octet-stream"},
                content=chunk,
            )
            _raise_for_response(put_resp, f"upload part {idx}")
            etag = put_resp.headers.get("ETag") or put_resp.headers.get("etag") or ""
            if etag:
                part_ids.append(etag.strip('"'))
            if on_progress is not None:
                on_progress(min(1.0, (idx + 1) / total_instructions))

        # 3. Finalize upload
        fin_resp = _request(
            self._client,
            "POST",
            f"{API_BASE}/videos?action=finalizeUpload",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "finalizeUploadRequest": {
                    "video": video_urn,
                    "uploadToken": upload_token,
                    "uploadedPartIds": part_ids,
                }
            },
        )
        _raise_for_response(fin_resp, "finalizeUpload")

        # 4. Create post
        raw_commentary = (caption or title or "").strip()[
            : int(caps["caption_max_chars"])
        ]
        commentary = _escape_little_text(raw_commentary)
        post_resp = _request(
            self._client,
            "POST",
            f"{API_BASE}/posts",
            headers={**headers, "Content-Type": "application/json"},
            json={
                "author": author_urn,
                "commentary": commentary,
                "visibility": "PUBLIC",
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": [],
                },
                "content": {
                    "media": {
                        "id": video_urn,
                        "title": (title or "Clip")[:200],
                    }
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
            },
        )
        _raise_for_response(post_resp, "create post")
        post_urn = (
            post_resp.headers.get("x-restli-id")
            or post_resp.headers.get("X-RestLi-Id")
            or ""
        ).strip()
        if not post_urn and post_resp.content:
            try:
                post_urn = str((post_resp.json() or {}).get("id") or "")
            except ValueError:
                post_urn = ""
        if not post_urn:
            post_urn = video_urn

        return PublishResult(
            remote_id=post_urn,
            url=f"https://www.linkedin.com/feed/update/{post_urn}",
            remote_handle=post_urn,
            mode=PublishMode.DIRECT.value,
            state="published",
            target_type=target_type,
            author_urn=author_urn,
        )

    def remote_state(
        self,
        acc: dict[str, Any] | None = None,
        remote_handle: str | None = None,
    ) -> dict[str, Any]:
        if acc is None or not remote_handle:
            return {"exists": None, "state": "unavailable"}

        headers = _headers(acc)
        encoded = quote(str(remote_handle), safe="")
        resp = _request(
            self._client,
            "GET",
            f"{API_BASE}/posts/{encoded}",
            headers=headers,
        )
        if resp.status_code == 404:
            return {"exists": False, "state": "missing"}
        if resp.status_code == 403:
            # Write-only member tokens cannot GET /rest/posts/{urn}.
            return {"exists": None, "state": "unavailable"}
        _raise_for_response(resp, "remote_state")
        body = resp.json() if resp.content else {}
        raw_state = (
            str(body.get("lifecycleState") or "").strip().upper()
            if isinstance(body, dict)
            else ""
        )
        state = {
            "PUBLISHED": "published",
            "PROCESSING": "processing",
            "DRAFT": "processing",
            "PUBLISHED_EDITED": "published",
            "PUBLISH_FAILED": "failed",
            "FAILED": "failed",
            "DELETED": "missing",
        }.get(raw_state, "unknown" if raw_state else "published")
        return {"exists": state != "missing", "state": state}

    def views(self, acc: dict[str, Any], ids: list[str]) -> dict[str, Any] | None:
        del acc, ids
        return {}
