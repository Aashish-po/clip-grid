"""Riverside.fm ingestion source."""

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

    _HOSTS = ("riverside.fm", "riverside.com")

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

    def _recording_id(self, ref: SourceRef) -> str:
        import re
        from urllib.parse import urlparse

        value = str(ref.get("value") or "").strip()
        if not value:
            raise ValueError("Missing Riverside recording id.")
        if value.startswith(("http://", "https://")):
            path = urlparse(value).path
            m = re.search(
                r"/recordings/([A-Za-z0-9_-]{6,})",
                path,
            )
            if m:
                return m.group(1)
            m = re.search(
                r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})",
                path,
            )
            if m:
                return m.group(1)
            raise ValueError(
                "Could not extract a Riverside recording id from that link."
            )
        return value

    def _meta(self, ref: SourceRef) -> dict[str, Any]:
        token = resolve_access_token(ref)
        rec_id = self._recording_id(ref)
        url = f"https://platform.riverside.com/api/v3/recordings/{rec_id}"
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = safe_get(client, url, headers=headers)
            if resp.status_code in (401, 403):
                raise SourceAuthError("Riverside token is expired or lacks permission.")
            resp.raise_for_status()
            data: Any = resp.json()
        return data if isinstance(data, dict) else {}

    def _download_url(self, data: dict[str, Any]) -> str:
        # v3 response: tracks[].files[] with download_url + type
        video_types = {"video", "raw_video", "cloud_recording"}
        tracks = data.get("tracks")
        if isinstance(tracks, list):
            for track in tracks:
                if not isinstance(track, dict):
                    continue
                files = track.get("files")
                if not isinstance(files, list):
                    continue
                for file_ in files:
                    if not isinstance(file_, dict):
                        continue
                    url = str(file_.get("download_url") or "")
                    if not url:
                        continue
                    file_type = str(file_.get("type") or "").lower()
                    # Prefer video files
                    if file_type in video_types:
                        return url
            for track in tracks:
                if not isinstance(track, dict):
                    continue
                files = track.get("files")
                if isinstance(files, list):
                    for file_ in files:
                        if isinstance(file_, dict) and file_.get("download_url"):
                            return str(file_["download_url"])
        raise ValueError("Riverside returned no download link.")

    def probe(self, ref: SourceRef) -> SourceProbe:
        data = self._meta(ref)
        duration = float(data.get("duration") or 0.0)
        return SourceProbe(
            duration_s=duration,
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            fps=None,
            has_audio=True,
            size_bytes=0,
            title=str(data.get("name") or ""),
            thumbnail_url=str(data.get("thumbnail_url") or ""),
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        token = resolve_access_token(ref)
        data = self._meta(ref)
        download_url = self._download_url(data)
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(
            download_url, dest, headers={"Authorization": f"Bearer {token}"}
        )
