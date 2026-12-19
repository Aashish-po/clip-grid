"""Live now: who is streaming right now, and a small hand-picked list of famous channels.

Two jobs:

* `image()` backs ``/api/discover/img``. The page's Content-Security-Policy only allows images from this
  server, so thumbnails and logos are fetched here from a short list of trusted image hosts. The person's
  address is never handed to Twitch, YouTube, Kick or Content Rewards.
* `top_live()`, `famous()` and `search()` return what the Live now page shows.

Live streams come from Twitch's public browse list and YouTube's public live search. Each platform is
fetched on its own and may fail on its own: one platform being down leaves the other's streams on the page,
and `notes` carries a sentence for each one that is quiet. Only an empty page raises `Unavailable`.

Everything that is the same for every viewer is cached for the whole server through `app/cache.py`, so the
upstreams see one request per cache period, not one per page view. The message on `Unavailable` is written
for creators and is safe to show as-is; exception text is never sent to the page.
"""

from __future__ import annotations

import http.client
import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import httpx

from . import cache, config, creators, ctx, profiles

logger = logging.getLogger(__name__)


class BadImage(ValueError):
    """An address we will not fetch. The proxy answers 404, and does not say why."""


class Unavailable(RuntimeError):
    """The service behind a list is not answering. `str(error)` is safe to show to a person."""


TWITCH_GQL = "https://gql.twitch.tv/gql"
# The same public client id the web player uses; profiles.py already relies on it for live checks.
TWITCH_CLIENT_ID = profiles._TWITCH_WEB
TWITCH_DOWN = "Twitch isn't answering right now. Try again in a minute."

STREAM_QUERY = """
query($o:StreamOptions,$a:Cursor){streams(first:30,after:$a,options:$o){edges{cursor node{
  viewersCount title language game{displayName} previewImageURL(width:440,height:248)
  contentClassificationLabels{id} broadcaster{login displayName profileImageURL(width:70)
  followers{totalCount}}}}}}
""".strip()
USER_QUERY = """
query($l:String!){user(login:$l){login displayName profileImageURL(width:70) followers{totalCount}
  stream{viewersCount title language game{displayName} previewImageURL(width:440,height:248)
  contentClassificationLabels{id}}}}
""".strip()

YOUTUBE_API = "https://www.youtube.com/youtubei/v1/search?prettyPrint=false"
# The public web client the browser itself identifies as. No key and no account are involved.
YOUTUBE_CLIENT = {"clientName": "WEB", "clientVersion": "2.20240101.00.00"}
# YouTube's own "Live" search filter, the one the Filters menu sets. Without it the results are recordings.
YOUTUBE_LIVE_FILTER = "EgJAAQ%3D%3D"
YOUTUBE_DOWN = "YouTube isn't answering right now. Try again in a minute."
# What to ask YouTube for. It has no "browse everything live" list, so each tab searches with the live
# filter and keeps only rows YouTube marks LIVE NOW.
YOUTUBE_TERMS = {"gaming": "gaming", "all": "live now"}
TIKTOK_API = "/api/search/live/full/"
TIKTOK_DOWN = "TikTok isn't answering right now. Try again in a minute."
TIKTOK_TERMS = {"gaming": "gaming", "all": "live"}
BOTH_DOWN = "Twitch and YouTube aren't answering right now. Try again in a minute."
ALL_DOWN = (
    "Twitch, YouTube and TikTok aren't answering right now. Try again in a minute."
)

IMAGE_WIDTHS = (160, 320, 640, 1280)
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
# i.ytimg.com carries YouTube video thumbnails; yt3 hosts are already in profiles.PIC_HOSTS for avatars.
IMG_HOSTS = ("crusercontent.com", "i.ytimg.com")
MAX_IMAGE = profiles.MAX_PIC  # 600 KB: the same ceiling profiles.py uses for avatars
LRU_SIZE = 600  # a campaigns page asks for 30-200 pictures at once

TOP_TTL = 120
FAMOUS_TTL = 600
SEARCH_TTL = 60
MAX_ROWS = 24
MAX_FAMOUS = 20
MAX_LIVE = 4
SEARCH_ROWS = 12
MAX_YOUTUBE = 12  # how many YouTube rows may join a page of Twitch rows
# A YouTube thumbnail bigger than the proxy's 600 KB ceiling is refused, so ask for the medium size.
YOUTUBE_THUMB = "https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

# Twitch's language codes; a language it does not list falls back to English so the page always fills.
LANG_LABELS: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "pt": "Portuguese",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "ru": "Russian",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "hi": "Hindi",
    "ar": "Arabic",
    "tr": "Turkish",
    "pl": "Polish",
    "nl": "Dutch",
    "sv": "Swedish",
    "id": "Indonesian",
    "th": "Thai",
    "vi": "Vietnamese",
    "any": "Any language",
}

# Categories that are not games. Compared in lower case against the category Twitch reports.
NOT_GAMING = frozenset(
    {
        "just chatting",
        "irl",
        "music",
        "asmr",
        "pools, hot tubs & beaches",
        "sports",
        "talk shows & podcasts",
        "art",
        "beauty & makeup",
        "cooking",
        "djs",
        "fitness & health",
        "food & drink",
        "makers & crafting",
        "science & technology",
        "special events",
        "travel & outdoors",
        "poker",
    }
)

GROUPS = {
    "gaming": "Gaming",
    "chatting": "Just chatting",
    "tracked": "Your streamers",
}

