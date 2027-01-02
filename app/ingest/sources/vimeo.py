"""Vimeo ingestion source ."""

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


class VimeoSource:
    kind = SourceKind.VIMEO

    def matches(self, url: str) -> bool:
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            return host == "vimeo.com" or host.endswith(".vimeo.com")
        except ValueError:
            return False

    def requires_auth(self) -> bool:
        return True  # Vimeo requires auth for all video access

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def _video_id(self, ref: SourceRef) -> str:
        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Vimeo video id.")
        # Could be a URL (including channel/player URLs) or a numeric id.
        import re

        m = re.search(r"vimeo\.com/(?:channels/[^/]+/|video/|)(\d+)", value)
        if m:
            return m.group(1)
        m = re.search(r"player\.vimeo\.com/video/(\d+)", value)
        if m:
            return m.group(1)
        return value

    def probe(self, ref: SourceRef) -> SourceProbe:
        vid = self._video_id(ref)
        url = f"https://api.vimeo.com/videos/{vid}"
        token = resolve_access_token(ref)
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError("Vimeo token is expired or lacks permission.")
            resp.raise_for_status()
            data: Any = resp.json()
        if not isinstance(data, dict):
            data = {}
        return SourceProbe(
            duration_s=float(data.get("duration") or 0.0),
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            fps=float(data.get("fps") or 0) or None,
            has_audio=True,
            size_bytes=0,
            title=str(data.get("name") or ""),
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        vid = self._video_id(ref)
        url = f"https://api.vimeo.com/videos/{vid}"
        token = resolve_access_token(ref)
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError("Vimeo token is expired or lacks permission.")
            resp.raise_for_status()
            data: Any = resp.json()
        download_url = ""
        if isinstance(data, dict):
            # Prefer download links if present.
            for dl in data.get("download") or []:
                link = dl.get("link") if isinstance(dl, dict) else None
                if link:
                    download_url = str(link)
                    break
            # Fallback to progressive files (mp4).
            if not download_url:
                for f in data.get("files") or []:
                    if isinstance(f, dict):
                        link = f.get("link")
                        if link and str(f.get("type") or "").lower() == "video/mp4":
                            download_url = str(link)
                            break
        if not download_url:
            raise ValueError("Vimeo returned no downloadable video link.")
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(download_url, dest, headers=headers)
