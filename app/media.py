"""Media ingestion: link downloads, probing, audio extraction, and loudness."""

from __future__ import annotations

import base64
import contextlib
import functools
import json
import logging
import math
import re
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import httpx
import numpy as np
import soundfile as sf

from . import config

logger = logging.getLogger(__name__)

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_download_slots = threading.BoundedSemaphore(config.DOWNLOAD_WORKERS)
# yt-dlp's socket_timeout does not cover FFmpeg's network reads.
_FFMPEG_READ_TIMEOUT = "20000000"
# Abort downloads that stop making meaningful progress instead of holding a slot forever.
DOWNLOAD_STALL_SECONDS = 45.0
_STALL_MIN_BYTES = 1024.0

# YouTube's media CDN rejects plain requests and Range requests larger than a
# few MiB. ffmpeg (yt-dlp's external downloader) sends neither, so long videos
# used to stall at "Finishing the clips" forever. Fetch in small bounded ranges.
_RANGE_CHUNK = 4 * 1024 * 1024
_RANGE_TIMEOUT = 30.0
_RANGE_RETRIES = 3
_CACHE_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_CACHE_GUARD = threading.Lock()

# Pause YouTube downloads temporarily if the server hits bot verification ("sign in to confirm").
YT_PAUSE = 600
_yt_refused_until = 0.0
YT_BLOCKED = (
    "YouTube isn't letting ClipGrid download videos right now. Upload the video file instead, or use a "
    "link from another supported site. An admin can fix this by adding YouTube cookies under Settings, Connected apps. "
    "YouTube links will be tried again in about 10 minutes."
)
_BOT_CHECK = re.compile(
    r"not a bot|confirm you.?re not|sign in to confirm(?! your age)", re.IGNORECASE
)


class YouTubeBlocked(RuntimeError):
    """Raised when YouTube temporarily refuses downloads from this server."""


def is_youtube(url: str) -> bool:
    """Return True if url points to a YouTube or youtu.be host."""
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host in ("youtube.com", "youtu.be") or host.endswith(
        (".youtube.com", ".youtu.be")
    )


def youtube_paused() -> bool:
    """Return True while the YouTube bot-refusal cooldown is active."""
    return time.time() < _yt_refused_until


def check_youtube(url: str) -> None:
    """Raise YouTubeBlocked immediately if YouTube is currently refusing this server."""
    if is_youtube(url) and youtube_paused():
        raise YouTubeBlocked(YT_BLOCKED)


def note_refusal(url: str, err: BaseException) -> bool:
    """Start the YouTube cooldown if err matches a bot check; return True if triggered."""
    global _yt_refused_until
    if is_youtube(url) and _BOT_CHECK.search(str(err)):
        _yt_refused_until = time.time() + YT_PAUSE
        return True
    return False


@contextlib.contextmanager
def _youtube_guard(url: str) -> Generator[None, None, None]:
    """Enforce YouTube cooldown before running and convert bot refusals into YouTubeBlocked."""
    check_youtube(url)
    try:
        yield
    except YouTubeBlocked:
        raise
    except Exception as e:
        if note_refusal(url, e):
            raise YouTubeBlocked(YT_BLOCKED) from None
        raise


def site_allowed(url: str) -> bool:
    """Return True if url uses http/https on a domain listed in config.ALLOWED_SITES."""
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and any(
        host == s or host.endswith("." + s) for s in config.ALLOWED_SITES
    )


def run(
    cmd: Sequence[str | Path],
    cwd: str | Path | None = None,
    timeout: int = 3600,
) -> str:
    """Run an external CLI command and return stdout, or raise RuntimeError on failure/timeout."""
    str_cmd = [str(part) for part in cmd]
    try:
        p = subprocess.run(
            str_cmd,
            cwd=cwd,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"{Path(str_cmd[0]).name} took too long and was stopped."
        ) from None
    if p.returncode != 0:
        raise RuntimeError(f"{Path(str_cmd[0]).name} failed: {p.stderr[-1500:]}")
    return p.stdout


class _Quiet:
    """Suppresses yt-dlp console log output."""

    def debug(self, m: Any) -> None:
        pass

    def info(self, m: Any) -> None:
        pass

    def warning(self, m: Any) -> None:
        pass

    def error(self, m: Any) -> None:
        pass


