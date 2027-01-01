"""Ingestion source registry driven by CLIPGRID_INGEST_SOURCES (DS-07).

Default: youtube, twitch, kick, upload. Providers listed in the env var are
registered; a provider without a contract test in tests/test_ingest_sources.py
does not ship enabled.
"""

from __future__ import annotations

from app import config
from app.ingest.base import SourceKind, SourceProtocol
from app.ingest.sources.drive import DriveSource
from app.ingest.sources.dropbox import DropboxSource
from app.ingest.sources.frameio import FrameioSource
from app.ingest.sources.loom import LoomSource
from app.ingest.sources.public_mp4 import PublicMp4Source
from app.ingest.sources.riverside import RiversideSource
from app.ingest.sources.vimeo import VimeoSource
from app.ingest.sources.ytdlp import (
    KickSource,
    TwitchSource,
    UploadSource,
    YoutubeSource,
)
from app.ingest.sources.zoom import ZoomSource

_FACTORIES: dict[str, type] = {
    SourceKind.YOUTUBE: YoutubeSource,
    SourceKind.TWITCH: TwitchSource,
    SourceKind.KICK: KickSource,
    SourceKind.UPLOAD: UploadSource,
    SourceKind.DRIVE: DriveSource,
    SourceKind.VIMEO: VimeoSource,
    SourceKind.ZOOM: ZoomSource,
    SourceKind.DROPBOX: DropboxSource,
    SourceKind.LOOM: LoomSource,
    SourceKind.RIVERSIDE: RiversideSource,
    SourceKind.FRAMEIO: FrameioSource,
    SourceKind.PUBLIC_MP4: PublicMp4Source,
}

_DEFAULT = ("youtube", "twitch", "kick", "upload")


def _enabled_names() -> list[str]:
    raw = (config.env("CLIPGRID_INGEST_SOURCES") or "").strip()
    names = (
        [s.strip().lower() for s in raw.split(",") if s.strip()]
        if raw
        else list(_DEFAULT)
    )
    # Unknown names are ignored (typos must not break startup).
    return [n for n in names if n in _FACTORIES]


def get(kind: SourceKind | str) -> SourceProtocol | None:
    """Return the registered protocol for *kind*, or None when not enabled."""
    name = kind.value if isinstance(kind, SourceKind) else str(kind).strip().lower()
    if name not in _enabled_names():
        return None
    factory = _FACTORIES.get(name)
    return factory() if factory else None


def all() -> list[SourceProtocol]:
    """Return one instance per enabled kind, in configured order."""
    return [factory() for name in _enabled_names() for factory in [_FACTORIES[name]]]


def enabled_kinds() -> list[SourceKind]:
    return [SourceKind(name) for name in _enabled_names()]


def resolve(url: str) -> SourceProtocol | None:
    """Find the first enabled source whose matches(url) is True."""
    for source in all():
        if source.matches(url):
            return source
    return None


__all__ = ["all", "enabled_kinds", "get", "resolve"]
