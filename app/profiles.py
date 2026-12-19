"""Creator public profile and live-status lookups across YouTube, Twitch, and Kick."""

from __future__ import annotations

import base64
import calendar
import json
import logging
import re
import threading
import time
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, cast
from urllib.parse import urlparse

import httpx

from . import creators, ctx

logger = logging.getLogger(__name__)

UA: dict[str, str] = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
PIC_HOSTS = (
    "yt3.googleusercontent.com",
    "yt3.ggpht.com",
    "static-cdn.jtvnw.net",
    "files.kick.com",
)
PIC_HOST_SUFFIXES = (
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokcdn-in.com",
)
MAX_PIC = 600_000


def pic_host_ok(host: str) -> bool:
    """True for a trusted avatar/thumbnail host, including TikTok's rotating CDN names."""
    name = (host or "").lower().strip(".")
    return name in PIC_HOSTS or any(
        name == suffix or name.endswith("." + suffix) for suffix in PIC_HOST_SUFFIXES
    )


# Bounded worker pool so background lookups never spawn unbounded threads.
_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="profiles")
_live: dict[
    str, tuple[float, dict[str, Any]]
] = {}  # normalized url -> (timestamp, status)
_live_locks: dict[str, threading.Lock] = {}
LIVE_SHARED_FOR = 75  # Seconds a shared live-status result stays warm across callers.

_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_tiktok_cookies: dict[str, str] = {}
_tiktok_lock = threading.Lock()
_busy: set[tuple[str | None, str]] = set()
_tried: dict[tuple[str | None, str], float] = {}
_again: set[tuple[str | None, str]] = set()
_lock = threading.Lock()


