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

    def _file_ref(self, ref: SourceRef) -> tuple[str, str]:
        """Extract ``(file_id, resource_key)`` from a raw id or Google Drive share URL."""
        import re
        from urllib.parse import parse_qs, urlparse

        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Google Drive file id.")
        resource_key = ""
        file_id = value
        if value.startswith(("http://", "https://")):
            parsed = urlparse(value)
            qs = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
            if qs.get("resourcekey"):
                resource_key = str(qs["resourcekey"][0]).strip()
            m = re.search(r"/d/([A-Za-z0-9_-]{10,})", parsed.path)
            if m:
                file_id = m.group(1)
            elif qs.get("id"):
                file_id = str(qs["id"][0]).strip()
            else:
                raise ValueError("Could not extract Google Drive file id from URL.")
        else:
            m = re.search(r"/d/([A-Za-z0-9_-]{10,})", value)
            if m:
                file_id = m.group(1)
        if not file_id:
            raise ValueError("Missing Google Drive file id.")
        return file_id, resource_key

    def _file_id(self, ref: SourceRef) -> str:
        """Extract the Drive file id from the value (either a raw id or a share URL)."""
        return self._file_ref(ref)[0]

    def _headers(self, token: str, file_id: str, resource_key: str) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {token}"}
        if resource_key:
            headers["X-Goog-Drive-Resource-Keys"] = f"{file_id}/{resource_key}"
        return headers

    def _api_urls(self, file_id: str) -> tuple[str, str]:
        """Return (metadata_url, download_url) for the Drive file."""
        meta = f"https://www.googleapis.com/drive/v3/files/{file_id}?fields=name,size,videoMediaMetadata"
        # Drive v3 download URL (no /upload prefix).
        dl = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
        return meta, dl

    def probe(self, ref: SourceRef) -> SourceProbe:
        token = resolve_access_token(ref)
        file_id, resource_key = self._file_ref(ref)
        meta_url, _ = self._api_urls(file_id)
        headers = self._headers(token, file_id, resource_key)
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
        file_id, resource_key = self._file_ref(ref)
        _, dl_url = self._api_urls(file_id)
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(
            dl_url, dest, headers=self._headers(token, file_id, resource_key)
        )