@contextlib.contextmanager
def _stage_timer(
    stage: str, identifier: str = "", section: tuple[float, float] | None = None
) -> Generator[None, None, None]:
    """Log only fixed stage labels, outcome and elapsed time, never provider URLs."""
    began = time.monotonic()
    outcome = "error"
    identifier = re.sub(r"[^A-Za-z0-9_.-]", "_", identifier)[:100]
    logger.info("Media stage=%s item=%s section=%s started", stage, identifier, section)
    try:
        yield
        outcome = "done"
    finally:
        logger.info(
            "Media stage=%s item=%s outcome=%s elapsed=%.3fs",
            stage,
            identifier,
            outcome,
            time.monotonic() - began,
        )


def cookie_opts(url: str = "") -> dict[str, Any]:
    """Return the matching site's cookiefile, plus YouTube's optional PO-token."""
    opts: dict[str, Any] = {}
    host = urlparse((url or "").strip()).hostname or ""
    site = config.cookie_site_for(host)
    if site:
        f = config.cookie_path(site)
        if f.is_file():
            opts["cookiefile"] = str(f)
    if site == "youtube":
        po_token = (config.env("CLIPGRID_YT_PO_TOKEN") or "").strip()
        if po_token:
            opts["extractor_args"] = {
                "youtube": {
                    "player_client": ["web", "mweb"],
                    "po_token": [f"web+{po_token}"],
                }
            }
    return opts


def _video_format(height: int) -> str:
    """Build the yt-dlp format selector capped at the requested vertical resolution."""
    return f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={height}]+ba/b[height<={height}]/b"


def _video_retry_format(height: int) -> str:
    """Prefer non-AVC1/non-M4A streams when the first video format transfer is denied."""
    return (
        f"bv*[height<={height}][vcodec!^=avc1]+ba[ext!=m4a]/"
        f"bv*[height<={height}][vcodec!^=avc1]+ba/"
        f"bv*[height<={height}]+ba/b[height<={height}]/b"
    )