def _get(
    url: str, accept: str = "text/html", limit: int = 3_000_000
) -> tuple[str, bytes]:
    """Fetch url with standard browser headers and return (content_type, body_bytes)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only http and https URLs are permitted.")
    r = httpx.get(
        url, headers={**UA, "Accept": accept}, timeout=10, follow_redirects=True
    )
    return r.headers.get("Content-Type") or "", r.content[:limit]


def _meta(html: str, prop: str) -> str:
    """Extract a decoded OpenGraph or meta content attribute from HTML."""
    match = re.search(
        rf'<meta[^>]+(?:property|name)="{re.escape(prop)}"[^>]+content="([^"]*)"',
        html,
    )
    return match.group(1).replace("&amp;", "&") if match else ""


def _picture(url: str) -> tuple[bytes, str] | None:
    """Download an avatar image only from trusted platform CDN hosts; return (bytes, mime_type)."""
    parsed = urlparse(url or "")
    if parsed.scheme != "https" or not pic_host_ok(parsed.hostname or ""):
        return None
    ctype, data = _get(url, "image/*", MAX_PIC + 1)
    ctype = ctype.split(";")[0].strip()
    if ctype not in ("image/jpeg", "image/png", "image/webp") or len(data) > MAX_PIC:
        return None
    return data, ctype


def _short(count: int) -> str:
    """Format an integer count compactly using K, M, or B suffixes."""
    for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if count >= divisor:
            scaled = count / divisor
            formatted = (
                f"{scaled:.1f}".rstrip("0").rstrip(".")
                if scaled < 100
                else f"{scaled:.0f}"
            )
            return formatted + suffix
    return str(count)


def platform_of(url: str) -> str:
    """Identify the streaming platform ('YouTube', 'Twitch', 'Kick', or '') for a URL."""
    host = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    if "youtube" in host or host == "youtu.be":
        return "YouTube"
    if "twitch" in host:
        return "Twitch"
    if "kick" in host:
        return "Kick"
    if "tiktok" in host:
        return "TikTok"
    return ""


def fetch(channel: str) -> dict[str, Any]:
    """Return cached or freshly fetched profile info {platform, name, followers, pic}."""
    url = channel.strip()
    if "://" not in url:
        url = "https://" + url
    url = re.sub(
        r"/(live|videos|streams|featured)/?$", "", url.split("?")[0].rstrip("/")
    )
    plat = platform_of(url)
    cached = _cache.get(url)
    if cached and time.time() - cached[0] < (3600 if cached[1] else 60):
        # Negative cache entry avoids hammering a failing channel on every request.
        if cached[1] is None:
            raise ValueError("Couldn't find that channel. Check the link.")
        return cached[1]
    try:
        return _fetch(url, plat)
    except Exception:
        _cache[url] = (time.time(), None)
        raise


def _fetch(url: str, plat: str) -> dict[str, Any]:
    """Fetch profile metadata and avatar from Kick, Twitch, or YouTube."""
    out: dict[str, Any]
    if plat == "Kick":
        slug = urlparse(url).path.strip("/").split("/")[0]
        if not re.fullmatch(r"[\w\-]{2,40}", slug):
            raise ValueError("That doesn't look like a Kick channel link.")
        _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
        parsed = json.loads(raw)
        data: Mapping[str, Any] = parsed if isinstance(parsed, Mapping) else {}
        raw_user = data.get("user")
        user_map: Mapping[str, Any] = raw_user if isinstance(raw_user, Mapping) else {}
        followers_raw = str(data.get("followers_count") or "").strip()
        out = {
            "platform": plat,
            "name": str(user_map.get("username") or slug),
            "followers": f"{_short(int(followers_raw))} followers"
            if followers_raw.isdigit()
            else "",
            "pic_url": str(user_map.get("profile_pic") or ""),
        }
    elif plat == "Twitch" and (tw := _twitch_profile(url)):
        out = tw
    elif plat in ("YouTube", "Twitch", "TikTok"):
        _, raw = _get(url)
        html = raw.decode("utf-8", "replace")
        name = _meta(html, "og:title")
        if plat == "Twitch":
            name = re.sub(r"\s*-\s*(Live on )?Twitch\s*$", "", name)
        if not name or name.lower() in ("youtube", "twitch", "tiktok"):
            raise ValueError("Couldn't find that channel. Check the link.")
        subs = ""
        if plat == "YouTube":
            sub_match = re.search(
                r'"content":"([\d.,]+[KMB]?) subscribers"', html
            ) or re.search(r"([\d.,]+[KMB]?) subscribers", html)
            subs = f"{sub_match.group(1)} subscribers" if sub_match else ""
        out = {
            "platform": plat,
            "name": name[:80],
            "followers": subs,
            "pic_url": _meta(html, "og:image"),
        }
    else:
        raise ValueError("Channel links must be from YouTube, Twitch, Kick or TikTok.")

    try:
        out["pic"] = _picture(str(out.pop("pic_url") or ""))
    except Exception:  # noqa: BLE001
        out["pic"] = None

    _cache[url] = (time.time(), out)
    if len(_cache) > 3000:
        _cache.pop(next(iter(_cache)))
    return out


def preview(channel: str) -> dict[str, Any]:
    """Return channel profile details with the avatar encoded as a data URI for the UI."""
    profile = fetch(channel)
    pic = profile.get("pic")
    pic_uri = ""
    if (
        isinstance(pic, tuple)
        and len(pic) == 2
        and isinstance(pic[0], (bytes, bytearray))
    ):
        pic_uri = f"data:{pic[1]};base64," + base64.b64encode(pic[0]).decode()
    return {
        "platform": profile["platform"],
        "name": profile["name"],
        "followers": profile["followers"],
        "pic": pic_uri,
    }


LIVE_EVERY = 120  # Seconds between background live-status polls.
PROFILE_EVERY = 86400  # Seconds between full profile/avatar refreshes.

# Public web client ID used by Twitch's web app for lightweight GraphQL queries.
_TWITCH_WEB = "kimne78kx3ncx6brgo4mv6wki5h1ko"


def _twitch_live(login: str, offline: dict[str, Any]) -> dict[str, Any]:
    """Query Twitch GQL for live stream status, viewer count, title, start time, and embed login."""
    query = "query($l:String!){user(login:$l){login stream{title viewersCount createdAt type}}}"
    resp = httpx.post(
        "https://gql.twitch.tv/gql",
        json={"query": query, "variables": {"l": login}},
        headers={"Client-ID": _TWITCH_WEB, **UA},
        timeout=8,
    )
    resp.raise_for_status()
    raw_json = resp.json()
    payload: Mapping[str, Any] = raw_json if isinstance(raw_json, Mapping) else {}
    raw_data = payload.get("data")
    data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}
    raw_user = data.get("user")
    if raw_user is None:
        return offline
    user: Mapping[str, Any] = raw_user if isinstance(raw_user, Mapping) else {}
    raw_stream = user.get("stream")
    stream: Mapping[str, Any] = raw_stream if isinstance(raw_stream, Mapping) else {}
    if not stream or stream.get("type") != "live":
        return offline

    started: int | None = None
    created_at = stream.get("createdAt")
    if isinstance(created_at, str) and created_at:
        try:
            started = calendar.timegm(time.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/profiles.py:237: %s", exc)

    return {
        "live": True,
        "viewers": stream.get("viewersCount"),
        "title": str(stream.get("title") or "")[:140],
        "started": started,
        "embed": str(user.get("login") or login).lower(),
    }


def _twitch_profile(url: str) -> dict[str, Any] | None:
    """Fetch display name, follower count, and avatar URL from Twitch's GQL API."""
    login = (urlparse(url).path.strip("/").split("/") or [""])[0].lower()
    if not re.fullmatch(r"\w{2,40}", login):
        return None
    try:
        query = (
            "query($l:String!){user(login:$l){login displayName "
            "profileImageURL(width:300) followers{totalCount}}}"
        )
        resp = httpx.post(
            "https://gql.twitch.tv/gql",
            json={"query": query, "variables": {"l": login}},
            headers={"Client-ID": _TWITCH_WEB, **UA},
            timeout=8,
        )
        resp.raise_for_status()
        raw_json = resp.json()
        payload: Mapping[str, Any] = raw_json if isinstance(raw_json, Mapping) else {}
        raw_data = payload.get("data")
        data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}
        raw_user = data.get("user")
        user: Mapping[str, Any] = raw_user if isinstance(raw_user, Mapping) else {}
    except Exception:  # noqa: BLE001 - fall back to HTML scrape if GQL is unavailable
        return None

    if not user:
        return None
    raw_followers = user.get("followers")
    followers: Mapping[str, Any] = (
        raw_followers if isinstance(raw_followers, Mapping) else {}
    )
    total_count = followers.get("totalCount")
    follower_label = (
        f"{_short(int(total_count))} followers"
        if isinstance(total_count, int) and not isinstance(total_count, bool)
        else ""
    )
    return {
        "platform": "Twitch",
        "name": str(user.get("displayName") or login)[:80],
        "followers": follower_label,
        "pic_url": str(user.get("profileImageURL") or ""),
    }


