"""Twitch ads, left out of recordings.

Twitch puts its ad breaks into the stream itself, and labels every piece of an ad in the list of pieces it hands out
(the HLS playlist): the piece's title says "Amazon", or a date range of class "twitch-stitched-ad" covers it. ffmpeg
reads that list through this small relay on 127.0.0.1, which hands it on without the ad pieces, numbered as if they
were never there. During an ad the recording simply waits, and carries on when the stream comes back: no ad in the
buffer, in the transcript or in a clip. The same thing the free tool streamlink does with --twitch-disable-ads.

The relay runs next to whichever ffmpeg records (the app here, the recorder service on the server): ensure() before
starting one. Only Twitch's own video hosts are relayed. Nothing here needs an account or costs anything.
"""

from __future__ import annotations

import collections
import datetime as dt
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TypedDict

import httpx

PORT: int = int(os.environ.get("CLIPGRID_SKIP-AD_PORT") or 8791)
HOSTS: tuple[str, ...] = (".ttvnw.net", ".live-video.net", ".twitch.tv")
KEEP: int = 24  # pieces kept per stream (Twitch lists about 6 at a time)
WAIT_FIRST: int = 150  # seconds a first request waits for the stream after an opening ad (most are 30-90 s)
STALE_STREAM_SECONDS: float = 900.0  # streams nobody reads any more
MAX_SEEN_URIS: int = 400


class Segment(TypedDict):
    uri: str
    dur: float
    title: str
    pdt: float | None
    init: str
    lines: list[str]
    ad: bool


KeptEntry = tuple[int, Segment, bool]


class StreamState(TypedDict):
    next: int
    kept: collections.deque[KeptEntry]
    seen: collections.OrderedDict[str, bool]
    gap: bool
    t: float


_lock = threading.Lock()
_streams: dict[str, StreamState] = {}  # upstream list address -> what's been seen of it
_server: ThreadingHTTPServer | None = None
skipped: dict[str, float] = {}


def is_twitch(u: str) -> bool:
    """Return True if u points to a Twitch HLS media playlist."""
    host = (urllib.parse.urlsplit(u).hostname or "").lower()
    return (
        u.startswith("https://")
        and any(host.endswith(h) for h in HOSTS)
        and ".m3u8" in u
    )


def url(u: str) -> str:
    """The address ffmpeg should read: through the relay for a Twitch stream, as it is for anything else."""
    if not is_twitch(u):
        return u
    return f"http://127.0.0.1:{PORT}/hls.m3u8?u={urllib.parse.quote(u, safe='')}"


def _attrs(line: str) -> dict[str, str]:
    """Parse comma-separated HLS tag attributes into a dictionary."""
    raw = line.split(":", 1)[1] if ":" in line else ""
    return {
        key: val.strip('"')
        for key, val in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', raw)
    }


def _when(value: str | None) -> float | None:
    """Convert an ISO-8601 timestamp string to a Unix epoch float, or None if invalid."""
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value).timestamp()
    except (ValueError, AttributeError):
        return None


def _parse_ad_range(attrs: dict[str, str]) -> tuple[float, float] | None:
    """Extract a (start_ts, end_ts) window when a DATERANGE marks a stitched Twitch ad."""
    if attrs.get("CLASS") != "twitch-stitched-ad" and not attrs.get(
        "ID", ""
    ).startswith("stitched-ad"):
        return None
    start = _when(attrs.get("START-DATE"))
    if start is None:
        return None
    try:
        length = float(attrs.get("DURATION") or attrs.get("PLANNED-DURATION") or 0.0)
    except ValueError:
        length = 0.0
    return (start, start + max(length, 0.5))


def _parse_segment(
    uri_line: str,
    cur_lines: list[str],
    base: str,
    init: str,
    ad_windows: list[tuple[float, float]],
) -> Segment:
    """Build a Segment record from buffered tag lines and a media URI line."""
    extinf = next((x for x in cur_lines if x.startswith("#EXTINF")), "#EXTINF:2.0,")
    title = extinf.split(",", 1)[1] if "," in extinf else ""
    try:
        dur = float(extinf.split(":", 1)[1].split(",")[0])
    except ValueError:
        dur = 2.0

    pdt_line = next(
        (x for x in cur_lines if x.startswith("#EXT-X-PROGRAM-DATE-TIME")), None
    )
    pdt = _when(pdt_line.split(":", 1)[1]) if pdt_line and ":" in pdt_line else None

    is_ad = "amazon" in title.lower() or (
        pdt is not None and any(start <= pdt < end for start, end in ad_windows)
    )

    return {
        "uri": urllib.parse.urljoin(base, uri_line),
        "dur": dur,
        "title": title,
        "pdt": pdt,
        "init": init,
        "lines": [x for x in cur_lines if not x.startswith("#EXT-X-DISCONTINUITY")],
        "ad": is_ad,
    }