def _biggest(job_dir: Path, stem: str) -> Path:
    """Return the largest non-temporary output file matching stem.* in job_dir."""
    files = sorted(
        (p for p in job_dir.glob(stem + ".*") if p.suffix not in (".part", ".ytdl")),
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return files[0]


def _range_total(client: Any, url: str, headers: Mapping[str, str]) -> int:
    """Ask the server for the full object size with a tiny bounded range."""
    r = client.head(
        url,
        headers={**headers, "Range": "bytes=0-0"},
        timeout=_RANGE_TIMEOUT,
    )
    cr = r.headers.get("Content-Range", "")
    if r.status_code in (200, 206) and "/" in cr:
        try:
            return int(cr.rsplit("/", 1)[1])
        except ValueError:
            pass
    raise RuntimeError("Could not find the size of the video stream.")


def _range_fetch(
    client: Any,
    url: str,
    headers: Mapping[str, str],
    dest: Path,
    total: int,
    on_bytes: Callable[[int, int], Any] | None = None,
) -> Path:
    """Download a whole stream in bounded ranges, retrying each chunk on its own."""
    from yt_dlp.utils import DownloadError

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with part.open("wb") as out:
        pos = 0
        while pos < total:
            stop = min(pos + _RANGE_CHUNK - 1, total - 1)
            want = stop - pos + 1
            for attempt in range(_RANGE_RETRIES):
                try:
                    r = client.get(
                        url,
                        headers={**headers, "Range": f"bytes={pos}-{stop}"},
                        timeout=_RANGE_TIMEOUT,
                    )
                    if r.status_code == 403:
                        raise DownloadError(
                            "unable to download video data: HTTP Error 403"
                        )
                    r.raise_for_status()
                    if r.status_code != 206 or len(r.content) != want:
                        raise RuntimeError(
                            f"Range {pos}-{stop}: HTTP {r.status_code}, "
                            f"{len(r.content)}/{want} bytes returned"
                        )
                    out.write(r.content)
                    break
                except Exception:
                    if attempt == _RANGE_RETRIES - 1:
                        raise
                    time.sleep(1 + attempt)
            pos = stop + 1
            if on_bytes:
                on_bytes(pos, total)
    part.replace(dest)
    return dest


class _RangeUnsupported(RuntimeError):
    """The selected format cannot be fetched with plain HTTP range requests."""


def _cache_lock(key: tuple[str, str]) -> threading.Lock:
    with _CACHE_GUARD:
        return _CACHE_LOCKS.setdefault(key, threading.Lock())


def _youtube_fetch(
    ydl: Any,
    url: str,
    job_dir: Path,
    stem: str,
    opts: Mapping[str, Any],
    section: tuple[float, float] | None,
) -> Path:
    """Fetch YouTube streams with bounded ranges, then mux/cut locally.

    yt-dlp delegates network reads to ffmpeg, which YouTube's CDN now refuses
    (403) or leaves hanging. Plain HTTP Range requests work; each stream is
    cached in the job folder so several clips from one video share one download.
    """
    raw = ydl.extract_info(url, download=False)
    formats = raw.get("requested_formats") or [raw]
    streams = [
        f
        for f in formats
        if str(f.get("url") or "").startswith(("http://", "https://"))
    ]
    if not streams:
        raise _RangeUnsupported("No directly downloadable HTTP stream.")
    base_headers = raw.get("http_headers") or {}
    hooks = list(opts.get("progress_hooks") or [])

    def progress(key: str, done: int, total: int, finished: bool = False) -> None:
        for hook in hooks:
            hook(
                {
                    "status": "finished" if finished else "downloading",
                    "tmpfilename": key,
                    "downloaded_bytes": done,
                    "total_bytes": total,
                }
            )

    cached: list[Path] = []
    with httpx.Client(timeout=_RANGE_TIMEOUT, follow_redirects=True) as client:
        for fmt in streams:
            fid = str(fmt.get("format_id") or len(cached))
            video = fmt.get("vcodec") != "none"
            suffix = ".mp4" if video else ".m4a"
            cache = job_dir / f".ytcache_{fid}{suffix}"
            headers = fmt.get("http_headers") or base_headers
            total = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
            if not total:
                total = _range_total(client, str(fmt["url"]), headers)
            with _cache_lock((str(job_dir), fid)):
                if not cache.is_file() or cache.stat().st_size < total:
                    _range_fetch(
                        client,
                        str(fmt["url"]),
                        headers,
                        cache,
                        total,
                        functools.partial(progress, fid),
                    )
                progress(fid, total, total, finished=True)
            cached.append(cache)

    final = job_dir / f"{stem}.mp4"
    cmd: list[str] = ["ffmpeg", "-y", "-loglevel", "error"]
    for path in cached:
        if section:
            cmd += ["-ss", f"{max(0.0, section[0]):.2f}"]
        cmd += ["-i", str(path)]
    if section:
        cmd += ["-t", f"{max(0.1, section[1] - section[0]):.2f}"]
    cmd += ["-c", "copy"]
    if len(cached) > 1:
        cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    cmd += [str(final)]
    result = subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        creationflags=NO_WINDOW,
        timeout=3600,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr[-1000:]}")
    return final


def _do_download(
    ydl: Any,
    url: str,
    job_dir: Path,
    stem: str,
    opts: Mapping[str, Any],
    section: tuple[float, float] | None,
) -> None:
    """Use bounded ranges for YouTube; leave every other site on yt-dlp."""
    if is_youtube(url):
        try:
            _youtube_fetch(ydl, url, job_dir, stem, opts, section)
            return
        except _RangeUnsupported:
            pass
    ydl.download([url])


def info(url: str) -> dict[str, Any]:
    """Fetch basic metadata (title, uploader, duration, live flag, thumbnail, kind) without downloading."""
    with _stage_timer("metadata"), _youtube_guard(url), _ydl({}, url) as ydl:
        raw_info = ydl.extract_info(url, download=False)
    meta: dict[str, Any] = dict(raw_info) if isinstance(raw_info, Mapping) else {}
    return {
        "title": meta.get("title") or "",
        "uploader": meta.get("uploader") or meta.get("channel") or "",
        "duration": float(meta.get("duration") or 0),
        "is_live": bool(meta.get("is_live")),
        "thumbnail": meta.get("thumbnail") or "",
        "kind": meta.get("_type") or "video",
    }