def _ydl_info(url: str, extractor_override: Any = None) -> dict[str, Any]:
    """Extract metadata without downloading via yt_dlp without fetching media formats."""
    import yt_dlp

    from .live import _Quiet

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "logger": _Quiet(),
        "socket_timeout": 10,
    }
    with yt_dlp.YoutubeDL(cast(Any, ydl_opts)) as default_ydl:
        extractor = (
            extractor_override if extractor_override is not None else default_ydl
        )
        info_dict = extractor.extract_info(url, download=False)
        return dict(info_dict) if isinstance(info_dict, Mapping) else {}


def _no_date(title: str) -> str:
    """Strip trailing timestamp suffixes that yt-dlp appends to live stream titles."""
    return re.sub(
        r"\s*\(live\)\s*\d{4}-\d{2}-\d{2} \d{2}:\d{2}$|\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        "",
        title or "",
    ).strip()


TIKTOK_LIVE_PAGE = "https://www.tiktok.com/live"


def _tiktok_client() -> httpx.Client:
    return httpx.Client(headers=UA, timeout=10, follow_redirects=True)


def _tiktok_prepare(client: httpx.Client) -> None:
    """Load TikTok's guest cookies once; its public web endpoints reject requests without ttwid."""
    with _tiktok_lock:
        cached = dict(_tiktok_cookies)
    if cached:
        client.cookies.update(cached)
    if client.cookies.get("ttwid"):
        return
    try:
        client.get(TIKTOK_LIVE_PAGE)
    except httpx.HTTPError:
        return
    with _tiktok_lock:
        _tiktok_cookies.clear()
        _tiktok_cookies.update(dict(client.cookies))


