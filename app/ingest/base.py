"""The Source contract every ClipGrid ingestion adapter implements.

A source is one place ClipGrid can read video from: youtube.com, twitch.tv,
kick.com, a local upload, or one of the 8 providers from DS-07
(drive, vimeo, zoom, dropbox, loom, riverside, frameio, public_mp4).

Everything is synchronous: probe/inspect and fetch/downstream download happen in
the job worker thread, never blocking FastAPI's event loop.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Protocol, TypedDict


class SourceKind(str, Enum):
    YOUTUBE = "youtube"
    TWITCH = "twitch"
    KICK = "kick"
    UPLOAD = "upload"
    DRIVE = "drive"
    VIMEO = "vimeo"
    ZOOM = "zoom"
    DROPBOX = "dropbox"
    LOOM = "loom"
    RIVERSIDE = "riverside"
    FRAMEIO = "frameio"
    PUBLIC_MP4 = "public_mp4"


# Kinds that arrive through the media/yt-dlp path (no auth cookie needed by
# ClipGrid itself; the provider handles credentials).
YTDLP_KINDS: frozenset[SourceKind] = frozenset(
    {SourceKind.YOUTUBE, SourceKind.TWITCH, SourceKind.KICK, SourceKind.UPLOAD}
)
# Kinds that speak a provider REST API directly.
PROVIDER_KINDS: frozenset[SourceKind] = frozenset(
    {
        SourceKind.DRIVE,
        SourceKind.VIMEO,
        SourceKind.ZOOM,
        SourceKind.DROPBOX,
        SourceKind.LOOM,
        SourceKind.RIVERSIDE,
        SourceKind.FRAMEIO,
        SourceKind.PUBLIC_MP4,
    }
)


class SourceRef(TypedDict, total=False):
    """A single reference to one video at one source.

    kind: one of SourceKind values.
    value: the URL (youtube/twitch/kick/public_mp4) or provider file id
           (drive/vimeo/zoom/dropbox/loom/riverside/frameio), or "" for upload.
    auth: an ingest_connections id or None when no token is required.
    """

    kind: str
    value: str
    auth: str | None


class SourceProbe(TypedDict, total=False):
    duration_s: float
    width: int
    height: int
    fps: float | None
    has_audio: bool
    size_bytes: int
    title: str
    thumbnail_url: str


class ClipgridError(Exception):
    """Base for app-level errors (core.errors not present in this tree)."""


class SourceAuthError(ClipgridError):
    """A provider token is missing or expired for this source."""


class SourceProtocol(Protocol):
    kind: str

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def requires_auth(self) -> bool:
        raise NotImplementedError

    def probe(self, ref: SourceRef) -> SourceProbe:
        raise NotImplementedError

    def fetch(
        self, ref: SourceRef, dest_dir: Path, *, max_height: int = 720
    ) -> Path:
        raise NotImplementedError

    def live_url(self, ref: SourceRef) -> str | None:
        raise NotImplementedError