# Hand-picked, reviewed when it goes stale. Each name lists the channels worth checking, Twitch first
# because its live check is a single small request; YouTube is the slow one and may lag a refresh behind.
FAMOUS: tuple[dict[str, Any], ...] = (
    {
        "name": "Kai Cenat",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/kaicenat",
        "youtube": "https://www.youtube.com/@KaiCenat",
    },
    {
        "name": "IShowSpeed",
        "group": "gaming",
        "youtube": "https://www.youtube.com/@IShowSpeed",
    },
    {
        "name": "xQc",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/xqc",
        "youtube": "https://www.youtube.com/@xQc",
    },
    {
        "name": "Jynxzi",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/jynxzi",
        "youtube": "https://www.youtube.com/@Jynxzi",
    },
    {
        "name": "Adin Ross",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/adinross",
        "youtube": "https://www.youtube.com/@adinross",
    },
    {
        "name": "HasanAbi",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/hasanabi",
        "youtube": "https://www.youtube.com/@HasanAbi",
    },
    {
        "name": "Ludwig",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/ludwig",
        "youtube": "https://www.youtube.com/@ludwig",
    },
    {
        "name": "Pokimane",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/pokimane",
        "youtube": "https://www.youtube.com/@pokimane",
    },
    {
        "name": "Valkyrae",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/valkyrae",
        "youtube": "https://www.youtube.com/@Valkyrae",
    },
    {
        "name": "Sykkuno",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/sykkuno",
        "youtube": "https://www.youtube.com/@Sykkuno",
    },
    {
        "name": "Disguised Toast",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/disguisedtoast",
        "youtube": "https://www.youtube.com/@DisguisedToast",
    },
    {
        "name": "MoistCr1TiKaL",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/moistcr1tikal",
        "youtube": "https://www.youtube.com/@MoistCr1TiKaL",
    },
    {
        "name": "Ninja",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/ninja",
        "youtube": "https://www.youtube.com/@Ninja",
    },
    {
        "name": "Tarik",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/tarik",
        "youtube": "https://www.youtube.com/@tarik",
    },
    {
        "name": "summit1g",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/summit1g",
        "youtube": "https://www.youtube.com/@summit1g",
    },
    {
        "name": "shroud",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/shroud",
        "youtube": "https://www.youtube.com/@shroud",
    },
    {
        "name": "TimTheTatman",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/timthetatman",
        "youtube": "https://www.youtube.com/@TimTheTatman",
    },
    {
        "name": "Amouranth",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/amouranth",
    },
    {
        "name": "ibai",
        "group": "chatting",
        "twitch": "https://www.twitch.tv/ibai",
        "youtube": "https://www.youtube.com/@Ibai",
    },
    {
        "name": "TheGrefg",
        "group": "gaming",
        "twitch": "https://www.twitch.tv/thegrefg",
        "youtube": "https://www.youtube.com/@TheGrefg",
    },
)

# ------------------------------------------------------------------ images


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of following them. Re-checking the final address afterwards is a fallback,
    not the defence: a redirect to an address we did not choose must never be fetched at all."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


_opener: urllib.request.OpenerDirector | None = None
_opener_lock = threading.Lock()


def _image_opener() -> urllib.request.OpenerDirector:
    global _opener
    if _opener is None:
        with _opener_lock:
            if _opener is None:
                _opener = urllib.request.build_opener(_NoRedirect())
    return _opener


def _host_ok(host: str) -> bool:
    name = (host or "").lower().strip(".")
    return profiles.pic_host_ok(name) or name in IMG_HOSTS


def image_url(url: str, width: int) -> str:
    """The proxy address for an upstream picture, or "" when it is not one we would fetch."""
    url = str(url or "").strip()
    if not url or len(url) > 600:
        return ""
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme != "https"
        or not _host_ok(parsed.hostname or "")
        or port not in (None, 443)
        or parsed.username
        or parsed.password
        or width not in IMAGE_WIDTHS
        or any(ord(ch) < 32 for ch in url)
    ):
        return ""
    return "/api/discover/img?" + urllib.parse.urlencode({"u": url, "w": width})


_lru: dict[tuple[str, int], tuple[float, bytes, str]] = {}
_lru_lock = threading.Lock()


