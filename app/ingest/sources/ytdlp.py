"""yt-dlp wrapper sources: youtube, twitch, kick, upload.

These stay thin: probe delegates to media.info/preview, fetch to media.download.
``media.site_allowed`` stays the yt-dlp gate — unknown sites are refused there.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from app import media
from app.ingest.base import SourceKind, SourceProbe, SourceRef


class _YtDlpSource:
    kind: str = ""
    _HOSTS: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlparse((url or "").strip()).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self._HOSTS)

    def requires_auth(self) -> bool:
        return False

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def probe(self, ref: SourceRef) -> SourceProbe:
        url = str(ref.get("value") or "").strip()
        meta = media.info(url)
        return SourceProbe(
            duration_s=float(meta.get("duration") or 0.0),
            width=0,
            height=0,
            fps=None,
            has_audio=True,
            size_bytes=0,
            title=str(meta.get("title") or ""),
            thumbnail_url=str(meta.get("thumbnail") or ""),
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        url = str(ref.get("value") or "").strip()
        return media.download(url, dest_dir, height=max_height)


class YoutubeSource(_YtDlpSource):
    kind = SourceKind.YOUTUBE
    _HOSTS = ("youtube.com", "youtu.be")


class TwitchSource(_YtDlpSource):
    kind = SourceKind.TWITCH
    _HOSTS = ("twitch.tv",)


class KickSource(_YtDlpSource):
    kind = SourceKind.KICK
    _HOSTS = ("kick.com",)


class UploadSource:
    """Local file upload — no network. The dashboard upload flow creates the
    job with the file already inside its job dir; probe/fetch here exist so
    the registry treats upload as a first-class kind."""

    kind = SourceKind.UPLOAD

    def matches(self, url: str) -> bool:
        return False  # uploads arrive as files, not URLs

    def requires_auth(self) -> bool:
        return False

    def live_url(self, ref: SourceRef) -> str | None:
        return None

    def probe(self, ref: SourceRef) -> SourceProbe:
        path = Path(str(ref.get("value") or ""))
        meta = media.probe(path)
        return SourceProbe(
            duration_s=float(meta.get("duration") or 0.0),
            width=int(meta.get("width") or 0),
            height=int(meta.get("height") or 0),
            fps=None,
            has_audio=True,
            size_bytes=path.stat().st_size if path.exists() else 0,
            title=path.name,
            thumbnail_url="",
        )

    def fetch(self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720) -> Path:
        src = Path(str(ref.get("value") or ""))
        if not src.is_file():
            raise ValueError("Uploaded file not found.")
        dest = dest_dir / "source.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        import shutil

        shutil.copy2(src, dest)
        return dest
