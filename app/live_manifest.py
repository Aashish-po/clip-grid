"""Resolve live sources to playable HLS playlists.

Identify the platform from the host and inspect individual formats when the
main media URL does not point to a playlist.
"""

from typing import Any
from urllib.parse import urlparse

from app import live as live_mod
from app import media


def _detect_platform(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if "twitch.tv" in host:
        return "twitch"
    if "kick.com" in host:
        return "kick"
    return "hls"


def _resolve_manifest_url(source_url: str) -> tuple[str, dict[str, Any]]:
    """Extract a playable HLS manifest URL from media.info(), including formats fallback."""
    normalized = live_mod.normalize(source_url)
    meta = media.info(normalized)

    manifest = meta.get("manifest_url") or meta.get("url") or ""
    if not manifest or (".m3u8" not in manifest.lower() and meta.get("formats")):
        formats = meta.get("formats") or []
        hls_formats = [
            f
            for f in formats
            if isinstance(f, dict)
            and f.get("url")
            and (
                "m3u8" in str(f.get("protocol", "")).lower()
                or ".m3u8" in str(f.get("url", "")).lower()
                or ".m3u8" in str(f.get("manifest_url", "")).lower()
            )
        ]
        if hls_formats:
            best = hls_formats[-1]
            manifest = best.get("manifest_url") or best.get("url") or manifest

    if not manifest and normalized.lower().endswith(".m3u8"):
        manifest = normalized
    if not manifest:
        raise ValueError("No playable HLS manifest found for this stream")
    return manifest, meta
