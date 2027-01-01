"""Riverside.fm ingestion source ."""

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


class RiversideSource:
    kind = SourceKind.RIVERSIDE

    def matches(self, url: str) -> bool:
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            return host == "riverside.fm" or host.endswith(".riverside.fm")
        except ValueError:
            return False

    def requires_auth(self) -> bool:
        return True

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def _recording_id(self, ref: SourceRef) -> str:
        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Riverside recording id.")
        return value

    def _meta(self, ref: SourceRef) -> dict[str, Any]:
        token = resolve_access_token(ref)
        rec_id = self._recording_id(ref)
        url = f"https://api.riverside.fm/v1/recordings/{rec_id}"
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError("Riverside token is expired or lacks permission.")
            resp.raise_for_status()
            data: Any = resp.json()
        return data if isinstance(data, dict) else {}

    def probe(self, ref: SourceRef) -> SourceProbe:
        data = self._meta(ref)
        return SourceProbe(
            duration_s=float(data.get("duration") or 0.0),
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            fps=None,
            has_audio=True,
            size_bytes=int(data.get("size") or 0),
            title=str(data.get("name") or ""),
            thumbnail_url=str(data.get("thumbnail_url") or ""),
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        token = resolve_access_token(ref)
        data = self._meta(ref)
        download_url = str(data.get("download_url") or "")
        if not download_url:
            raise ValueError("Riverside returned no download link.")
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(
            download_url, dest, headers={"Authorization": f"Bearer {token}"}
        )