def image(url: str, width: Any) -> tuple[bytes, str]:
    """Fetch one image from a trusted host. Raises BadImage for anything else (the proxy answers 404)."""
    url = str(url or "").strip()
    try:
        w = int(str(width))
    except (TypeError, ValueError) as e:
        raise BadImage("unknown size") from e
    if w not in IMAGE_WIDTHS or len(url) > 600 or any(ord(ch) < 32 for ch in url):
        raise BadImage("refused")
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as e:
        raise BadImage("refused") from e
    if (
        parsed.scheme != "https"
        or not _host_ok(parsed.hostname or "")
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        raise BadImage("refused")

    key = (url, w)
    with _lru_lock:
        got = _lru.pop(key, None)
        if got is not None and got[0] > time.time():
            _lru[key] = got
            return got[1], got[2]

    data, ctype = _fetch_image(url)
    with _lru_lock:
        ttl = 240 if "previews-" in urlparse(url).path else 3600
        _lru[key] = (time.time() + ttl, data, ctype)
        while len(_lru) > LRU_SIZE:
            _lru.pop(next(iter(_lru)))
    return data, ctype


def _fetch_image(url: str) -> tuple[bytes, str]:
    parsed = urlparse(url)
    port = parsed.port
    if (
        parsed.scheme != "https"
        or not _host_ok(parsed.hostname or "")
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or any(ord(ch) < 32 for ch in url)
    ):
        raise BadImage("refused")
    netloc = parsed.hostname or ""
    if port is not None:
        netloc += f":{port}"
    canonical = urllib.parse.urlunparse(
        (
            parsed.scheme,
            netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )
    req = urllib.request.Request(
        canonical, headers={**profiles.UA, "Accept": "image/*"}
    )
    try:
        with _image_opener().open(req, timeout=8) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                raise BadImage("refused")
            ctype = (
                (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            )
            if ctype not in IMAGE_TYPES:
                raise BadImage("not an image")
            declared = resp.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > MAX_IMAGE:
                raise BadImage("too big")
            data = resp.read(MAX_IMAGE + 1)
    except BadImage:
        raise
    except urllib.error.HTTPError as e:
        # 30x included: the opener refuses to follow them, and so does this.
        raise BadImage("refused") from e
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise BadImage("refused") from e
    if not data or len(data) > MAX_IMAGE:
        raise BadImage("too big")
    return data, ctype


# ------------------------------------------------------------------ twitch


def _fixture_text(name: str, down: str = TWITCH_DOWN) -> str | None:
    """When CLIPGRID_FIXTURES is set, read the upstream from that folder instead of the internet.

    Used by the test suite and by an offline demo. A missing file is a failed upstream, not a network call,
    so an offline machine never waits on a socket it cannot reach.
    """
    folder = config.FIXTURES
    if folder is None:
        return None
    path = Path(folder) / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise Unavailable(down) from e


def _post_json(query: str, variables: dict[str, Any]) -> Mapping[str, Any]:
    fixture = _fixture_text("twitch.json")
    if fixture is not None:
        try:
            payload = json.loads(fixture)
        except ValueError as e:
            raise Unavailable(TWITCH_DOWN) from e
        return (
            cast("Mapping[str, Any]", payload) if isinstance(payload, Mapping) else {}
        )
    try:
        resp = httpx.post(
            TWITCH_GQL,
            json={"query": query, "variables": variables},
            headers={"Client-ID": TWITCH_CLIENT_ID, **profiles.UA},
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise Unavailable(TWITCH_DOWN) from e
    return cast("Mapping[str, Any]", payload) if isinstance(payload, Mapping) else {}


def _page(
    options: dict[str, Any], cursor: str | None
) -> tuple[list[Mapping[str, Any]], str]:
    """One page of Twitch's browse list.

    Twitch answers 200 with an `errors` array for a request it will not serve, so the body is what decides,
    not the status code. A page that carries rows is used even when an error sits beside it: a partial
    answer is better than an empty page, and `_stream_row` judges every row on its own anyway.
    """
    payload = _post_json(STREAM_QUERY, {"o": options, "a": cursor})
    data = payload.get("data")
    streams = (data if isinstance(data, Mapping) else {}).get("streams")
    edges = (streams if isinstance(streams, Mapping) else {}).get("edges")
    nodes = (
        [
            edge["node"]
            for edge in edges
            if isinstance(edge, Mapping) and isinstance(edge.get("node"), Mapping)
        ]
        if isinstance(edges, list)
        else []
    )
    if not nodes:
        # No usable rows: an `errors` body, a null `streams`, or genuinely nobody live.
        raise Unavailable(TWITCH_DOWN)
    last = edges[-1] if isinstance(edges, list) and edges else None
    next_cursor = str(last.get("cursor") or "") if isinstance(last, Mapping) else ""
    return nodes, next_cursor


def _options(lang: str, gaming: bool) -> dict[str, Any]:
    options: dict[str, Any] = {"sort": "VIEWER_COUNT"}
    if lang != "any":
        options["languages"] = [lang.upper()]
    return options


def _language(lang: str) -> str:
    value = str(lang or "").strip().lower()
    return value if value in LANG_LABELS else "en"


def _kind(kind: str) -> str:
    return "gaming" if str(kind or "").strip().lower() == "gaming" else "all"


def _is_game(game: str) -> bool:
    name = " ".join(str(game or "").split()).lower()
    return bool(name) and name not in NOT_GAMING


def _number(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = float(value)
        return max(0, int(number)) if math.isfinite(number) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def _stream_row(node: Mapping[str, Any]) -> dict[str, Any] | None:
    broadcaster = node.get("broadcaster")
    b = broadcaster if isinstance(broadcaster, Mapping) else {}
    login = str(b.get("login") or "").strip().lower()
    if not re.fullmatch(r"\w{2,40}", login):
        return None
    game = node.get("game")
    labels = node.get("contentClassificationLabels")
    followers = b.get("followers")
    followers_total = (
        _number(followers.get("totalCount")) if isinstance(followers, Mapping) else 0
    )
    return {
        "key": "twitch:" + login,
        "name": str(b.get("displayName") or login)[:80],
        "platform": "twitch",
        "channels": {"twitch": "https://twitch.tv/" + login},
        "viewers": _number(node.get("viewersCount")),
        "title": " ".join(str(node.get("title") or "").split())[:160],
        "game": " ".join(
            str(
                (game if isinstance(game, Mapping) else {}).get("displayName") or ""
            ).split()
        )[:60],
        "lang": str(node.get("language") or "").strip().lower()[:8],
        "thumb": image_url(str(node.get("previewImageURL") or ""), 640),
        "pic": image_url(str(b.get("profileImageURL") or ""), 160),
        "followers": followers_total,
        # Twitch shows a click-through and never autoplays a stream with a content label.
        "gated": bool(labels if isinstance(labels, list) else []),
    }


_known: dict[str, dict[str, Any]] = {}
_known_lock = threading.Lock()
KNOWN_KEEP = 800


def _remember(rows: Sequence[dict[str, Any]]) -> None:
    with _known_lock:
        for row in rows:
            _known[row["key"]] = row
        while len(_known) > KNOWN_KEEP:
            _known.pop(next(iter(_known)))


def _known_rows() -> list[dict[str, Any]]:
    with _known_lock:
        return [dict(r) for r in _known.values()]


def _twitch_rows(lang: str, gaming: bool) -> list[dict[str, Any]]:
    options = _options(lang, gaming)
    nodes, cursor = _page(options, None)
    if gaming and cursor:
        # One extra page, purely to refill the list after non-game categories are removed. Paging never
        # filters by category: every row is judged by its own `game` below.
        #
        # Twitch rejects some cursors outright (it answers 200 with "failed integrity check"). That must
        # not throw away the first page, which is the page people actually see.
        try:
            more, _ = _page(options, cursor)
        except Unavailable:
            more = []
        nodes += more
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    for node in nodes:
        row = _stream_row(node)
        if row is None or row["key"] in seen:
            continue
        seen.add(row["key"])
        kept.append(row)
    _remember(kept)  # also the non-games: search should find them
    rows = kept if not gaming else [r for r in kept if _is_game(r["game"])]
    return rows[:MAX_ROWS]


def _entry_channels(entry: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Only canonical platform channels may enter live lookups, including older creator records.

    In particular, a saved `youtube` field is not permission to fetch an arbitrary URL with /live added.
    """
    out: list[tuple[str, str]] = []
    for platform, key in (
        ("Twitch", "twitch"),
        ("YouTube", "youtube"),
        ("Kick", "kick"),
    ):
        url = str(entry.get(key) or "").strip()
        if not url or len(url) > 300 or any(ord(ch) < 32 for ch in url):
            continue
        try:
            parsed = urlparse(url if "://" in url else "https://" + url)
            if (
                parsed.scheme not in ("http", "https")
                or parsed.username
                or parsed.password
                or parsed.port not in (None, 80, 443)
            ):
                continue
        except ValueError:
            continue
        host = (parsed.hostname or "").lower()
        path = parsed.path.rstrip("/")
        if key == "youtube" and host in (
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
        ):
            path = re.sub(r"/(live|videos|streams|featured)$", "", path)
            if re.fullmatch(r"/(?:@[\w.-]+|(?:channel|c|user)/[\w.-]+)", path):
                out.append((platform, "https://www.youtube.com" + path))
        elif key == "twitch" and host in ("twitch.tv", "www.twitch.tv"):
            if re.fullmatch(r"/[a-zA-Z0-9_]{2,40}", path):
                out.append((platform, "https://www.twitch.tv" + path.lower()))
        elif (
            key == "kick"
            and host in ("kick.com", "www.kick.com")
            and re.fullmatch(r"/[a-zA-Z0-9_-]{2,40}", path)
        ):
            out.append((platform, "https://kick.com" + path.lower()))
    return out


# ------------------------------------------------------------------ youtube


def _youtube_search(term: str, lang: str) -> Mapping[str, Any]:
    """Ask YouTube's own web search for channels that are live right now.

    This is the public endpoint the youtube.com search page itself calls, with the same "Live" filter the
    Filters menu sets. No API key, no account and no quota are involved, so Live now works out of the box.
    """
    fixture = _fixture_text("youtube.json", YOUTUBE_DOWN)
    if fixture is not None:
        try:
            payload = json.loads(fixture)
        except ValueError as e:
            raise Unavailable(YOUTUBE_DOWN) from e
        return (
            cast("Mapping[str, Any]", payload) if isinstance(payload, Mapping) else {}
        )

    body = {
        "context": {
            "client": {
                **YOUTUBE_CLIENT,
                # YouTube reads the interface language, not a stream-language filter. Rows are checked
                # against the chosen language again below.
                "hl": "en" if lang == "any" else lang,
                "gl": "US",
            }
        },
        "query": term,
        "params": YOUTUBE_LIVE_FILTER,
    }
    try:
        resp = httpx.post(
            YOUTUBE_API,
            json=body,
            headers={**profiles.UA, "Content-Type": "application/json"},
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise Unavailable(YOUTUBE_DOWN) from e
    return cast("Mapping[str, Any]", payload) if isinstance(payload, Mapping) else {}


def _renderers(node: Any, out: list[Mapping[str, Any]], depth: int = 0) -> None:
    """Collect every videoRenderer in a YouTube search response.

    YouTube nests results differently depending on what it decides to show, so the shape is walked rather
    than assumed. Depth and count are bounded: the response is untrusted input.
    """
    if depth > 24 or len(out) >= 120:
        return
    if isinstance(node, Mapping):
        found = node.get("videoRenderer")
        if isinstance(found, Mapping):
            out.append(found)
        for value in node.values():
            _renderers(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _renderers(value, out, depth + 1)


def _runs(value: Any) -> str:
    """Flatten YouTube's {"runs": [{"text": ...}]} and {"simpleText": ...} shapes into plain text."""
    if not isinstance(value, Mapping):
        return ""
    simple = value.get("simpleText")
    if isinstance(simple, str):
        return " ".join(simple.split())
    runs = value.get("runs")
    if not isinstance(runs, list):
        return ""
    parts = [
        str(run.get("text") or "")
        for run in runs
        if isinstance(run, Mapping) and isinstance(run.get("text"), str)
    ]
    return " ".join("".join(parts).split())


def _is_live_badge(renderer: Mapping[str, Any]) -> bool:
    """True only when YouTube itself marks the row LIVE NOW. A title saying "LIVE" is not evidence."""
    badges = renderer.get("badges")
    for badge in badges if isinstance(badges, list) else []:
        meta = (
            badge.get("metadataBadgeRenderer") if isinstance(badge, Mapping) else None
        )
        style = (
            str((meta or {}).get("style") or "") if isinstance(meta, Mapping) else ""
        )
        if style == "BADGE_STYLE_TYPE_LIVE_NOW":
            return True
    thumb = renderer.get("thumbnailOverlays")
    for overlay in thumb if isinstance(thumb, list) else []:
        status = (
            overlay.get("thumbnailOverlayTimeStatusRenderer")
            if isinstance(overlay, Mapping)
            else None
        )
        if isinstance(status, Mapping) and str(status.get("style") or "") == "LIVE":
            return True
    return False


def _watching(renderer: Mapping[str, Any]) -> int:
    """The concurrent viewer count. "1,169 watching" and "1.2K watching" both become a number."""
    for field in ("viewCountText", "shortViewCountText"):
        text = _runs(renderer.get(field))
        if not text or "watch" not in text.lower():
            continue
        match = re.search(r"([\d.,]+)\s*([KMB])?", text, re.IGNORECASE)
        if not match:
            continue
        digits = match.group(1).replace(",", "")
        try:
            number = float(digits)
        except ValueError:
            continue
        scale = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(
            (match.group(2) or "").lower(), 1
        )
        return _number(number * scale)
    return 0


def _youtube_channel(renderer: Mapping[str, Any]) -> str:
    """The canonical channel address, taken from YouTube's own navigation target.

    Only a /@handle or /channel/ID path is accepted, so a row cannot point the page somewhere else.
    """
    for field in ("ownerText", "longBylineText", "shortBylineText"):
        value = renderer.get(field)
        runs = value.get("runs") if isinstance(value, Mapping) else None
        for run in runs if isinstance(runs, list) else []:
            endpoint = (
                run.get("navigationEndpoint") if isinstance(run, Mapping) else None
            )
            browse = (
                endpoint.get("browseEndpoint")
                if isinstance(endpoint, Mapping)
                else None
            )
            if not isinstance(browse, Mapping):
                continue
            base = str(browse.get("canonicalBaseUrl") or "")
            if re.fullmatch(r"/@[\w.-]{1,80}", base):
                return "https://www.youtube.com" + base
            cid = str(browse.get("browseId") or "")
            if re.fullmatch(r"UC[\w-]{20,24}", cid):
                return "https://www.youtube.com/channel/" + cid
    return ""


def _youtube_row(renderer: Mapping[str, Any], lang: str) -> dict[str, Any] | None:
    """One Live now card from a YouTube search result, or None when the row is not a usable live stream."""
    if not _is_live_badge(renderer):
        return None
    vid = str(renderer.get("videoId") or "")
    # A YouTube video id is exactly 11 characters of this alphabet; anything else is not addressable.
    if not re.fullmatch(r"[\w-]{11}", vid):
        return None
    channel = _youtube_channel(renderer)
    if not channel:
        return None
    name = _runs(renderer.get("ownerText")) or _runs(renderer.get("longBylineText"))
    if not name:
        return None
    return {
        "key": "youtube:" + vid,
        "name": name[:80],
        "platform": "youtube",
        "channels": {"youtube": channel},
        "viewers": _watching(renderer),
        "title": _runs(renderer.get("title"))[:160],
        # YouTube search does not report a category. Left empty rather than guessed from the title.
        "game": "",
        "lang": ("en" if lang == "any" else lang)[:8],
        "thumb": image_url(YOUTUBE_THUMB.format(vid=vid), 640),
        "pic": "",
        "followers": 0,
        # YouTube embeds start muted and carry no content labels here, so no click-through is required.
        "gated": False,
    }


def _youtube_rows(lang: str, gaming: bool) -> list[dict[str, Any]]:
    term = YOUTUBE_TERMS["gaming" if gaming else "all"]
    payload = _youtube_search(term, lang)
    found: list[Mapping[str, Any]] = []
    _renderers(payload, found)
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    for renderer in found:
        row = _youtube_row(renderer, lang)
        if row is None or row["key"] in seen:
            continue
        seen.add(row["key"])
        kept.append(row)
    if not kept:
        raise Unavailable(YOUTUBE_DOWN)
    _remember(kept)  # search should find these too
    kept.sort(key=lambda row: row["viewers"], reverse=True)
    return kept[:MAX_YOUTUBE]


# ------------------------------------------------------------------ tiktok

MAX_TIKTOK = 8


def _tt_url(value: Any) -> str:
    """An https address from TikTok's payload, or "" when it is not one we can hand to a player."""
    url = str(value or "").strip()
    if not url or len(url) > 1500:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        return ""
    return url


def _tt_hls(raw: Mapping[str, Any]) -> str:
    """The room's HLS address, preferring the highest quality TikTok publishes."""
    stream = raw.get("stream_url")
    stream = stream if isinstance(stream, Mapping) else {}
    sdk = stream.get("live_core_sdk_data")
    pull = (sdk if isinstance(sdk, Mapping) else {}).get("pull_data")
    stream_data = (pull if isinstance(pull, Mapping) else {}).get("stream_data")
    if isinstance(stream_data, str):
        try:
            parsed = json.loads(stream_data)
        except ValueError:
            parsed = {}
        data = (parsed if isinstance(parsed, Mapping) else {}).get("data")
        data = data if isinstance(data, Mapping) else {}
        for quality in ("origin", "uhd", "hd", "sd", "ld"):
            main = (data.get(quality) or {}).get("main")
            hls = _tt_url((main if isinstance(main, Mapping) else {}).get("hls"))
            if hls:
                return hls
    return _tt_url(stream.get("hls_pull_url"))


def _tt_row(item: Mapping[str, Any], lang: str) -> dict[str, Any] | None:
    """One Live now card from a TikTok live search result, or None when it is not usable."""
    info = item.get("live_info")
    info = info if isinstance(info, Mapping) else {}
    raw_data = info.get("raw_data")
    if isinstance(raw_data, str):
        try:
            raw = json.loads(raw_data)
        except ValueError:
            return None
    else:
        raw = raw_data
    raw = raw if isinstance(raw, Mapping) else {}
    room = str(raw.get("id_str") or raw.get("id") or "")
    if not room.isdigit() or not 5 <= len(room) <= 25:
        return None
    if _number(raw.get("status")) != 2:
        return None
    owner = raw.get("owner")
    owner = owner if isinstance(owner, Mapping) else {}
    handle = str(owner.get("display_id") or owner.get("unique_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.]{1,50}", handle):
        return None
    tags = raw.get("game_tag")
    game = ""
    if isinstance(tags, list):
        first = tags[0] if tags else None
        game = str((first if isinstance(first, Mapping) else {}).get("show_name") or "")
    category = raw.get("hashtag")
    if not game and isinstance(category, Mapping):
        game = str(category.get("title") or "")
    cover = raw.get("cover")
    covers = (cover if isinstance(cover, Mapping) else {}).get("url_list")
    thumb = _tt_url(covers[0]) if isinstance(covers, list) and covers else ""
    avatar = owner.get("avatar_thumb")
    avatars = (avatar if isinstance(avatar, Mapping) else {}).get("url_list")
    pic = _tt_url(avatars[0]) if isinstance(avatars, list) and avatars else ""
    follow = owner.get("follow_info")
    followers = _number(
        (follow if isinstance(follow, Mapping) else {}).get("follower_count")
    )
    return {
        "key": "tiktok:" + room,
        "name": (" ".join(str(owner.get("nickname") or handle).split())[:80] or handle),
        "platform": "tiktok",
        "channels": {"tiktok": f"https://www.tiktok.com/@{handle}/live"},
        "viewers": _number(raw.get("user_count")),
        "title": " ".join(str(raw.get("title") or "").split())[:160],
        "game": " ".join(game.split())[:60],
        "lang": ("en" if lang == "any" else lang)[:8],
        "thumb": image_url(thumb, 640),
        "pic": image_url(pic, 160),
        "followers": followers,
        "gated": bool(raw.get("age_restricted")),
        "hls": _tt_hls(raw),
    }


def _tiktok_list(term: str, lang: str) -> list[dict[str, Any]]:
    """TikTok's own live search, the public JSON the live page calls from a logged-out browser."""
    fixture = _fixture_text("tiktok.json", TIKTOK_DOWN)
    if fixture is not None:
        try:
            payload: Mapping[str, Any] = json.loads(fixture)
        except ValueError as e:
            raise Unavailable(TIKTOK_DOWN) from e
    else:
        params = {
            "aid": "1988",
            "app_name": "tiktok_web",
            "device_platform": "web_pc",
            "app_language": "en-US",
            "browser_language": "en-US",
            "browser_name": "Mozilla",
            "browser_online": "true",
            "browser_platform": "Win32",
            "browser_version": profiles.UA["User-Agent"].split("Mozilla/", 1)[-1],
            "channel": "tiktok_web",
            "cookie_enabled": "true",
            "focus_state": "true",
            "history_len": "2",
            "is_fullscreen": "false",
            "is_page_visible": "true",
            "os": "windows",
            "region": "US",
            "screen_height": "1080",
            "screen_width": "1920",
            "tz_name": "UTC",
            "user_is_login": "false",
            "keyword": term,
            "count": "30",
            "offset": "0",
        }
        payload = profiles.tiktok_json(TIKTOK_API, params)
    data = payload.get("data")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in data if isinstance(data, list) else []:
        row = _tt_row(item, lang) if isinstance(item, Mapping) else None
        if row is None or row["key"] in seen:
            continue
        seen.add(row["key"])
        rows.append(row)
    if not rows:
        raise Unavailable(TIKTOK_DOWN)
    _remember(rows)  # search should find these too
    rows.sort(key=lambda row: row["viewers"], reverse=True)
    return rows[:MAX_TIKTOK]


def _tiktok_rows(lang: str, gaming: bool) -> list[dict[str, Any]]:
    return _tiktok_list(TIKTOK_TERMS["gaming" if gaming else "all"], lang)


def _kick_rows(lang: str) -> list[dict[str, Any]]:
    """Kick has no public browse list. Show the Kick channels this person already tracks, which are the
    ones they can actually clip."""
    try:
        mine = creators.all_creators()
    except ctx.NoUser:
        return []
    picks: list[tuple[Mapping[str, Any], str]] = []
    for c in mine:
        if len(picks) >= 4:
            break
        channels = c.get("channels")
        urls = channels if isinstance(channels, Mapping) else {}
        url = str(urls.get("kick") or c.get("channel") or "")
        valid = _entry_channels({"kick": url})
        if valid:
            picks.append((c, valid[0][1]))
    if not picks:
        return []

    states = _famous_live(
        [{"name": creator.get("name"), "kick": url} for creator, url in picks]
    )
    rows: list[dict[str, Any]] = []
    for i, (creator, url) in enumerate(picks):
        state = states.get(i, ("Kick", {}))[1]
        if not state.get("live"):
            continue
        slug = urlparse(url).path.strip("/").split("/")[0]
        if not re.fullmatch(r"[\w\-]{2,40}", slug):
            continue
        creator_lang = str(creator.get("lang") or "en").lower()
        if lang != "any" and creator_lang != lang:
            continue
        rows.append(
            {
                "key": "kick:" + slug.lower(),
                "name": str(creator.get("name") or slug)[:80],
                "platform": "kick",
                "channels": {"kick": "https://kick.com/" + slug.lower()},
                "viewers": _number(state.get("viewers")),
                "title": " ".join(str(state.get("title") or "").split())[:160],
                "game": str(creator.get("game") or "")[:60],
                "lang": creator_lang[:8],
                "thumb": "",
                "pic": "",
                "followers": 0,
                "gated": False,
            }
        )
    return rows


def _platform_rows(
    label: str, key: str, make: Callable[[], list[dict[str, Any]]], notes: list[str]
) -> list[dict[str, Any]]:
    """One platform's cached rows. A platform that is not answering adds a note and no rows.

    Each platform is cached under its own key, so a quiet YouTube never evicts working Twitch rows and the
    page keeps filling from whatever is up.
    """
    try:
        return [dict(row) for row in cache.shared(key, TOP_TTL, make)]
    except Unavailable:
        notes.append(label)
        return []
    except Exception:  # noqa: BLE001 - an upstream shape we did not expect must not take the page down
        notes.append(label)
        return []


def top_live(lang: str = "en", kind: str = "all") -> dict[str, Any]:
    """Live channels from Twitch, YouTube and TikTok, plus the person's own live Kick channels.

    Each platform is fetched separately. One being down leaves the others' streams on the page, with
    a sentence in `notes` about the quiet one; only all being down raises.
    """
    lang, kind = _language(lang), _kind(kind)
    gaming = kind == "gaming"
    notes: list[str] = []
    # Shared between everyone: each upstream is asked once per cache period, never once per viewer.
    twitch = _platform_rows(
        TWITCH_DOWN, f"top:{lang}:{kind}", lambda: _twitch_rows(lang, gaming), notes
    )
    youtube = _platform_rows(
        YOUTUBE_DOWN, f"yt:{lang}:{kind}", lambda: _youtube_rows(lang, gaming), notes
    )
    tiktok = _platform_rows(
        TIKTOK_DOWN, f"tt:{lang}:{kind}", lambda: _tiktok_rows(lang, gaming), notes
    )
    if not (twitch or youtube or tiktok):
        raise Unavailable(
            ALL_DOWN if len(notes) > 1 else (notes[0] if notes else TWITCH_DOWN)
        )

    kick = _kick_rows(lang)
    if gaming:
        kick = [r for r in kick if _is_game(r["game"])]
    # Interleave so the page is not a block of Twitch followed by a block of YouTube, then TikTok.
    streams = _mixed(twitch, youtube) + tiktok + kick
    return {
        "streams": streams[: MAX_ROWS + MAX_YOUTUBE],
        "langs": LANG_LABELS,
        "notes": notes,
    }


def _mixed(
    twitch: list[dict[str, Any]], youtube: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Twitch-led order with YouTube rows worked in, so both platforms are visible without scrolling."""
    if not youtube:
        return twitch
    if not twitch:
        return youtube
    every = max(2, round(len(twitch) / len(youtube)) or 2)
    out: list[dict[str, Any]] = []
    pending = list(youtube)
    for index, row in enumerate(twitch, start=1):
        out.append(row)
        if pending and index % every == 0:
            out.append(pending.pop(0))
    out.extend(pending)
    return out


# ------------------------------------------------------------------ famous

# Reuse bounded workers. A slow YouTube lookup must not spawn a fresh pool on every refresh.
_live_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="discover")
_live_slots = threading.BoundedSemaphore(48)


def _live_done(_future: Future[dict[str, Any]]) -> None:
    _live_slots.release()


def _famous_live(
    picked: Sequence[Mapping[str, Any]],
) -> dict[int, tuple[str, dict[str, Any]]]:
    """The first live channel for each famous entry, looked up in parallel with one shared deadline."""
    if config.FIXTURES is not None:
        fixture = _fixture_text("famous.json")
        try:
            data = json.loads(fixture or "{}")
        except ValueError as e:
            raise Unavailable(TWITCH_DOWN) from e
        if not isinstance(data, Mapping):
            raise Unavailable(TWITCH_DOWN)
        out: dict[int, tuple[str, dict[str, Any]]] = {}
        for i, entry in enumerate(picked):
            state = data.get(str(entry.get("name") or ""))
            if not isinstance(state, Mapping):
                continue
            for platform, _url in _entry_channels(entry):
                value = state.get(platform.lower())
                if isinstance(value, Mapping) and value.get("live"):
                    out[i] = (platform, dict(value))
                    break
        return out

    jobs: list[tuple[int, str, Future[dict[str, Any]]]] = []
    lived: dict[int, tuple[str, dict[str, Any]]] = {}
    try:
        for i, entry in enumerate(picked):
            for platform, url in _entry_channels(entry):
                if not _live_slots.acquire(blocking=False):
                    continue
                try:
                    future = _live_pool.submit(profiles.live_shared, platform, url)
                except RuntimeError:
                    _live_slots.release()
                    continue
                future.add_done_callback(_live_done)
                jobs.append((i, platform, future))
        deadline = time.monotonic() + 6
        pending = {f for _, _, f in jobs}
        while pending:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            done, pending = wait(pending, timeout=left, return_when=FIRST_COMPLETED)
            for i, platform, future in jobs:
                if future in done and i not in lived:
                    try:
                        state = future.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "Skipping item during discovery due to error: %s", exc
                        )
                        continue
                    if state is not None and state.get("live"):
                        lived[i] = (platform, state)
    finally:
        for _i, _platform, future in jobs:
            future.cancel()  # discard queued work after the response's deadline
    return lived


def _famous_row(
    entry: Mapping[str, Any], live: tuple[str, dict[str, Any]] | None
) -> dict[str, Any]:
    channels = {p.lower(): url for p, url in _entry_channels(entry)}
    primary = "youtube" if "youtube" in channels else next(iter(channels), "")
    handle = ""
    if primary:
        handle = urlparse(channels[primary]).path.strip("/").split("/")[0]
    live_row: dict[str, Any] | None = None
    if live is not None:
        platform, state = live
        embed = str(state.get("embed") or "")
        thumb = ""
        if platform == "Twitch" and embed:
            thumb = image_url(
                f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{embed}-440x248.jpg",
                640,
            )
        with _known_lock:
            known = (
                _known.get("twitch:" + embed.lower()) if platform == "Twitch" else None
            )
        live_row = {
            "platform": platform.lower(),
            "viewers": _number(state.get("viewers")),
            "embed": embed,
            "thumb": thumb,
            # Profile lookups do not report Twitch content labels. Require a click unless a discovery
            # stream response explicitly established that the channel can autoplay.
            "gated": bool(known.get("gated"))
            if known is not None
            else platform == "Twitch",
        }
    return {
        "key": f"{primary}:{handle or str(entry.get('name') or '').lower()}",
        "name": str(entry.get("name") or "")[:80],
        "channels": channels,
        "cover": (live_row or {}).get("thumb", ""),
        "pic": "",
        "live": live_row,
        "followers": 0,
        "group": str(entry.get("group") or "gaming"),
    }


def _tracked_entries() -> list[dict[str, Any]]:
    try:
        mine = creators.all_creators()
    except ctx.NoUser:
        return []
    entries: list[dict[str, Any]] = []
    handles = 0
    for creator in mine:
        if handles >= 40:
            break
        channels = creator.get("channels")
        urls = channels if isinstance(channels, Mapping) else {}
        entry: dict[str, Any] = {
            "name": str(creator.get("name") or creator.get("id") or "Streamer")[:80],
            "group": "tracked",
        }
        for platform in ("twitch", "youtube", "kick"):
            url = str(urls.get(platform) or "").strip()
            if url and handles < 40:
                entry[platform] = url
                handles += 1
        channel = str(creator.get("channel") or "").strip()
        if channel and not any(entry.get(p) for p in ("twitch", "youtube", "kick")):
            platform = creators.platform_key(channel)
            if platform:
                entry[platform] = channel
                handles += 1
        if any(entry.get(p) for p in ("twitch", "youtube", "kick")):
            entries.append(entry)
    return entries


def _famous() -> dict[str, Any]:
    picked = FAMOUS[:MAX_FAMOUS]
    lived = _famous_live(picked)
    lived = {
        i: lived[i] for i in range(len(picked)) if i in lived
    }  # preserve editorial order before the page applies the four-live limit
    lived = dict(list(lived.items())[:MAX_LIVE])
    streamers = [_famous_row(entry, lived.get(i)) for i, entry in enumerate(picked)]
    return {"streamers": streamers, "groups": GROUPS, "max_live": MAX_LIVE}


def famous() -> dict[str, Any]:
    """The curated list is shared; each person's tracked streamers are added without entering the shared cache."""
    curated = cache.shared("famous:v1", FAMOUS_TTL, _famous)
    tracked = _tracked_entries()
    live = _famous_live(tracked)
    streamers = [_famous_row(entry, live.get(i)) for i, entry in enumerate(tracked)]
    seen = {str(row["key"]) for row in streamers}
    streamers.extend(row for row in curated["streamers"] if str(row["key"]) not in seen)
    return {
        "streamers": streamers,
        "groups": GROUPS,
        "max_live": MAX_LIVE,
    }


# ------------------------------------------------------------------ search


def _twitch_user(login: str) -> dict[str, Any] | None:
    fixture = _fixture_text("twitch.json")
    if fixture is not None:
        try:
            payload = json.loads(fixture)
        except ValueError as e:
            raise Unavailable(TWITCH_DOWN) from e
        data = payload.get("data") if isinstance(payload, Mapping) else None
        streams = data.get("streams") if isinstance(data, Mapping) else None
        edges = streams.get("edges") if isinstance(streams, Mapping) else []
        for edge in edges if isinstance(edges, list) else []:
            node = edge.get("node") if isinstance(edge, Mapping) else None
            broadcaster = node.get("broadcaster") if isinstance(node, Mapping) else None
            if (
                isinstance(broadcaster, Mapping)
                and str(broadcaster.get("login") or "").lower() == login
            ):
                return _stream_row(cast("Mapping[str, Any]", node))
        return None

    payload = _post_json(USER_QUERY, {"l": login})
    data = payload.get("data")
    user = (data if isinstance(data, Mapping) else {}).get("user")
    if not isinstance(user, Mapping):
        return None
    stream = user.get("stream") if isinstance(user.get("stream"), Mapping) else {}
    node = {
        "viewersCount": (stream or {}).get("viewersCount"),
        "title": (stream or {}).get("title") or "",
        "language": (stream or {}).get("language") or "",
        "game": (stream or {}).get("game") or {},
        "previewImageURL": (stream or {}).get("previewImageURL") or "",
        "contentClassificationLabels": (stream or {}).get("contentClassificationLabels")
        or [],
        "broadcaster": {
            "login": user.get("login"),
            "displayName": user.get("displayName"),
            "profileImageURL": user.get("profileImageURL"),
            "followers": user.get("followers"),
        },
    }
    return _stream_row(node)


def _search(q: str) -> dict[str, Any]:
    needle = q.lower()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in _known_rows():
        if row["key"] in seen:
            continue
        haystack = " ".join((row["name"], row["game"], row["title"])).lower()
        if needle in haystack:
            rows.append(row)
            seen.add(row["key"])
    for entry in FAMOUS:
        name = str(entry.get("name") or "")
        if needle in name.lower() and not any(r["name"] == name for r in rows):
            rows.append(_famous_row(entry, None))
            seen.add(f"famous:{name}")

    slug = q.strip().lstrip("@").lower()
    if re.fullmatch(r"[a-z0-9_]{2,25}", slug) and f"twitch:{slug}" not in seen:
        twitch_row: dict[str, Any] | None = _twitch_user(slug)
        if twitch_row is not None:
            rows.insert(0, twitch_row)
            seen.add(twitch_row["key"])

    # Ask YouTube too, so searching finds channels that only stream there. A quiet YouTube just means the
    # Twitch and remembered results stand on their own.
    if len(rows) < SEARCH_ROWS:
        try:
            found: list[Mapping[str, Any]] = []
            _renderers(_youtube_search(q, "any"), found)
            for renderer in found:
                yt_row = _youtube_row(renderer, "any")
                if yt_row is None or yt_row["key"] in seen:
                    continue
                seen.add(yt_row["key"])
                rows.append(yt_row)
                if len(rows) >= SEARCH_ROWS:
                    break
        except Unavailable:
            pass
    return {"streams": rows[:SEARCH_ROWS], "q": q}


def search(q: str) -> dict[str, Any]:
    """Find a streamer by name, channel name, game or the title of what they are streaming."""
    query = " ".join(str(q or "").split())[:60]
    if not query:
        return {"streams": [], "q": ""}
    return cache.shared(
        f"search:{query.lower()}", SEARCH_TTL, lambda: _search(query), stale_ok=False
    )
