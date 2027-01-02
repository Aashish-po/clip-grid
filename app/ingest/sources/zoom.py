"""Zoom recording ingestion source (DS-07)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from app.ingest.base import SourceAuthError, SourceKind, SourceProbe, SourceRef
from app.ingest.common import (
    resolve_access_token,
    safe_get,
    short_dest,
    stream_download,
)


class ZoomSource:
    kind = SourceKind.ZOOM

    def matches(self, url: str) -> bool:
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            return host == "zoom.us" or host.endswith(".zoom.us")
        except ValueError:
            return False

    def requires_auth(self) -> bool:
        return True

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def _recording_id(self, ref: SourceRef) -> str:
        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Zoom recording id.")
        # Resolve share URLs and meeting links to the meeting id/UUID.
        import re

        # zoom.us/rec/share/<token> style share links carry a pwd in the query;
        # the meeting id appears in j/ URLs.
        m = re.search(r"zoom\.us/(?:j|rec/share)/([A-Za-z0-9._\-]{6,})", value)
        if m:
            candidate = m.group(1)
            # j/ URLs may include a ?pwd= suffix; strip query.
            candidate = candidate.split("?")[0]
            return candidate
        m = re.search(r"zoom\.us/rec/play/([A-Za-z0-9._\-]+)", value)
        if m:
            return m.group(1)
        # Plain numeric meeting id.
        m = re.match(r"^\d{6,}$", value)
        if m:
            return value
        # UUID form.
        m = re.match(
            r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
            value,
        )
        if m:
            return value
        raise ValueError("Zoom recording id must be a meeting id, UUID, or share URL.")

    def _meta(self, ref: SourceRef) -> dict[str, Any]:
        token = resolve_access_token(ref)
        meeting_id = self._recording_id(ref)
        url = f"https://api.zoom.us/v2/meetings/{meeting_id}/recordings"
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError("Zoom token is expired or lacks permission.")
            resp.raise_for_status()
            data: Any = resp.json()
        return data if isinstance(data, dict) else {}

    def probe(self, ref: SourceRef) -> SourceProbe:
        data = self._meta(ref)
        # Zoom recording metadata: start_time, duration (minutes), recording_files[]
        duration_min = float(data.get("duration") or 0)
        files = data.get("recording_files") or []
        size = 0
        for f in files:
            if isinstance(f, dict) and f.get("file_type") == "MP4":
                size = int(f.get("file_size") or 0)
                break
        return SourceProbe(
            duration_s=duration_min * 60.0,
            width=0,
            height=0,
            fps=None,
            has_audio=True,
            size_bytes=size,
            title=str(data.get("topic") or ""),
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        token = resolve_access_token(ref)
        data = self._meta(ref)
        files = data.get("recording_files") or []
        download_url = ""
        for f in files:
            if (
                isinstance(f, dict)
                and f.get("file_type") == "MP4"
                and f.get("download_url")
            ):
                download_url = str(f["download_url"])
                break
        if not download_url:
            raise ValueError("Zoom recording has no downloadable MP4 file.")
        sep = "&" if "?" in download_url else "?"
        download_url = f"{download_url}{sep}access_token={token}"
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(download_url, dest)
