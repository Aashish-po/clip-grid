"""Google Drive ingestion source."""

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


class DriveSource:
    kind = SourceKind.DRIVE

    _HOSTS = ("drive.google.com", "docs.google.com")

    def matches(self, url: str) -> bool:
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            return any(host == h or host.endswith("." + h) for h in self._HOSTS)
        except ValueError:
            return False

    def requires_auth(self) -> bool:
        return True

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def _file_id(self, ref: SourceRef) -> str:
        """Extract the Drive file id from the value (either a raw id or a share URL)."""
        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Google Drive file id.")
        # Share links: https://drive.google.com/file/d/<id>/view
        import re

        m = re.search(r"/d/([A-Za-z0-9_-]{10,})", value)
        if m:
            return m.group(1)
        return value

    def _api_urls(self, file_id: str) -> tuple[str, str]:
        """Return (metadata_url, download_url) for the Drive file."""
        meta = f"https://www.googleapis.com/drive/v3/files/{file_id}?fields=name,size,videoMediaMetadata"
        # Drive v3 download URL (no /upload prefix).
        dl = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
        return meta, dl

    def probe(self, ref: SourceRef) -> SourceProbe:
        token = resolve_access_token(ref)
        file_id = self._file_id(ref)
        meta_url, _ = self._api_urls(file_id)
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, meta_url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError(
                    "Google Drive token is expired or lacks permission."
                )
            resp.raise_for_status()
            data: Any = resp.json()
        if not isinstance(data, dict):
            data = {}
        vmm = data.get("videoMediaMetadata") or {}
        duration_ms = vmm.get("durationMillis") or 0
        return SourceProbe(
            duration_s=float(duration_ms) / 1000.0 if duration_ms else 0.0,
            width=int(vmm.get("width") or 0),
            height=int(vmm.get("height") or 0),
            fps=None,
            has_audio=False,
            size_bytes=int(data.get("size") or 0),
            title=str(data.get("name") or ""),
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        token = resolve_access_token(ref)
        file_id = self._file_id(ref)
        _, dl_url = self._api_urls(file_id)
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(
            dl_url, dest, headers={"Authorization": f"Bearer {token}"}
        )