def parse(text: str, base: str = "") -> tuple[int, bool, list[Segment]]:
    """Return (target_duration, ended, segments) for a media playlist."""
    ad_windows: list[tuple[float, float]] = []
    segs: list[Segment] = []
    cur: list[str] = []
    target = 2
    ended = False
    init = ""  # init: the stretch's setup piece (fMP4)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-DATERANGE"):
            ad_range = _parse_ad_range(_attrs(line))
            if ad_range is not None:
                ad_windows.append(ad_range)
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target = int(float(line.split(":", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("#EXT-X-ENDLIST"):
            ended = True
        elif line.startswith("#EXT-X-MAP"):
            map_uri = _attrs(line).get("URI", "")
            init = (
                f'#EXT-X-MAP:URI="{urllib.parse.urljoin(base, map_uri)}"'
                if map_uri
                else ""
            )
        elif line.startswith(
            ("#EXTINF", "#EXT-X-PROGRAM-DATE-TIME", "#EXT-X-DISCONTINUITY")
        ):
            cur.append(line)
        elif not line.startswith("#"):
            segs.append(_parse_segment(line, cur, base, init, ad_windows))
            cur = []

    return target, ended, segs


def _new_stream_state() -> StreamState:
    """Create initial tracking state for a relayed stream."""
    return {
        "next": 0,
        "kept": collections.deque(maxlen=KEEP),
        "seen": collections.OrderedDict(),
        "gap": False,
        "t": 0.0,
    }


def _render_playlist(target: int, ended: bool, kept: list[KeptEntry]) -> str:
    """Format kept non-ad segments as a contiguous HLS media playlist."""
    out: list[str] = [
        "#EXTM3U",
        "#EXT-X-VERSION:6",
        f"#EXT-X-TARGETDURATION:{max(target, 1)}",
        f"#EXT-X-MEDIA-SEQUENCE:{kept[0][0] if kept else 0}",
    ]
    shown_init: str | None = None
    for _, seg, gap in kept:
        if gap:
            out.append("#EXT-X-DISCONTINUITY")
        if seg["init"] and (
            gap or seg["init"] != shown_init
        ):  # each stretch says how to read its pieces (fMP4)
            out.append(seg["init"])
            shown_init = seg["init"]
        out.extend(seg["lines"])
        out.append(seg["uri"])
    if ended:
        out.append("#EXT-X-ENDLIST")
    return "\n".join(out) + "\n"


def relay(upstream: str, text: str) -> str:
    """The playlist without its ads. Kept pieces are numbered in a row of their own, so ffmpeg never sees a gap in
    the numbers; the first piece after an ad starts a new stretch (a discontinuity).
    """
    target, ended, segs = parse(text, upstream)
    now = time.time()

    with _lock:
        state = _streams.setdefault(upstream, _new_stream_state())
        state["t"] = now

        for seg in segs:
            if seg["uri"] in state["seen"]:
                continue
            state["seen"][seg["uri"]] = True
            while len(state["seen"]) > MAX_SEEN_URIS:
                state["seen"].popitem(last=False)

            if seg["ad"]:
                state["gap"] = True
                skipped[upstream] = skipped.get(upstream, 0.0) + seg["dur"]
                continue

            state["kept"].append((state["next"], seg, state["gap"]))
            state["next"] += 1
            state["gap"] = False

        kept = list(state["kept"])
        stale_keys = [
            key
            for key, val in _streams.items()
            if now - val["t"] > STALE_STREAM_SECONDS
        ]
        for key in stale_keys:
            _streams.pop(key, None)

    return _render_playlist(target, ended, kept)


def _fetch(u: str) -> str:
    """Download a playlist from Twitch."""
    parsed = urllib.parse.urlsplit(u)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in ("http", "https")
        or parsed.username
        or parsed.password
        or parsed.port is not None
        or not any(host.endswith(h) for h in HOSTS)
    ):
        raise ValueError("refused")
    canonical = urllib.parse.urlunsplit(
        (
            parsed.scheme,
            parsed.hostname,
            parsed.path or "",
            parsed.query or "",
            parsed.fragment or "",
        )
    )
    resp = httpx.get(
        canonical,
        timeout=10,
        headers={"User-Agent": "Mozilla/5.0"},
        follow_redirects=False,
    )
    resp.raise_for_status()
    return resp.text


class _Handler(BaseHTTPRequestHandler):
    """HTTP handler serving ad-filtered HLS playlists on localhost."""

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if self.path.startswith("/ping"):
            self._send(200, "clipgrid-skip-ad")
            return

        upstream = (query.get("u") or [""])[0]
        if not self.path.startswith("/hls.m3u8") or not is_twitch(upstream):
            self._send(404, "")
            return

        deadline = time.time() + WAIT_FIRST
        while True:
            try:
                body = relay(upstream, _fetch(upstream))
            except Exception:  # noqa: BLE001 - ffmpeg asks again
                self._send(502, "")
                return

            # a stream that opens with an ad has nothing to hand on yet: wait for it, rather than give ffmpeg an
            # empty list (which it takes as the end)
            if "#EXTINF" in body or "#EXT-X-ENDLIST" in body or time.time() > deadline:
                self._send(200, body, "application/vnd.apple.mpegurl")
                return
            time.sleep(1)

    def _send(self, code: int, body: str, ctype: str = "text/plain") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def prepare(cmd: list[str]) -> list[str]:
    """An ffmpeg command, ready to run here: the relay started if it reads through it; if the relay can't run,
    the command reads Twitch directly again (ads and all, as before).
    """
    prefix = f"http://127.0.0.1:{PORT}/hls.m3u8?u="
    if not any(x.startswith(prefix) for x in cmd) or ensure():
        return cmd
    return [
        urllib.parse.unquote(x[len(prefix) :]) if x.startswith(prefix) else x
        for x in cmd
    ]


def ensure() -> bool:
    """Starts the relay in this process if it isn't running here or next to it already. True when it's there."""
    global _server
    if _server is not None:
        return True

    with _lock:
        if _server is not None:
            return True
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
        except OSError:  # the port is taken: fine if it's another copy of this relay
            try:
                return (
                    httpx.get(f"http://127.0.0.1:{PORT}/ping", timeout=3).text
                    == "clipgrid-skip-ad"
                )
            except Exception:  # noqa: BLE001
                return False

        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True, name="skip-ad").start()
        _server = srv

    return True