def youtube_words(url: str) -> tuple[list[dict[str, Any]], str] | None:
    """Fetch word-level captions in the original spoken language as ([{'w', 's', 'e'}], lang), or None."""
    if not is_youtube(url):
        return None

    with _youtube_guard(url), _ydl({}, url) as ydl:
        raw_info = ydl.extract_info(url, download=False)
        meta: dict[str, Any] = dict(raw_info) if isinstance(raw_info, Mapping) else {}
        raw_auto = meta.get("automatic_captions")
        auto: dict[str, Any] = dict(raw_auto) if isinstance(raw_auto, Mapping) else {}
        lang = str(meta.get("language") or "").strip().lower()
        base = lang.split("-")[0] if lang else ""
        candidates = [f"{lang}-orig", lang, f"{base}-orig", base]
        key = next((c for c in candidates if c and c in auto), None)
        if not key:
            key = next((k for k in auto if str(k).endswith("-orig")), None)
        raw_formats = auto.get(key) if key else []
        formats: list[Any] = (
            list(raw_formats) if isinstance(raw_formats, Sequence) else []
        )
        track = next(
            (
                f
                for f in formats
                if isinstance(f, Mapping) and f.get("ext") == "json3" and f.get("url")
            ),
            None,
        )
        if not track:
            return None
        raw = ydl.urlopen(str(track["url"])).read(40_000_000)
    parsed = json.loads(raw)
    data: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    return _caption_words(data), str(key).replace("-orig", "") if key else ""


def youtube_english_words(url: str) -> list[dict[str, Any]] | None:
    """Fetch English captions (manual or auto-translated) as [{'w', 's', 'e'}, ...], or None."""
    if not is_youtube(url):
        return None

    with _youtube_guard(url), _ydl({}, url) as ydl:
        raw_info = ydl.extract_info(url, download=False)
        meta: dict[str, Any] = dict(raw_info) if isinstance(raw_info, Mapping) else {}
        tracks: list[Any] = []
        for group_key in ("subtitles", "automatic_captions"):
            raw_group = meta.get(group_key)
            group: dict[str, Any] = (
                dict(raw_group) if isinstance(raw_group, Mapping) else {}
            )
            for k in ("en", "en-US", "en-GB"):
                raw_list = group.get(k)
                fmts: list[Any] = (
                    list(raw_list) if isinstance(raw_list, Sequence) else []
                )
                tracks.append(
                    next(
                        (
                            f
                            for f in fmts
                            if isinstance(f, Mapping)
                            and f.get("ext") == "json3"
                            and f.get("url")
                        ),
                        None,
                    )
                )
        track = next((t for t in tracks if t), None)
        if not track:
            return None
        raw = ydl.urlopen(str(track["url"])).read(40_000_000)
    parsed = json.loads(raw)
    data: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    words = _caption_words(data)
    return words or None


