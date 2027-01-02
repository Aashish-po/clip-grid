"""Public MP4 ingestion source .

Only enabled when CLIPGRID_INGEST_ALLOW_PUBLIC_MP4=1. Still goes through the
hop-validating SSRF guard in ``safe_outbound``. Refused otherwise with the same
site_allowed message.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from app import config
from app.ingest.base import SourceKind, SourceProbe, SourceRef
from app.ingest.common import safe_get, short_dest, stream_download
from app.safe_outbound import SSRFUnsafeError, validate_outbound_url


class PublicMp4Source:
    kind = SourceKind.PUBLIC_MP4

    def matches(self, url: str) -> bool:
        lowered = (url or "").strip().lower().split("?", 1)[0]
        return lowered.endswith(".mp4")

    def requires_auth(self) -> bool:
        return False

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    @staticmethod
    def _enabled() -> bool:
        return (config.env("CLIPGRID_INGEST_ALLOW_PUBLIC_MP4") or "0").strip() == "1"

    def _refuse_disabled(self) -> None:
        # Same message the existing site_allowed refusal emits.
        raise ValueError("Paste a full link. Public MP4 sources are not enabled.")

    def probe(self, ref: SourceRef) -> SourceProbe:
        if not self._enabled():
            self._refuse_disabled()
        url = str(ref.get("value") or "").strip()
        try:
            validate_outbound_url(url)
        except SSRFUnsafeError as exc:
            raise ValueError(str(exc)) from exc
        with httpx.Client(timeout=30.0, follow_redirects=False) as client:
            resp = safe_get(
                client,
                url,
                headers={"User-Agent": "ClipGrid/1.0"},
                headers_only=True,
            )
            resp.raise_for_status()
            size = int(resp.headers.get("content-length", "0") or "0")
        return SourceProbe(
            duration_s=0.0,
            width=0,
            height=0,
            fps=None,
            has_audio=True,
            size_bytes=size,
            title="",
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        if not self._enabled():
            self._refuse_disabled()
        url = str(ref.get("value") or "").strip()
        try:
            validate_outbound_url(url)
        except SSRFUnsafeError as exc:
            raise ValueError(str(exc)) from exc
        dest = short_dest(dest_dir, "source.mp4")
        return stream_download(url, dest, headers={"User-Agent": "ClipGrid/1.0"})
