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

    def _is_shared_link(self, value: str) -> bool:
        return value.startswith(("http://", "https://")) and self.matches(value)

    def _meta(self, ref: SourceRef) -> dict[str, Any]:
        token = resolve_access_token(ref)
        value = self._path(ref)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        if self._is_shared_link(value):
            url = "https://api.dropboxapi.com/2/sharing/get_shared_link_metadata"
            payload: dict[str, Any] = {"url": value}
        else:
            url = "https://api.dropboxapi.com/2/files/get_metadata"
            payload = {"path": value, "include_media_info": True}
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=headers, json=payload)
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
        value = self._path(ref)
        path = value
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        if self._is_shared_link(value):
            meta = self._meta(ref)
            resolved_path = str(meta.get("path_lower") or meta.get("id") or "")
            if not resolved_path:
                raise ValueError(
                    "Dropbox shared link does not resolve to an accessible file path."
                )
            path = resolved_path
        # Request a temporary download link, then stream through the SSRF guard.
        with httpx.Client(timeout=30.0) as client:
            r = client.post(
                "https://api.dropboxapi.com/2/files/get_temporary_link",
                headers=headers,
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