def _caption_words(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse YouTube json3 caption events into sorted word entries with start ('s') and end ('e') times."""
    words: list[dict[str, Any]] = []
    raw_events = data.get("events")
    # Guard against strings/bytes since Sequence matches str/bytes in Python typing.
    events: list[Any] = (
        list(raw_events)
        if isinstance(raw_events, Sequence) and not isinstance(raw_events, (str, bytes))
        else []
    )

    for ev in events:
        if not isinstance(ev, Mapping):
            continue
        raw_segs = ev.get("segs")
        seg_list: list[Any] = (
            list(raw_segs)
            if isinstance(raw_segs, Sequence) and not isinstance(raw_segs, (str, bytes))
            else []
        )
        segs: list[Mapping[str, Any]] = [
            seg
            for seg in seg_list
            if isinstance(seg, Mapping) and str(seg.get("utf8") or "").strip()
        ]
        if not segs:
            continue

        raw_start = ev.get("tStartMs")
        raw_dur = ev.get("dDurationMs")
        t0 = float(raw_start) if isinstance(raw_start, (int, float, str)) else 0.0
        dur = float(raw_dur) if isinstance(raw_dur, (int, float, str)) else 0.0
        timed = len(segs) > 1 or "tOffsetMs" in segs[0]

        for seg in segs:
            tokens = str(seg.get("utf8") or "").split()
            raw_offset = seg.get("tOffsetMs")
            offset = (
                float(raw_offset) if isinstance(raw_offset, (int, float, str)) else 0.0
            )
            token_count = max(1, len(tokens))

            for idx, token in enumerate(tokens):
                # Ignore bracketed cues such as [Music] or redacted placeholders.
                if re.fullmatch(r"[\[(].*[\])]", token) or token in ("[", "]", "__"):
                    continue
                # Spread untimed lines evenly across the event duration.
                at_ms = t0 + offset if timed else t0 + (dur * idx) / token_count
                words.append({"w": token, "s": round(at_ms / 1000.0, 2)})

    words.sort(key=lambda item: float(item["s"]))

    # Derive end timestamps clamped to at least 80 ms, at most 600 ms, and before the next word.
    for idx, entry in enumerate(words):
        start_sec = float(entry["s"])
        next_start = (
            float(words[idx + 1]["s"]) if idx + 1 < len(words) else start_sec + 0.4
        )
        entry["s"] = start_sec
        entry["e"] = round(max(start_sec + 0.08, min(next_start, start_sec + 0.6)), 2)

    return words


_PREVIEWS: dict[str, dict[str, Any]] = {}


def _ydl(opts: Mapping[str, Any], url: str = "") -> Any:
    """Create a configured yt_dlp.YoutubeDL instance with safe defaults and caller overrides."""
    import yt_dlp

    # Avoid walking full playlists/channels; extract only the single target item.
    merged: dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "logger": _Quiet(),
        "extract_flat": "in_playlist",
        "playlistend": 1,
        "socket_timeout": 20,
        "concurrent_fragment_downloads": 4,
        "retries": 2,
        "fragment_retries": 2,
        "extractor_retries": 1,
        "file_access_retries": 1,
        "retry_sleep_functions": {
            kind: lambda attempt: min(0.5 * (attempt + 1), 2.0)
            for kind in ("http", "fragment", "extractor", "file_access")
        },
        "sleep_interval": 1,
        "max_sleep_interval": 1,
        **cookie_opts(url),
        **opts,
    }
    return yt_dlp.YoutubeDL(cast(Any, merged))


def preview(url: str) -> dict[str, Any]:
    """Return cached or freshly fetched video metadata plus an inline data-URI thumbnail."""
    clean_url = url.strip()
    if clean_url in _PREVIEWS:
        return _PREVIEWS[clean_url]
    meta = info(clean_url)
    if meta["kind"] != "video" or not meta["title"]:
        raise ValueError("That link is a channel or playlist, not a single video.")
    thumb_url = str(meta.get("thumbnail") or "")
    thumb_data: dict[str, Any] = {
        "title": str(meta["title"])[:200],
        "uploader": str(meta["uploader"])[:120],
        "duration": meta["duration"],
        "is_live": meta["is_live"],
        "thumb": "",
    }
    if thumb_url.startswith("https://"):
        try:
            r = httpx.get(
                thumb_url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=6,
                follow_redirects=True,
            )
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            raw = r.content[:600_001]
            if (
                ctype in ("image/jpeg", "image/png", "image/webp")
                and len(raw) <= 600_000
            ):
                thumb_data["thumb"] = (
                    f"data:{ctype};base64," + base64.b64encode(raw).decode()
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/media.py:371: %s", exc)
    if len(_PREVIEWS) > 300:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    _PREVIEWS[clean_url] = thumb_data
    return thumb_data


def save_thumb(job_dir: Path, url: str = "", video: Path | None = None) -> bool:
    """Write clips/thumb.jpg from a link preview or an extracted frame of video; return True on success."""
    out = Path(job_dir) / "clips" / "thumb.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url:
            p = _PREVIEWS.get(url.strip()) or preview(url)
            if not p.get("thumb"):
                return False
            out.write_bytes(base64.b64decode(str(p["thumb"]).split(",", 1)[1]))
            return True
        if video:
            d = float(probe(video).get("duration") or 0)
            run(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{min(3.0, d / 3.0):.2f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=480:-2",
                    "-q:v",
                    "4",
                    str(out),
                ]
            )
            return out.is_file()
    except Exception:  # noqa: BLE001
        return False
    return False


class _StallWatch:
    """Progress hook that aborts a transfer when meaningful byte progress stops."""

    def __init__(
        self,
        stall_seconds: float,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.stall_seconds = stall_seconds
        self._clock = clock or time.monotonic
        self._streams: dict[Any, tuple[float, float]] = {}

    def reset(self) -> None:
        self._streams.clear()

    def __call__(self, progress: Mapping[str, Any]) -> None:
        from yt_dlp.utils import DownloadError

        status = progress.get("status")
        key = progress.get("ctx_id")
        if key is None:
            key = progress.get("tmpfilename") or progress.get("filename") or ""
        if status == "finished":
            self._streams.pop(key, None)
            return
        if status != "downloading":
            return
        raw = progress.get("downloaded_bytes")
        downloaded = float(raw) if isinstance(raw, (int, float)) else 0.0
        now = self._clock()
        previous = self._streams.get(key)
        if previous is None:
            self._streams[key] = (downloaded, now)
            return
        last_bytes, last_time = previous
        # Require a useful amount of new data so a trickling connection cannot
        # keep resetting the stall timer one byte at a time.
        if downloaded - last_bytes >= _STALL_MIN_BYTES:
            self._streams[key] = (downloaded, now)
            return
        if now - last_time >= self.stall_seconds:
            raise DownloadError(
                "The download stopped making progress and was cancelled. "
                "Try again, or upload a local copy of the video."
            )


def download_audio(
    url: str,
    job_dir: Path,
    on_progress: Callable[[float], Any] | None = None,
    *,
    start: float | None = None,
    end: float | None = None,
) -> Path:
    """Download audio, optionally restricted to a source-absolute section."""

    def hook(d: Mapping[str, Any]) -> None:
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if on_progress and d.get("status") == "downloading" and total:
            on_progress(float(d.get("downloaded_bytes") or 0) / float(total))

    opts = {
        "format": "ba[ext=m4a]/ba/worst",
        "progress_hooks": [hook],
    }
    if start is not None or end is not None:
        from yt_dlp.utils import download_range_func

        start, end = _section_bounds(start if start is not None else 0.0, end)
        opts.update(
            download_ranges=download_range_func((), [(start, end)]),  # type: ignore
            force_keyframes_at_cuts=True,
            external_downloader_args={
                "ffmpeg_i": ["-rw_timeout", _FFMPEG_READ_TIMEOUT],
                "ffmpeg_o": ["-vn", "-af", "asetpts=PTS-STARTPTS"],
            },
        )
    return _download_stream(
        url,
        job_dir,
        # Interrupted older jobs may still contain a full audio_src download.
        "audio_window" if start is not None else "audio_src",
        opts,
        section=(start, end) if start is not None and end is not None else None,
    )


def _download_stream(
    url: str,
    job_dir: Path,
    stem: str,
    opts: dict[str, Any],
    section: tuple[float, float] | None = None,
    *,
    retry_format: str | None = None,
) -> Path:
    from yt_dlp.utils import DownloadError

    transfer_denied = "unable to download video data: HTTP Error 403"

    def denied(error: Exception) -> bool:
        text = str(error)
        # AVERROR_HTTP_FORBIDDEN is signed on Unix and unsigned on Windows.
        return transfer_denied in text or bool(
            re.search(r"ffmpeg exited with code (?:3436169992|-858797304)\b", text)
        )

    outtmpl = str(job_dir / f"{stem}.%(ext)s")
    watchdog = _StallWatch(DOWNLOAD_STALL_SECONDS)
    hooks = list(opts.get("progress_hooks") or [])
    hooks.append(watchdog)
    opts = {**opts, "progress_hooks": hooks, "outtmpl": outtmpl}
    audio = stem in ("audio_src", "audio_window")
    stage = "audio_download" if audio else "video_download"
    if opts.get("force_keyframes_at_cuts"):
        stage += "_encode"
    identifier = (
        f"{job_dir.parent.name if job_dir.name == 'clips' else job_dir.name}:{stem}"
    )
    try:
        watchdog.reset()
        with (
            _download_slots,
            _stage_timer(stage, identifier, section),
            _youtube_guard(url),
            _ydl(opts, url) as ydl,
        ):
            _do_download(ydl, url, job_dir, stem, opts, section)
    except DownloadError as exc:
        if not denied(exc):
            raise
        # A short probe can succeed even when the full M4A transfer is denied.
        # A different format must never resume the first transfer's partial file.
        stem = "audio_retry" if stem == "audio_src" else f"{stem}_retry"
        retry_opts = {
            **opts,
            "format": retry_format
            or ("ba[ext!=m4a]/ba/worst" if audio else opts["format"]),
            "check_formats": True,
            "continuedl": False,
            "outtmpl": str(job_dir / f"{stem}.%(ext)s"),
        }
        try:
            watchdog.reset()
            with (
                _download_slots,
                _stage_timer(stage + "_retry", identifier, section),
                _youtube_guard(url),
                _ydl(retry_opts, url) as ydl,
            ):
                _do_download(ydl, url, job_dir, stem, retry_opts, section)
        except DownloadError as retry_error:
            if not denied(retry_error):
                raise
            raise DownloadError(
                f"The video provider refused the {'audio' if audio else 'video'} download twice (HTTP 403). "
                "Check that you have access to the video or upload a local copy."
            ) from None
    return _biggest(job_dir, stem)


def download(url: str, job_dir: Path, height: int = 720) -> Path:
    """Download a full video up to height pixels into job_dir and return the downloaded file path."""
    return _download_stream(
        url,
        job_dir,
        "source",
        {
            "format": _video_format(height),
            "merge_output_format": "mp4",
            "external_downloader_args": {
                "ffmpeg_i": ["-rw_timeout", _FFMPEG_READ_TIMEOUT]
            },
        },
        retry_format=_video_retry_format(height),
    )


def download_section(
    url: str,
    out_dir: Path,
    stem: str,
    start: float,
    end: float,
    height: int = 720,
    exact: bool = False,
) -> Path:
    """Download a [start, end] video slice into out_dir as stem.<ext> and return its path."""
    from yt_dlp.utils import download_range_func

    start, end = _section_bounds(start, end)
    out_dir.mkdir(parents=True, exist_ok=True)
    opts: dict[str, Any] = {
        "format": _video_format(height),
        "merge_output_format": "mp4",
        # Some yt-dlp declarations restrict ranges to integers despite float support.
        "download_ranges": cast(Any, download_range_func)((), [(start, end)]),
        "external_downloader_args": {"ffmpeg_i": ["-rw_timeout", _FFMPEG_READ_TIMEOUT]},
    }
    if exact:
        opts["force_keyframes_at_cuts"] = True
    return _download_stream(
        url,
        out_dir,
        stem,
        opts,
        section=(start, end),
        retry_format=_video_retry_format(height),
    )


def _section_bounds(start: float, end: float | None) -> tuple[float, float]:
    if (
        any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            for value in (start, end)
        )
        or start < 0
        or end is None
        or not math.isfinite(end)
        or end <= start
    ):
        raise ValueError("Choose a valid start and end for this part of the video.")
    return start, end


def find_offset(
    full: np.ndarray[Any, np.dtype[Any]],
    part: np.ndarray[Any, np.dtype[Any]],
    expected: float,
    search: float = 20.0,
    origin: int = 0,
) -> float:
    """Return source-absolute alignment; origin is full's first 16 kHz sample."""
    n = min(len(part), 30 * 16000)
    a0 = max(0, int((expected - search) * 16000) - origin)
    b0 = max(0, int((expected + search) * 16000) - origin + n)
    hay = full[a0:b0].astype(np.float32)
    needle = part[:n].astype(np.float32)
    # Fall back to expected when audio is too short, missing from window, or silent.
    if n < 16000 or len(hay) < n or float(np.abs(needle).mean()) < 20:
        return expected
    size = 1 << (len(hay) + n).bit_length()
    corr = np.fft.irfft(
        np.fft.rfft(hay, size) * np.conj(np.fft.rfft(needle, size)), size
    )[: len(hay) - n + 1]
    return float((origin + a0 + int(np.argmax(corr))) / 16000.0)


def probe(path: Path) -> dict[str, Any]:
    """Inspect a media file with ffprobe and return {'width', 'height', 'duration'}."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    data = json.loads(out)
    raw_streams = data.get("streams") if isinstance(data, Mapping) else None
    streams: list[Mapping[str, Any]] = (
        [s for s in raw_streams if isinstance(s, Mapping)]
        if isinstance(raw_streams, list)
        else []
    )
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError("This file has no video track.")
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise RuntimeError(
            "This file has no audio track, so there is nothing to transcribe."
        )
    raw_w = v.get("width")
    raw_h = v.get("height")
    w = int(raw_w) if isinstance(raw_w, (int, float, str)) else 0
    h = int(raw_h) if isinstance(raw_h, (int, float, str)) else 0
    if w * h > 3840 * 2160 or w < 16 or h < 16:
        raise RuntimeError(
            "This video's resolution isn't supported (4K is the largest)."
        )
    side_data = v.get("side_data_list")
    first_side = (
        side_data[0]
        if isinstance(side_data, Sequence)
        and len(side_data) > 0
        and isinstance(side_data[0], Mapping)
        else {}
    )
    rot = str(first_side.get("rotation", "0"))
    if rot.lstrip("-") in ("90", "270"):
        w, h = h, w
    raw_fmt = data.get("format") if isinstance(data, Mapping) else None
    fmt = raw_fmt if isinstance(raw_fmt, Mapping) else {}
    duration = float(fmt.get("duration") or 0.0)
    return {"width": w, "height": h, "duration": duration}


def extract_audio(src: Path, wav: Path, *, reset_timestamps: bool = False) -> None:
    """Extract mono 16 kHz PCM WAV from src, aligned to t=0 and capped by MAX_VIDEO_HOURS."""
    # aresample with first_pts=0 keeps timestamp 0 aligned even if the source audio starts late.
    with _stage_timer("audio_decode", f"{wav.parent.name}:{wav.stem}"):
        run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(src),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-t",
                str(int(config.MAX_VIDEO_HOURS * 3600) + 60),
                "-af",
                ("asetpts=PTS-STARTPTS," if reset_timestamps else "")
                + "aresample=async=1:first_pts=0",
                "-c:a",
                "pcm_s16le",
                str(wav),
            ]
        )


def load_audio(wav: Path) -> np.ndarray[Any, np.dtype[Any]]:
    """Load a 16 kHz int16 WAV file into a NumPy array."""
    data, sr = sf.read(str(wav), dtype="int16")
    if sr != 16000:
        raise ValueError(f"Expected 16000 Hz audio, got {sr} Hz.")
    return np.asarray(data)


LOUDNESS_PIECE = (
    600  # Chunk size in seconds to keep memory usage bounded on long recordings.
)


def loudness_per_second(
    audio: np.ndarray[Any, np.dtype[Any]],
) -> np.ndarray[Any, np.dtype[Any]]:
    """Compute per-second RMS loudness in dB across 16 kHz audio in bounded chunks."""
    n = len(audio) // 16000
    if n == 0:
        return np.zeros(1, dtype=np.float32)
    out = np.empty(n, dtype=np.float32)
    for a in range(0, n, LOUDNESS_PIECE):
        b = min(n, a + LOUDNESS_PIECE)
        x = (
            audio[a * 16000 : b * 16000].reshape(b - a, 16000).astype(np.float32)
            / 32768.0
        )
        out[a:b] = 20 * np.log10(np.sqrt((x**2).mean(axis=1) + 1e-10))
    return out


def latest_channel_video(channel_url: str) -> str:
    target = channel_url.rstrip("/")
    if ("youtube.com/" in target or "youtu.be/" in target) and not target.endswith(
        "/videos"
    ):
        target = f"{target}/videos"
    with _ydl({"extract_flat": True, "playlistend": 1}, target) as ydl:
        data = ydl.extract_info(target, download=False)
        entries = data.get("entries") or []
        if not entries:
            raise ValueError(f"No videos found on channel: {channel_url}")
        first = entries[0]
        video_url = first.get("webpage_url") or first.get("url")
        if not video_url:
            raise ValueError(f"No video URL found on channel: {channel_url}")
        return str(video_url)