def _tiktok_forget(client: httpx.Client) -> None:
    with _tiktok_lock:
        _tiktok_cookies.clear()
    client.cookies.clear()


def _int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def tiktok_json(
    path: str, params: Mapping[str, str], referer: str = TIKTOK_LIVE_PAGE
) -> Mapping[str, Any]:
    """GET one of TikTok's public web JSON endpoints as a guest.

    TikTok rejects requests without its guest `ttwid` cookie, so the live page is loaded once and the
    cookie is reused. A rejected request retries once with a fresh guest identity. An empty mapping
    means TikTok did not answer; callers decide whether that is "offline" or "unavailable".
    """
    url = "https://www.tiktok.com" + path
    with _tiktok_client() as client:
        payload: Mapping[str, Any] = {}
        for _attempt in range(2):
            _tiktok_prepare(client)
            try:
                resp = client.get(
                    url,
                    params=dict(params),
                    headers={"Referer": referer, "Accept": "application/json"},
                )
                resp.raise_for_status()
                body = resp.json()
            except (httpx.HTTPError, ValueError):
                return {}
            payload = body if isinstance(body, Mapping) else {}
            if payload.get("statusCode") == 0 or payload.get("status_code") == 0:
                return payload
            _tiktok_forget(client)
    return payload


def _tiktok_live(handle: str) -> dict[str, Any] | None:
    """The public live-room record for one TikTok handle, or None when it is not live."""
    params = {
        "aid": "1988",
        "app_name": "tiktok_web",
        "device_platform": "web_pc",
        "app_language": "en-US",
        "browser_language": "en-US",
        "region": "US",
        "user_is_login": "false",
        "uniqueId": handle,
        "sourceType": "54",
        "staleTime": "600000",
    }
    payload = tiktok_json(
        "/api-live/user/room", params, f"https://www.tiktok.com/@{handle}/live"
    )
    data = payload.get("data")
    room = (data if isinstance(data, Mapping) else {}).get("liveRoom")
    user = (data if isinstance(data, Mapping) else {}).get("user")
    room = room if isinstance(room, Mapping) else {}
    user = user if isinstance(user, Mapping) else {}
    room_id = str(user.get("roomId") or "")
    status = _int(room.get("status") or user.get("status"))
    if status != 2 or not room_id.isdigit():
        return None
    stats = room.get("liveRoomStats")
    viewers = _int((stats if isinstance(stats, Mapping) else {}).get("userCount"))
    return {
        "live": True,
        "viewers": viewers or None,
        "title": " ".join(str(room.get("title") or "").split())[:160],
        "started": _int(room.get("startTime")) or None,
        "embed": room_id,
    }


