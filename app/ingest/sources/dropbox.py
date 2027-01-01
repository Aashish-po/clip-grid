"""Dropbox ingestion source."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from app.ingest.base import SourceAuthError, SourceKind, SourceProbe, SourceRef
from app.ingest.common import (
    resolve_access_token,
    short_dest,
    stream_download,
)


class DropboxSource:
    kind = SourceKind.DROPBOX

    def matches(self, url: str) -> bool:
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            return host == "dropbox.com" or host.endswith(".dropbox.com")
        except ValueError:
            return False

    def requires_auth(self) -> bool:
        return True

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def _path(self, ref: SourceRef) -> str:
        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Dropbox file path.")
        return value

    def _meta(self, ref: SourceRef) -> dict[str, Any]:
        token = resolve_access_token(ref)
        path = self._path(ref)
        url = "https://api.dropboxapi.com/2/files/get_metadata"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                url,
                headers=headers,
                json={"path": path, "include_media_info": True},
            )
            if resp.status_code == 401:
                raise SourceAuthError("Dropbox token is expired or revoked.")
            resp.raise_for_status()
            data: Any = resp.json()
        return data if isinstance(data, dict) else {}

    def probe(self, ref: SourceRef) -> SourceProbe:
        data = self._meta(ref)
        return SourceProbe(
            duration_s=0.0,
            width=0,
            height=0,
            fps=None,
            has_audio=True,
            size_bytes=int(data.get("size") or 0),
            title=str(data.get("name") or ""),
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        token = resolve_access_token(ref)
        path = self._path(ref)
        # Request a temporary download link, then stream through the SSRF guard.
        with httpx.Client(timeout=30.0) as client:
            r = client.post(
                "https://api.dropboxapi.com/2/files/get_temporary_link",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json={"path": path},
            )
            if r.status_code == 401:
                raise SourceAuthError("Dropbox token is expired or revoked.")
            r.raise_for_status()
            payload: Any = r.json()
        link = str((payload or {}).get("link") or "")
        if not link:
            raise ValueError("Dropbox returned no download link.")
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(link, dest)