def live_now(platform: str, url: str) -> dict[str, Any]:
    """Return live status {live, viewers, title, started, embed} for a channel URL."""
    clean_url = url.rstrip("/")
    offline: dict[str, Any] = {
        "live": False,
        "viewers": None,
        "title": "",
        "started": None,
        "embed": "",
    }
    path = urlparse(clean_url).path.strip("/").split("/")

    if platform == "TikTok":
        handle = (path[0] if path else "").lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_.]{1,50}", handle):
            return offline
        found = _tiktok_live(handle)
        return found if found is not None else offline

    if platform == "Kick":
        slug = path[0]
        _, raw = _get(f"https://kick.com/api/v2/channels/{slug}", "application/json")
        parsed = json.loads(raw)
        data: Mapping[str, Any] = parsed if isinstance(parsed, Mapping) else {}
        raw_ls = data.get("livestream")
        if not raw_ls or not isinstance(raw_ls, Mapping):
            return offline
        started: int | None = None
        raw_time = raw_ls.get("start_time") or raw_ls.get("created_at")
        if isinstance(raw_time, str) and raw_time:
            try:
                started = calendar.timegm(time.strptime(raw_time, "%Y-%m-%d %H:%M:%S"))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/profiles.py:351: %s", exc)
        return {
            "live": True,
            "viewers": raw_ls.get("viewer_count"),
            "title": str(raw_ls.get("session_title") or ""),
            "started": started,
            "embed": slug,
        }

    if platform == "YouTube":
        base = re.sub(r"/(live|videos|streams|featured)$", "", clean_url)
        _, raw = _get(base + "/live")
        html = raw.decode("utf-8", "replace")
        if '"isLiveNow":true' not in html:
            return offline
        canon_match = re.search(
            r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"',
            html,
        )
        vid = canon_match.group(1) if canon_match else ""
        result: dict[str, Any] = {
            "live": True,
            "viewers": None,
            "title": _meta(html, "og:title"),
            "started": None,
            "embed": vid,
        }
        try:
            meta = _ydl_info(base + "/live")
            result.update(
                viewers=meta.get("concurrent_view_count"),
                title=_no_date(str(meta.get("title") or "")) or result["title"],
                started=meta.get("release_timestamp") or meta.get("timestamp"),
                embed=meta.get("id") or vid,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/profiles.py:387: %s", exc)
        return result

    if platform == "Twitch":
        login = (path[0] if path else "").lower()
        if re.fullmatch(r"\w{2,40}", login):
            try:
                return _twitch_live(login, offline)
            except Exception as exc:  # noqa: BLE001 - fall back to yt_dlp probe
                logger.debug("Ignored exception at app/profiles.py:396: %s", exc)
        try:
            meta = _ydl_info(clean_url)
        except Exception:  # noqa: BLE001
            return offline
        if not meta.get("is_live"):
            return offline
        title = _no_date(str(meta.get("title") or ""))
        uploader_id = str(meta.get("uploader_id") or "")
        if (not title or title.lower() == uploader_id.lower()) and meta.get(
            "description"
        ):
            title = str(meta["description"]).splitlines()[0][:140]
        return {
            "live": True,
            "viewers": meta.get("concurrent_view_count"),
            "title": title,
            "started": meta.get("timestamp"),
            "embed": (uploader_id or (path[0] if path else "")).lower(),
        }

    return offline


def live_shared(platform: str, url: str) -> dict[str, Any]:
    """Deduplicate concurrent and repeated live_now lookups per channel for LIVE_SHARED_FOR seconds."""
    key = url.rstrip("/").lower()
    cached = _live.get(key)
    if cached and time.time() - cached[0] < LIVE_SHARED_FOR:
        return dict(cached[1])

    with _lock:
        lock = _live_locks.setdefault(key, threading.Lock())

    with lock:
        cached = _live.get(key)
        if cached and time.time() - cached[0] < LIVE_SHARED_FOR:
            return dict(cached[1])
        try:
            current = live_now(platform, url)
        except Exception:  # noqa: BLE001 - retain prior or offline state briefly on transient errors
            current = (
                dict(cached[1])
                if cached
                else {
                    "live": False,
                    "viewers": None,
                    "title": "",
                    "started": None,
                    "embed": "",
                }
            )
            _live[key] = (time.time() - LIVE_SHARED_FOR + 45, current)
            return dict(current)

        _live[key] = (time.time(), current)
        if len(_live) > 5000:
            stale_keys = [
                k for k, entry in list(_live.items()) if time.time() - entry[0] > 600
            ]
            for stale_key in stale_keys:
                _live.pop(stale_key, None)
                _live_locks.pop(stale_key, None)
        return dict(current)


def _clean_name(creator: Mapping[str, Any]) -> dict[str, str]:
    """Strip trailing Twitch live suffixes from legacy creator display names."""
    match = re.match(r"^(.*?)\s*-\s*(Live on )?Twitch$", str(creator.get("name") or ""))
    return {"name": match.group(1)} if match and match.group(1) else {}


def _profiles(
    cid: str,
    creator: Mapping[str, Any],
    old_profiles: Mapping[str, Any],
    live_futures: Mapping[str, Future[dict[str, Any]]],
    force: bool,
    now: float,
) -> dict[str, dict[str, Any]]:
    """Build updated channel profile entries combining metadata, avatar bytes, and live status."""
    updated: dict[str, dict[str, Any]] = {}
    raw_channels = creator.get("channels")
    channels: Mapping[str, Any] = (
        raw_channels if isinstance(raw_channels, Mapping) else {}
    )

    for channel_key, raw_url in channels.items():
        url = str(raw_url)
        key_str = str(channel_key)
        raw_prev = old_profiles.get(channel_key)
        prev: dict[str, Any] = dict(raw_prev) if isinstance(raw_prev, Mapping) else {}
        entry: dict[str, Any] = dict(prev) if prev.get("channel") == url else {}

        try:
            if force or not entry or now - float(entry.get("at", 0.0)) > PROFILE_EVERY:
                fetched = fetch(url)
                pic = fetched.get("pic")
                if (
                    isinstance(pic, tuple)
                    and len(pic) == 2
                    and isinstance(pic[0], (bytes, bytearray))
                ):
                    (creators.root(cid) / f"avatar-{key_str}.img").write_bytes(pic[0])
                entry.update(
                    platform=fetched["platform"],
                    name=fetched["name"],
                    followers=fetched["followers"],
                    pic=pic[1]
                    if isinstance(pic, tuple) and len(pic) == 2
                    else entry.get("pic", ""),
                    channel=url,
                    at=now,
                )
        except Exception:  # noqa: BLE001
            entry.setdefault("platform", platform_of(url))
            entry.setdefault("channel", url)

        try:
            live_data = live_futures[key_str].result(timeout=30)
            if (
                live_data.get("live")
                and live_data.get("started") is None
                and entry.get("live")
            ):
                live_data["started"] = entry.get("started")
            entry.update(live_data)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Ignored exception at app/profiles.py:517: %s", exc)

        entry["live_at"] = now
        updated[key_str] = entry

    return updated


def refresh(cid: str, force: bool = False) -> None:
    """Schedule a background refresh of all channels for creator cid."""
    uid = ctx.uid()
    key = (uid, cid)
    with _lock:
        if key in _busy:
            if force:
                _again.add(key)
            return
        if not force and time.time() - _tried.get(key, 0.0) < LIVE_EVERY - 5:
            return
        _busy.add(key)
        _tried[key] = time.time()

    def work() -> None:
        with ctx.as_user(uid):
            try:
                creator = creators.get(cid)
                if not creator:
                    return
                raw_old = creator.get("profiles")
                old_profiles: Mapping[str, Any] = (
                    raw_old if isinstance(raw_old, Mapping) else {}
                )
                now = time.time()
                raw_channels = creator.get("channels")
                channels: dict[str, str] = (
                    {str(k): str(v) for k, v in raw_channels.items()}
                    if isinstance(raw_channels, Mapping)
                    else {}
                )
                if force:
                    for url in channels.values():
                        _live.pop(url.rstrip("/").lower(), None)

                with ThreadPoolExecutor(max(1, len(channels))) as pool:
                    live_futures = {
                        k: pool.submit(live_shared, platform_of(u), u)
                        for k, u in channels.items()
                    }
                    updated = _profiles(
                        cid, creator, old_profiles, live_futures, force, now
                    )
                creators.set_profiles(cid, updated, _clean_name(creator))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/profiles.py:570: %s", exc)
            finally:
                with _lock:
                    _busy.discard(key)
                    rerun = key in _again
                    _again.discard(key)
                if rerun:
                    refresh(cid, force=True)

    _pool.submit(work)


def needs_refresh(creator: Mapping[str, Any]) -> bool:
    """Return True if any channel on creator is missing, stale in profile, or stale in live state."""
    raw_profiles = creator.get("profiles")
    profiles: Mapping[str, Any] = (
        raw_profiles if isinstance(raw_profiles, Mapping) else {}
    )
    now = time.time()
    raw_channels = creator.get("channels")
    channels: Mapping[str, Any] = (
        raw_channels if isinstance(raw_channels, Mapping) else {}
    )
    for channel_key, raw_url in channels.items():
        url = str(raw_url)
        raw_entry = profiles.get(channel_key)
        entry: Mapping[str, Any] = raw_entry if isinstance(raw_entry, Mapping) else {}
        if (
            entry.get("channel") != url
            or now - float(entry.get("at", 0.0)) > PROFILE_EVERY
            or now - float(entry.get("live_at", 0.0)) > LIVE_EVERY
        ):
            return True
    return False
