"""Campaigns: brand briefs a creator can clip for, and the person's own campaigns.

Two halves that share one shape (see `_shape` below), so a page can show both with one list and one card:

* The public catalogue is a read-only adapter over Content Rewards' public campaign page. It is fetched at
  most once every half hour for the whole server, never logged in, and it identifies itself as a normal
  browser. If they publish an API, or ask us to stop, only this module changes.
* Own campaigns live in the `campaigns` table (`app/db.py`) and belong to one user. Their logo is a file
  under `users/<uid>/campaigns/`.

A public campaign's `key` is its Content Rewards id (a UUID). An own campaign's key is eight hex characters.
Both are looked up through `ctx.uid()`, never from a request body, so one person's key is another person's 404.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse, urlsplit

import httpx
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from . import cache, config, creators, ctx, db, media

SOURCE = "Content Rewards"
SOURCE_KEY = "contentrewards"
_PUBLIC_PAGE_UA = {"User-Agent": "Mozilla/5.0"}
# /c/campaigns is the signed-in member list; the public catalogue lives at /c/discover.
PAGE = "https://contentrewards.com/c/discover"
DETAIL = "https://contentrewards.com/c/campaigns/{id}"
KEEP_FOR = 1800  # one request upstream per half hour, for the whole server
CAMPAIGNS_DOWN = "Couldn't load the campaigns just now. Try again in a few minutes."

OWN_KEY_RE = re.compile(r"^[0-9a-f]{8}$")
PUBLIC_KEY_RE = re.compile(r"^[0-9a-f][0-9a-f\-]{6,63}$")
PLATFORMS = {
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "x": "X",
    "twitter": "X",
    "youtube": "YouTube",
    "twitch": "Twitch",
    "kick": "Kick",
    "facebook": "Facebook",
    "snapchat": "Snapchat",
}
LOGOS = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
}
CLIP_EXTS = {".mp4", ".mov", ".webm"}
CLIP_MIME = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}
CREATOR_SUBMISSION_STATUSES = frozenset({"draft", "ready", "posted"})
EARNINGS_STATUSES = frozenset({"estimated", "pending_review", "payable", "paid"})
EARNINGS_SOURCES = frozenset({"manual", "connector", "webhook"})
SUBMISSION_PLATFORMS = frozenset(
    {
        "youtube",
        "instagram",
        "tiktok",
        "x",
        "twitter",
        "twitch",
        "kick",
        "facebook",
        "snapchat",
    }
)
SUBMISSION_ID_RE = re.compile(r"^sub_[0-9a-f]{8,24}$")
SOURCE_ID_RE = re.compile(r"[^A-Za-z0-9_\-]")
CHANNEL_ID_RE = re.compile(r"^[A-Za-z0-9_\-@.]{2,80}$")
LEDGER_STATUSES = frozenset({"pending", "approved", "paid"})
STREAMS_TTL = 300  # 5 minutes, deduplicated globally by (platform, channel_id)
_YT_CHANNEL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?youtube\.com/(?:channel/(UC[A-Za-z0-9_\-]{10,40})|@([A-Za-z0-9_.\-]{2,40}))",
    re.IGNORECASE,
)
_TWITCH_LOGIN_RE = re.compile(
    r"(?:https?://)?(?:www\.)?twitch\.tv/([A-Za-z0-9_]{2,30})(?=[/#\s.,;:!?)]|$)",
    re.IGNORECASE,
)
_TWITCH_RESERVED = frozenset(
    {"videos", "directory", "settings", "subscriptions", "downloads", "turbo", "p"}
)
_BIDI = dict.fromkeys(
    map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"),
    None,
)


class Unavailable(RuntimeError):
    """The campaign service is not answering. `str(error)` is safe to show to a person."""


class NotFound(KeyError):
    """There is no campaign with that key (or it is somebody else's)."""


class StorageFull(ValueError):
    """A logo allocation would exceed the person's storage allowance."""


class Conflict(ValueError):
    """The requested action conflicts with existing participation state."""


# Serialize file/database changes so replacements, deletion and creator links cannot interleave.
_write_lock = threading.RLock()


# ------------------------------------------------------------------ reading the public page


def _fixture_text(name: str) -> str | None:
    folder = config.FIXTURES
    if folder is None:
        return None
    try:
        return (Path(folder) / name).read_text(encoding="utf-8")
    except OSError as e:
        raise Unavailable(CAMPAIGNS_DOWN) from e


def _page(url: str, fixture_name: str) -> str:
    fixture = _fixture_text(fixture_name)
    if fixture is not None:
        return fixture
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only http and https URLs are permitted.")
    try:
        r = httpx.get(
            url,
            headers={**_PUBLIC_PAGE_UA, "Accept": "text/html"},
            timeout=20,
            follow_redirects=True,
        )
        body = r.content[:6_000_001]
        if not isinstance(body, bytes) or len(body) > 6_000_000:
            raise ValueError("Invalid campaign page response")
        return body.decode("utf-8", "replace")
    except (httpx.HTTPError, OSError, ValueError) as e:
        raise Unavailable(CAMPAIGNS_DOWN) from e


# The page is a Next.js app: the data sits in `self.__next_f.push([1, "…"])` chunks, where each chunk is a
# JSON string holding React's payload. Decoding the string literal first turns the escaped quotes back
# into normal JSON, which is why the marker search below can simply decode an array.
_PUSH = re.compile(
    r'self\.__next_f\.push\(\s*\[\s*1\s*,\s*("(?:[^"\\]|\\.)*")\s*\]\s*\)', re.DOTALL
)


def _texts(html: str) -> list[str]:
    out: list[str] = []
    for match in _PUSH.finditer(html):
        try:
            piece = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(piece, str):
            out.append(piece)
    if len(out) > 1:
        out.append("".join(out))  # React may split a JSON value across adjacent chunks.
    out.append(html)  # some pages embed the JSON directly
    # …and some escape the whole payload one more time.
    out.extend(text.replace('\\"', '"') for text in tuple(out) if '\\"' in text)
    return out


def _campaign_array(html: str) -> list[Mapping[str, Any]]:
    """The first `"campaigns": [ … ]` that decodes to a list of campaign objects."""
    for text in _texts(html):
        start = 0
        while True:
            marker = text.find('"campaigns"', start)
            if marker < 0:
                break
            start = marker + 12
            opening = text.find("[", marker)
            if opening < 0 or opening - marker > 40:
                continue
            try:
                value, _end = json.JSONDecoder().raw_decode(text, opening)
            except ValueError:
                continue
            if isinstance(value, list) and any(isinstance(x, Mapping) for x in value):
                return [x for x in value if isinstance(x, Mapping)]
    return []


def _detail_data(html: str, cid: str | None = None) -> Mapping[str, Any] | None:
    """Read a campaign detail query independent of JSON key order or whitespace.

    Match the data inside its own query object: a neighboring successful query must never stand in
    for a missing detail result. Both dehydrated state.data and direct query.data occur in snapshots.
    """
    decoder = json.JSONDecoder()
    for text in _texts(html):
        offset = 0
        while offset < len(text):
            opening = re.search(r"[\[\{]", text[offset:])
            if opening is None:
                break
            start = offset + opening.start()
            try:
                value, end = decoder.raw_decode(text, start)
            except (ValueError, RecursionError):
                offset = start + 1
                continue
            offset = end
            pending = [value]
            while pending:
                item = pending.pop()
                if isinstance(item, Mapping):
                    query = item.get("queryKey")
                    if isinstance(query, list) and query[:2] == ["campaigns", "detail"]:
                        state = item.get("state")
                        record = (
                            state.get("data")
                            if isinstance(state, Mapping)
                            else item.get("data")
                        )
                        if (
                            isinstance(record, Mapping)
                            and record.get("id")
                            and (record.get("name") or record.get("title"))
                            and (cid is None or str(record["id"]).lower() == cid)
                        ):
                            return record
                    pending.extend(reversed(list(item.values())))
                elif isinstance(item, list):
                    pending.extend(reversed(item))
    return None


# ------------------------------------------------------------------ normalising


def _text(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").translate(_BIDI).replace("$$", "$").split())
    return text[:limit]


def _multiline(value: Any, limit: int = 5000) -> str:
    text = (
        str(value or "")
        .translate(_BIDI)
        .replace("$$", "$")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )
    return text.strip()[:limit]


def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _input_number(value: Any, label: str, maximum: float) -> float:
    """Reject invalid user input instead of silently turning it into a valid-looking amount."""
    number = _num(value, math.nan)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number.")
    return max(0.0, min(maximum, number))


def _url(value: Any) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        valid = (
            len(url) <= 500
            and parsed.scheme.lower() in ("http", "https")
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url)
        )
        # Accessing port validates malformed/non-numeric/out-of-range ports too.
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "Give a valid http:// or https:// campaign link without login details."
        )
    return url


_MONEY = re.compile(r"\d+(?:\.\d+)?")


def _money(value: Any) -> float:
    match = _MONEY.search(str(value or "").replace(",", ""))
    return _num(match.group(0)) if match else 0.0


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith(f".{d}") for d in domains)


def _infer_source_platform(platform: Any, url: str) -> str:
    raw = str(platform or "").strip().lower()
    if raw in (
        "youtube",
        "twitch",
        "kick",
        "tiktok",
        "instagram",
        "x",
        "twitter",
        "facebook",
        "rumble",
        "vimeo",
        "vod",
    ):
        return "x" if raw == "twitter" else raw
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    if _host_matches(host, ("youtube.com", "youtu.be")):
        return "youtube"
    if _host_matches(host, ("twitch.tv",)):
        return "twitch"
    if _host_matches(host, ("kick.com",)):
        return "kick"
    if _host_matches(host, ("tiktok.com",)):
        return "tiktok"
    if _host_matches(host, ("instagram.com",)):
        return "instagram"
    if _host_matches(host, ("x.com", "twitter.com")):
        return "x"
    if _host_matches(host, ("facebook.com", "fb.watch")):
        return "facebook"
    if _host_matches(host, ("rumble.com",)):
        return "rumble"
    if _host_matches(host, ("vimeo.com",)):
        return "vimeo"
    return "vod"


def _suggested_sources(value: Any, *, strict: bool = False) -> list[dict[str, Any]]:
    """Normalize suggested sources for both public and own campaign payloads."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value) if value.strip() else []
        except ValueError:
            parsed = []
        value = parsed
    if not isinstance(value, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(value[:20], start=1):
        if not isinstance(item, Mapping):
            continue
        raw_url = item.get("url")
        if strict:
            url = _url(raw_url)
        else:
            try:
                url = _url(raw_url)
            except ValueError:
                continue
        if not url:
            continue
        raw_id = SOURCE_ID_RE.sub("_", str(item.get("id") or f"src_{idx}").strip())[:40]
        sid = raw_id or f"src_{idx}"
        if sid in seen_ids:
            sid = f"{sid}_{idx}"
        seen_ids.add(sid)
        kind = (
            "live" if str(item.get("kind") or "").strip().lower() == "live" else "vod"
        )
        out.append(
            {
                "id": sid,
                "label": _text(item.get("label") or item.get("title") or url, 120),
                "url": url,
                "platform": _infer_source_platform(item.get("platform"), url),
                "kind": kind,
                "verified": bool(item.get("verified")),
            }
        )
    return out


def _allowed_channels(
    value: Any, *, brief: str = "", suggested: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Normalize allowed creator channels (YouTube channel IDs / handles and Twitch logins)."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value) if value.strip() else []
        except ValueError:
            parsed = [
                part.strip() for part in re.split(r"[\n,;]+", value) if part.strip()
            ]
        value = parsed
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(platform: str, channel_id: str, label: str = "") -> None:
        plat = str(platform or "").strip().lower()
        if plat not in ("youtube", "twitch"):
            return
        cid = str(channel_id or "").strip()
        if plat == "twitch":
            cid = cid.lstrip("@").lower()
            if cid in _TWITCH_RESERVED or not CHANNEL_ID_RE.fullmatch(cid):
                return
        else:
            if not CHANNEL_ID_RE.fullmatch(cid):
                return
        key = (plat, cid.lower())
        if key in seen or len(out) >= 24:
            return
        seen.add(key)
        out.append(
            {
                "platform": plat,
                "id": cid,
                "label": _text(label or cid, 80),
            }
        )

    if isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, Mapping):
                plat = str(item.get("platform") or "").strip().lower()
                cid = str(
                    item.get("id") or item.get("channel_id") or item.get("login") or ""
                ).strip()
                if not plat and cid:
                    if cid.startswith(("UC", "@")):
                        plat = "youtube"
                    else:
                        plat = "twitch"
                _add(plat, cid, str(item.get("label") or item.get("name") or ""))
            elif isinstance(item, str):
                text = item.strip()
                if not text:
                    continue
                if ":" in text and not text.startswith(("http://", "https://")):
                    plat, _, rest = text.partition(":")
                    _add(plat, rest)
                    continue
                yt_m = _YT_CHANNEL_RE.search(text)
                if yt_m:
                    _add("youtube", yt_m.group(1) or f"@{yt_m.group(2)}")
                    continue
                tw_m = _TWITCH_LOGIN_RE.search(text)
                if tw_m:
                    _add("twitch", tw_m.group(1))
                    continue
                if text.startswith(("UC", "@")):
                    _add("youtube", text)
                else:
                    _add("twitch", text)

    # Also extract channels referenced in brief text or suggested_sources when not explicitly provided.
    if not out and (brief or suggested):
        corpus = brief or ""
        if suggested:
            corpus += "\n" + "\n".join(str(s.get("url") or "") for s in suggested)
        for m in _YT_CHANNEL_RE.finditer(corpus):
            _add("youtube", m.group(1) or f"@{m.group(2)}")
        for m in _TWITCH_LOGIN_RE.finditer(corpus):
            _add("twitch", m.group(1))
    return out


def _platforms(names: Any) -> list[str]:
    out: list[str] = []
    for name in names if isinstance(names, (list, tuple)) else []:
        key = str(name).strip().lower()
        if not key:
            continue
        label = PLATFORMS.get(key) or (key[:1].upper() + key[1:])
        if label not in out:
            out.append(label)
    return out[:6]


def _epoch(value: Any) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = _num(value)
        return int(number / 1000) if number > 10**11 else int(number)
    try:
        return int(datetime.fromisoformat(str(value)).timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


EXT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{3,63}$")


def _ext_id(value: Any, slug: str) -> str:
    """A provider's own campaign id. Content Rewards ids stay hex-shaped for compatibility."""
    text = str(value or "").strip().lower()
    if slug == SOURCE_KEY:
        return text if PUBLIC_KEY_RE.fullmatch(text) else ""
    return text if EXT_ID_RE.fullmatch(text) else ""


def public_key(value: Any) -> str:
    """A public campaign key: a Content Rewards id, or `<provider>:<ext_id>` for later networks."""
    text = str(value or "").strip().lower()
    if ":" in text:
        slug, _, rest = text.partition(":")
        return text if slug in PROVIDERS and _ext_id(rest, slug) else ""
    return text if PUBLIC_KEY_RE.fullmatch(text) else ""


def normalise_public(
    raw: Mapping[str, Any], slug: str = SOURCE_KEY
) -> dict[str, Any] | None:
    """One campaign from a public provider, in the shared shape."""
    ext = _ext_id(raw.get("id"), slug)
    if not ext:
        return None
    # Content Rewards keys stay bare ids so existing saved campaigns keep matching; later
    # networks namespace as `<provider>:<ext_id>` so two feeds can never collide.
    cid = ext if slug == SOURCE_KEY else f"{slug}:{ext}"
    group_value = raw.get("group")
    group: Mapping[str, Any] = group_value if isinstance(group_value, Mapping) else {}
    kind = str(raw.get("type") or "").lower()
    rate = _num(raw.get("payoutSortRaw")) or _money(raw.get("ratePer1kLabel"))
    pool_cents = _num(raw.get("poolCents"))
    pool = kind == "pool" or (rate <= 0 and pool_cents > 0)
    budget = _num(raw.get("budgetTotalRaw")) or round(pool_cents / 100, 2)
    spent = _num(raw.get("budgetSpentRaw"))
    left = _num(raw.get("availableBudgetRaw")) or max(0.0, round(budget - spent, 2))
    thumb = str(raw.get("thumbnail") or group.get("cover") or "")
    logo = str(raw.get("avatar") or "")
    return {
        "key": cid,
        "source": slug,
        "id": cid,
        "title": _text(raw.get("title") or group.get("name"), 160)
        or "Untitled campaign",
        "brand": _text(
            group.get("name") if not raw.get("brand") else raw.get("brand"), 80
        ),
        "category": _text(raw.get("category"), 40),
        "about": _text(raw.get("description"), 600),
        "brief": "",
        "rate": round(rate, 2),
        "cpm_cents": round(rate * 100),
        "pool": pool,
        "budget": round(budget, 2),
        "spent": round(spent, 2),
        "left": round(left, 2),
        "creators": int(_num(raw.get("creatorCountRaw"))),
        "platforms": _platforms(raw.get("platforms")),
        "verified": bool(raw.get("isVerified")),
        "apply": bool(raw.get("requiresApplication")),
        "launched": _epoch(raw.get("launchedAtMs")),
        "thumb": _image(thumb, 640),
        "logo": _image(logo, 160),
        "url": _url(PROVIDER_URLS.get(slug, "").format(ext=ext))
        or f"https://contentrewards.com/c/campaigns/{ext}",
        "mine": False,
        "ready": True,
        "hashtags": [],
        "suggested_sources": _suggested_sources(
            raw.get("suggested_sources") or raw.get("suggestedSources")
        ),
        "allowed_channels": _allowed_channels(
            raw.get("allowed_channels") or raw.get("allowedChannels"),
            brief=str(raw.get("description") or ""),
            suggested=_suggested_sources(
                raw.get("suggested_sources") or raw.get("suggestedSources")
            ),
        ),
        "color": 0,
        "imported_id": "",
    }


def _image(url: str, width: int) -> str:
    from . import discover

    return discover.image_url(url, width)


class CampaignProvider(Protocol):
    """A public campaign network normalized into the shared `Campaign` shape (see `normalise_public`)."""

    slug: str

    def fetch_discover(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def fetch_detail(self, ext_id: str) -> dict[str, Any]:
        raise NotImplementedError


class ContentRewardsProvider:
    """Content Rewards' public Next.js campaign pages, parsed as they render today."""

    slug = SOURCE_KEY

    def fetch_discover(self) -> list[dict[str, Any]]:
        rows = [
            row
            for row in (
                normalise_public(raw)
                for raw in _campaign_array(_page(PAGE, "campaigns.html"))
            )
            if row is not None
        ]
        if not rows:
            raise Unavailable(CAMPAIGNS_DOWN)
        return rows

    def fetch_detail(self, ext_id: str) -> dict[str, Any]:
        return _public_detail(ext_id)


class WhopProvider:
    """Whop's public discover and campaign detail JSON endpoints. Reuses `normalise_public` so
    only the transport and detail field mapping differ from Content Rewards."""

    slug = "whop"
    url = "https://whop.com/api/discover/campaigns"
    detail_url = "https://whop.com/api/discover/campaigns/{ext}"
    max_bytes = 2_000_000

    def _get_json(self, url: str) -> Any:
        try:
            from . import profiles

            response = httpx.get(
                url,
                headers={**profiles.UA, "Accept": "application/json"},
                timeout=20,
                follow_redirects=True,
            )
            if response.status_code == 404:
                raise NotFound(url)
            if response.status_code >= 400:
                raise Unavailable(CAMPAIGNS_DOWN)
            raw = response.content[: self.max_bytes + 1]
            if not isinstance(raw, bytes) or len(raw) > self.max_bytes:
                raise ValueError("Invalid Whop response size")
            return json.loads(raw.decode("utf-8", "replace"))
        except NotFound:
            raise
        except (httpx.HTTPError, OSError, ValueError) as e:
            raise Unavailable(CAMPAIGNS_DOWN) from e

    def fetch_discover(self) -> list[dict[str, Any]]:
        fixture = _fixture_text("whop.json")
        if fixture is not None:
            try:
                payload = json.loads(fixture)
            except ValueError as e:
                raise Unavailable(CAMPAIGNS_DOWN) from e
        else:
            payload = self._get_json(self.url)
        raw_rows = payload.get("campaigns") if isinstance(payload, dict) else payload
        rows = [
            row
            for row in (normalise_public(raw, self.slug) for raw in (raw_rows or []))
            if row is not None
        ]
        if not rows:
            raise Unavailable(CAMPAIGNS_DOWN)
        return rows

    def fetch_detail(self, ext_id: str) -> dict[str, Any]:
        ext = _ext_id(ext_id, self.slug)
        if not ext:
            raise NotFound(ext_id)
        fixture = _fixture_text("whop_detail.json")
        data: Mapping[str, Any] | None = None
        if fixture is not None:
            try:
                payload = json.loads(fixture)
            except ValueError as e:
                raise Unavailable(CAMPAIGNS_DOWN) from e
            if isinstance(payload, Mapping):
                if isinstance(payload.get("campaigns"), Mapping):
                    cand = payload["campaigns"].get(ext)
                    data = cand if isinstance(cand, Mapping) else None
                elif isinstance(payload.get("campaign"), Mapping):
                    cand = payload["campaign"]
                    data = cand if _ext_id(cand.get("id"), self.slug) == ext else None
                elif _ext_id(payload.get("id"), self.slug) == ext:
                    data = payload
            elif isinstance(payload, list):
                for item in payload:
                    if (
                        isinstance(item, Mapping)
                        and _ext_id(item.get("id"), self.slug) == ext
                    ):
                        data = item
                        break
        else:
            try:
                payload = self._get_json(self.detail_url.format(ext=ext))
            except NotFound as e:
                raise NotFound(ext_id) from e
            if isinstance(payload, Mapping):
                nested = payload.get("campaign") or payload.get("data")
                cand = nested if isinstance(nested, Mapping) else payload
                data = cand if _ext_id(cand.get("id"), self.slug) == ext else None

        if data is None:
            raise NotFound(ext_id)
        base = normalise_public(data, self.slug)
        if base is None:
            raise NotFound(ext_id)

        raw_pay = data.get("pay") or data.get("payoutModel")
        pay: list[dict[str, Any]] = []
        for item in raw_pay if isinstance(raw_pay, list) else []:
            if not isinstance(item, Mapping):
                continue
            platform = _platforms([item.get("platform")])
            # Support both dollar amounts (`rate`) and cents (`rateCents`).
            item_rate = (
                _num(item.get("rate"))
                if item.get("rate") is not None
                else round(_num(item.get("rateCents")) / 100, 2)
            )
            min_pay = (
                _num(item.get("min_payout"))
                if item.get("min_payout") is not None
                else round(_num(item.get("minPayout")) / 100, 2)
            )
            max_pay = (
                _num(item.get("max_payout"))
                if item.get("max_payout") is not None
                else round(_num(item.get("maxPayout")) / 100, 2)
            )
            pay.append(
                {
                    "platform": platform[0] if platform else "Any",
                    "rate": round(item_rate, 2),
                    "min_payout": round(min_pay, 2),
                    "max_payout": round(max_pay, 2),
                }
            )

        raw_tags = data.get("hashtags")
        tags = (
            [f"#{tag}" for tag in _hashtags(raw_tags).split()][:10]
            if raw_tags
            else base["hashtags"]
        )
        brief_src = data.get("brief") or data.get("description") or ""
        try:
            detail_link = _url(data.get("url"))
        except ValueError:
            detail_link = ""

        rate = round(max([p["rate"] for p in pay], default=base["rate"]), 2)
        base.update(
            rate=rate,
            cpm_cents=round(rate * 100),
            brief=_multiline(brief_src, 5000),
            about=_text(data.get("description") or brief_src, 600),
            pay=pay,
            hashtags=tags,
            allowed_channels=base["allowed_channels"]
            or _allowed_channels(
                data.get("allowed_channels") or data.get("allowedChannels"),
                brief=str(brief_src),
                suggested=base["suggested_sources"],
            ),
            platforms=base["platforms"] or [p["platform"] for p in pay],
            url=detail_link or PROVIDER_URLS[self.slug].format(ext=ext),
        )
        return base


# Registration order is display order. A new network drops in here without touching caching, the
# listing merge, or the routes: only a `fetch_discover`/`fetch_detail` pair against the shared shape.
PROVIDERS: dict[str, CampaignProvider] = {
    SOURCE_KEY: ContentRewardsProvider(),
    "whop": WhopProvider(),
}
SOURCE_LABELS = {SOURCE_KEY: SOURCE, "whop": "Whop"}
PROVIDER_URLS = {
    SOURCE_KEY: "https://contentrewards.com/c/campaigns/{ext}",
    "whop": "https://whop.com/discover/campaigns/{ext}",
}


def provider_label(slug: str) -> str:
    return SOURCE_LABELS.get(slug, slug)


def _source_list(slug: str) -> list[dict[str, Any]]:
    return cache.shared(
        f"campaigns:pub:{slug}", KEEP_FOR, PROVIDERS[slug].fetch_discover
    )


def _listing_with_sources() -> tuple[list[dict[str, Any]], dict[str, bool]]:
    out: list[dict[str, Any]] = []
    sources: dict[str, bool] = {}
    for slug in PROVIDERS:
        try:
            out.extend(_source_list(slug))
            sources[slug] = True
        except Unavailable:
            sources[slug] = False
    return out, sources


def listing() -> list[dict[str, Any]]:
    """Every provider's catalogue, each cached independently so one outage degrades only that source.

    Raises `Unavailable` only when nothing could be loaded; a partial success returns what it has.
    """
    rows, sources = _listing_with_sources()
    if not any(sources.values()):
        raise Unavailable(CAMPAIGNS_DOWN)
    return rows


def sources_status() -> dict[str, bool]:
    """Which providers answered on the last listing pass (for the `"sources"` field on the payload)."""
    return _listing_with_sources()[1]


def _public_detail(cid: str) -> dict[str, Any]:
    data = _detail_data(_page(DETAIL.format(id=cid), "campaign.html"), cid)
    if data is None or str(data.get("id") or "").lower() != cid:
        raise NotFound(cid)
    configuration = data.get("configuration")
    cfg: Mapping[str, Any] = configuration if isinstance(configuration, Mapping) else {}
    metrics = data.get("metrics")
    stats: Mapping[str, Any] = metrics if isinstance(metrics, Mapping) else {}
    organization = data.get("organization")
    org: Mapping[str, Any] = organization if isinstance(organization, Mapping) else {}

    base = normalise_public(
        {
            "id": data.get("id"),
            "title": data.get("name") or data.get("title"),
            "brand": org.get("name"),
            "description": data.get("description"),
            "avatar": org.get("logoUrl"),
            "thumbnail": data.get("banner") or data.get("bannerUrl"),
            "type": data.get("type") or cfg.get("type"),
            "platforms": data.get("platforms"),
            "isVerified": org.get("verified"),
            "requiresApplication": data.get("requiresApplication"),
            "launchedAtMs": _epoch(data.get("launchDate") or data.get("createdAt"))
            * 1000,
        }
    )
    if base is None:
        raise NotFound(cid)

    budget = round(_num(cfg.get("budget")) / 100, 2) or round(
        _num(data.get("budgetCents")) / 100, 2
    )
    spent = round(_num(stats.get("budgetSpentCents")) / 100, 2)
    model = cfg.get("payoutModel")
    pay: list[dict[str, Any]] = []
    for item in model if isinstance(model, list) else []:
        if not isinstance(item, Mapping):
            continue
        platform = _platforms([item.get("platform")])
        pay.append(
            {
                "platform": platform[0] if platform else "Any",
                "rate": round(_num(item.get("rate")) / 100, 2),
                "min_payout": round(_num(item.get("minPayout")) / 100, 2),
                "max_payout": round(_num(item.get("maxPayout")) / 100, 2),
            }
        )
    base.update(
        rate=round(max([p["rate"] for p in pay], default=base["rate"]), 2),
        budget=budget or base["budget"],
        spent=spent,
        left=max(0.0, round((budget or base["budget"]) - spent, 2)),
        creators=int(_num(stats.get("creatorCount"))),
        platforms=base["platforms"] or [p["platform"] for p in pay],
        brief=_multiline(data.get("description"), 5000),
        about=_text(data.get("description"), 600),
        pay=pay,
        launched=_epoch(data.get("launchDate") or data.get("createdAt")),
        url=f"https://contentrewards.com/c/campaigns/{base['id']}",
    )
    return base


def detail(cid: str, slug: str = SOURCE_KEY) -> dict[str, Any]:
    """One public campaign with its full brief and per-platform pay, routed by `<slug>:<id>` key."""
    key = public_key(cid)
    if not key:
        raise NotFound(cid)
    if ":" in key:
        slug, _, key = key.partition(":")
    provider = PROVIDERS.get(slug)
    if provider is None:
        raise NotFound(cid)
    return cache.shared(
        f"campaign:{slug}:{key}", KEEP_FOR, lambda: provider.fetch_detail(key)
    )


# ------------------------------------------------------------------ own campaigns


def _own_row(key: str) -> Any:
    if not OWN_KEY_RE.fullmatch(str(key or "")):
        return None
    t = db.campaigns
    with db.engine.connect() as c:
        return c.execute(
            sa.select(t).where(t.c.user_id == ctx.uid(), t.c.key == str(key))
        ).first()


def _row_to_campaign(row: Any) -> dict[str, Any]:
    key = str(row.key)
    logo = f"/api/campaigns/{key}/logo" if str(row.logo or "") else ""
    rate = round(_num(row.rate), 2)
    budget = round(_num(row.budget), 2)
    hashtags = [f"#{tag}" for tag in str(row.hashtags or "").split()][:10]
    return {
        "key": key,
        "source": "own",
        "id": key,
        "title": str(row.name or ""),
        "brand": str(row.brand or ""),
        "category": "",
        "about": _text(row.brief, 600),
        "brief": _multiline(row.brief, 5000),
        "rate": rate,
        "cpm_cents": round(rate * 100),
        "pool": False,
        "budget": budget,
        "spent": 0.0,
        "left": budget,
        "creators": 0,
        "platforms": [],
        "verified": False,
        "apply": False,
        "launched": int(_num(row.created_at)),
        "thumb": logo,
        "logo": logo,
        "url": str(row.url or ""),
        "mine": True,
        "ready": bool(row.ready),
        "hashtags": hashtags,
        "suggested_sources": _suggested_sources(
            getattr(row, "suggested_sources", "[]")
        ),
        "allowed_channels": _allowed_channels(
            getattr(row, "allowed_channels", "[]"),
            brief=str(row.brief or ""),
            suggested=_suggested_sources(getattr(row, "suggested_sources", "[]")),
        ),
        "color": max(0, min(5, int(_num(row.color)))),
        "imported_id": str(row.imported_id or ""),
    }


def own_list() -> list[dict[str, Any]]:
    t = db.campaigns
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(t).where(t.c.user_id == ctx.uid()).order_by(t.c.created_at.desc())
        ).all()
    return [_row_to_campaign(row) for row in rows]


def get_own(key: str) -> dict[str, Any] | None:
    row = _own_row(key)
    return _row_to_campaign(row) if row is not None else None


def _hashtags(value: Any) -> str:
    items = (
        value
        if isinstance(value, (list, tuple))
        else str(value or "").replace(",", " ").split()
    )
    out: list[str] = []
    for item in items:
        tag = re.sub(r"[^\w\-]", "", str(item).strip().lstrip("#"))[:40]
        if tag and tag not in out:
            out.append(tag)
    return " ".join(out[:10])


def _fields(
    data: Mapping[str, Any],
    imported: Mapping[str, Any] | None = None,
    defaults: bool = False,
) -> dict[str, Any]:
    """Only the campaign fields a person may set, each cleaned. Raises ValueError on nonsense.

    With `defaults`, every column a new row needs is present; without it (an edit), only the fields the
    person actually sent are returned, so an edit never blanks something it did not mention.
    """
    values: dict[str, Any] = {}
    if imported is not None:
        values.update(
            name=_text(imported.get("title"), 120) or "Campaign",
            brand=_text(imported.get("brand"), 120),
            url=_url(imported.get("url")),
            rate=max(0.0, min(1_000_000.0, _num(imported.get("rate")))),
            budget=max(0.0, min(1_000_000_000.0, _num(imported.get("budget")))),
            brief=_multiline(imported.get("brief") or imported.get("about"), 5000),
            imported_id=public_key(imported.get("id")),
        )

    if "name" in data:
        name = _text(data.get("name"), 120)
        if not name:
            raise ValueError("Give the campaign a name.")
        values["name"] = name
    elif imported is None and defaults:
        raise ValueError("Give the campaign a name.")
    if "brand" in data:
        values["brand"] = _text(data.get("brand"), 120)
    if "url" in data:
        values["url"] = _url(data.get("url"))
    if "rate" in data:
        values["rate"] = _input_number(data.get("rate"), "Rate", 1_000_000.0)
    if "budget" in data:
        values["budget"] = _input_number(data.get("budget"), "Budget", 1_000_000_000.0)
    if "brief" in data:
        values["brief"] = _multiline(data.get("brief"), 5000)
    if "hashtags" in data:
        values["hashtags"] = _hashtags(data.get("hashtags"))
    if "suggested_sources" in data:
        values["suggested_sources"] = json.dumps(
            _suggested_sources(data.get("suggested_sources"), strict=True)
        )
    if "allowed_channels" in data:
        values["allowed_channels"] = json.dumps(
            _allowed_channels(data.get("allowed_channels"))
        )
    if "color" in data:
        values["color"] = int(_input_number(data.get("color"), "Color", 5.0))
    if "ready" in data:
        if not isinstance(data["ready"], bool):
            raise ValueError("Ready must be on or off.")
        values["ready"] = data["ready"]
    if defaults:
        values.setdefault("brand", "")
        values.setdefault("url", "")
        values.setdefault("rate", 0.0)
        values.setdefault("budget", 0.0)
        values.setdefault("brief", "")
        values.setdefault("hashtags", "")
        values.setdefault("suggested_sources", "[]")
        values.setdefault("allowed_channels", "[]")
        values.setdefault("color", 0)
        values.setdefault("ready", False)
        values.setdefault("logo", "")
        values.setdefault("imported_id", "")
    return values


def own_create(
    data: Mapping[str, Any], imported: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Create one of the person's own campaigns, optionally copying a public one."""
    values = _fields(data, imported, defaults=True)
    now = time.time()
    t = db.campaigns
    key = ""
    for _attempt in range(6):
        candidate = secrets.token_hex(4)
        try:
            with db.engine.begin() as c:
                c.execute(
                    t.insert().values(
                        user_id=ctx.uid(),
                        key=candidate,
                        created_at=now,
                        updated_at=now,
                        **values,
                    )
                )
            key = candidate
            break
        except IntegrityError:
            continue
    if not key:
        raise ValueError("Couldn't save that campaign. Try again.")
    ctx.bump()
    saved = get_own(key)
    if saved is None:
        raise ValueError("Couldn't save that campaign. Try again.")
    return saved


def own_update(key: str, data: Mapping[str, Any]) -> dict[str, Any]:
    with _write_lock:
        if _own_row(key) is None:
            raise NotFound(key)
        values = _fields(data)
        t = db.campaigns
        with db.engine.begin() as c:
            c.execute(
                t.update()
                .where(t.c.user_id == ctx.uid(), t.c.key == str(key))
                .values(**values, updated_at=time.time())
            )
        ctx.bump()
        saved = get_own(key)
        if saved is None:
            raise NotFound(key)
        return saved


_HEX_CHARS = {ch: ch for ch in "0123456789abcdef"}
_ALLOWED_CLIP_EXTS = {".mp4": ".mp4", ".mov": ".mov", ".webm": ".webm"}


def _clean_own_key(key: Any) -> str:
    """Validate and reconstruct an 8-hex campaign key from fixed character constants."""
    raw = str(key or "").strip().lower()
    if not OWN_KEY_RE.fullmatch(raw):
        raise NotFound(key)
    return "".join(_HEX_CHARS[ch] for ch in raw)


def _clean_sub_id(sub_id: Any) -> str:
    """Validate and reconstruct a submission id from fixed character constants."""
    raw = str(sub_id or "").strip().lower()
    if not SUBMISSION_ID_RE.fullmatch(raw):
        raise NotFound(sub_id)
    hex_part = raw[4:]
    return "sub_" + "".join(_HEX_CHARS[ch] for ch in hex_part)


def _safe_child_path(base_dir: Path, name: str, *, allow_symlink: bool = False) -> Path:
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / name).resolve(strict=False)
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError("Invalid path.") from exc
    if not allow_symlink and candidate.is_symlink():
        raise ValueError("Symlinks are not allowed.")
    return candidate


def _campaign_files(key: str) -> list[Path]:
    try:
        key_str = _clean_own_key(key)
    except NotFound:
        return []
    folder = _logo_folder(create=False)
    out: list[Path] = []
    for ext in LOGOS:
        try:
            candidate = _safe_child_path(folder, f"{key_str}.{ext}")
        except ValueError:
            continue
        if candidate.is_file():
            out.append(candidate)
    return out


def _submission_folder(key: str, create: bool = True) -> Path:
    key_str = _clean_own_key(key)
    base = _logo_folder(create=create)
    camp_dir = _safe_child_path(base, key_str)
    sub_dir = _safe_child_path(camp_dir, "submissions")
    if create:
        sub_dir.mkdir(parents=True, exist_ok=True)
    return sub_dir


def own_delete(key: str) -> bool:
    with _write_lock:
        if _own_row(key) is None:
            return False
        key_str = _clean_own_key(key)
        # Resolve the permitted file paths before removing the record. Never use a broad key.* glob.
        files = _campaign_files(key_str)
        try:
            camp_dir = _safe_child_path(_logo_folder(create=False), key_str)
        except ValueError:
            camp_dir = None
        for creator in creators.all_creators():
            keys = [str(item) for item in creator.get("campaign_keys", [])]
            current = str(creator.get("campaign_use") or "")
            if key_str in keys or current == key_str:
                creators.update(
                    str(creator["id"]),
                    {
                        "campaign_keys": [item for item in keys if item != key_str],
                        "campaign_use": "" if current == key_str else current,
                    },
                )
        t = db.campaigns
        st = db.campaign_submissions
        mt = db.campaign_memberships
        lt = db.campaign_ledger
        with db.engine.begin() as c:
            c.execute(
                st.delete().where(
                    st.c.user_id == ctx.uid(), st.c.campaign_key == key_str
                )
            )
            c.execute(
                mt.delete().where(
                    mt.c.user_id == ctx.uid(), mt.c.campaign_key == key_str
                )
            )
            c.execute(
                lt.delete().where(
                    lt.c.user_id == ctx.uid(), lt.c.campaign_key == key_str
                )
            )
            c.execute(t.delete().where(t.c.user_id == ctx.uid(), t.c.key == key_str))
        # A busy/locked file must not turn a committed deletion into an apparent failure.
        for path in files:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                # Best-effort cleanup: keep deletion successful, but do not hide filesystem failures.
                print(f"campaign cleanup warning: failed to remove {path}: {exc}")
        if camp_dir is not None and camp_dir.is_dir() and not camp_dir.is_symlink():
            shutil.rmtree(camp_dir, ignore_errors=True)
        ctx.bump()
        return True


# ------------------------------------------------------------------ logo


def sniff_logo(data: bytes) -> tuple[str, str]:
    """The extension and media type of an uploaded picture, from its first bytes (never its name)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    raise ValueError("That picture needs to be a JPG, PNG, WEBP or GIF.")


def _logo_folder(create: bool = True) -> Path:
    root = Path(config.user_dir(ctx.uid())).resolve()
    folder = root / "campaigns"
    if folder.is_symlink() or folder.resolve().parent != root:
        raise ValueError("Invalid campaign logo folder.")
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def _logo_room(size: int, replaced: int) -> None:
    from . import load, storage

    if load.disk_full():
        raise StorageFull(storage.full_message())
    root = Path(config.user_dir(ctx.uid())).resolve()
    total = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        folder = Path(parent)
        dirs[:] = [name for name in dirs if not (folder / name).is_symlink()]
        for name in files:
            path = folder / name
            if path.is_symlink():
                continue
            try:
                total += path.stat().st_size
            except OSError:
                pass
    if total - replaced + size > config.MAX_USER_GB * 1e9:
        raise StorageFull(
            "Your storage is full. Delete some older videos to make room."
        )


def set_logo(key: str, data: bytes) -> dict[str, Any]:
    with _write_lock:
        key_str = _clean_own_key(key)
        if _own_row(key_str) is None:
            raise NotFound(key)
        if not data:
            raise ValueError("That file is empty.")
        if len(data) > config.MAX_LOGO_MB * 1024 * 1024:
            raise ValueError(
                f"That picture is too big. The limit is {config.MAX_LOGO_MB} MB."
            )
        ext, _mime = sniff_logo(data)
        folder = _logo_folder()
        target = _safe_child_path(folder, f"{key_str}.{ext}")
        old_files = _campaign_files(key_str)
        replaced = sum(path.stat().st_size for path in old_files if path.is_file())
        _logo_room(len(data), replaced)
        temporary: list[Path] = []
        backup: Path | None = None
        installed = False
        try:
            # Start on the configured short path, then stage beside the target: os.replace is only
            # guaranteed atomic on the same filesystem (the data folder may be on another drive).
            with tempfile.NamedTemporaryFile(
                prefix="logo-", suffix=f".{ext}", dir=config.TMP_DIR, delete=False
            ) as handle:
                tmp = Path(handle.name)
                temporary.append(tmp)
                handle.write(data)
            with tempfile.NamedTemporaryFile(
                prefix=".campaign-logo-", suffix=".tmp", dir=folder, delete=False
            ) as handle:
                staged = Path(handle.name)
                temporary.append(staged)
            shutil.copyfile(tmp, staged)
            if target.exists():
                with tempfile.NamedTemporaryFile(
                    prefix=".campaign-logo-", suffix=".bak", dir=folder, delete=False
                ) as handle:
                    backup = Path(handle.name)
                    temporary.append(backup)
                shutil.copyfile(target, backup)
            os.replace(staged, target)
            installed = True
            t = db.campaigns
            with db.engine.begin() as c:
                result = c.execute(
                    t.update()
                    .where(t.c.user_id == ctx.uid(), t.c.key == key_str)
                    .values(logo=target.name, updated_at=time.time())
                )
                if result.rowcount == 0:
                    raise NotFound(key)
        except BaseException:
            if installed:
                if backup is not None:
                    os.replace(backup, target)
                else:
                    target.unlink(missing_ok=True)
            raise
        finally:
            for path in temporary:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    # Best-effort temp cleanup; do not mask an earlier exception.
                    pass
        # Only discard the old extension after the database points to the installed file.
        for other in old_files:
            if other != target:
                try:
                    other.unlink(missing_ok=True)
                except OSError:
                    # Best-effort cleanup; ignore filesystem errors.
                    pass
        ctx.bump()
        saved = get_own(key_str)
        if saved is None:
            raise NotFound(key)
        return saved


def logo_file(key: str) -> tuple[Path, str] | None:
    """(path, media type) of this campaign's logo, or None. Raises NotFound for another person's key."""
    key_str = _clean_own_key(key)
    row = _own_row(key_str)
    if row is None:
        raise NotFound(key)
    name = str(row.logo or "")
    if name not in {f"{key_str}.{ext}" for ext in LOGOS}:
        return None
    path = _safe_child_path(_logo_folder(create=False), name)
    if not path.is_file():
        return None
    return path, LOGOS[path.suffix.lstrip(".")]


# ------------------------------------------------------------------ using a campaign


def use(key: str, creator_id: str) -> dict[str, Any]:
    """Attach a campaign to a streamer and make it the one new videos and recordings use."""
    with _write_lock:
        row = _own_row(key)
        if row is None:
            raise NotFound(key)
        creator = creators.get(creator_id)
        if not creator:
            raise NotFound(creator_id)
        current = list(
            dict.fromkeys(str(k) for k in (creator.get("campaign_keys") or []))
        )[:8]
        if str(key) not in current:
            current = (current + [str(key)])[-8:]
        updated = creators.update(
            creator_id, {"campaign_keys": current, "campaign_use": str(key)}
        )
        return {"campaign": _row_to_campaign(row), "creator": updated}


def usage(key: str) -> dict[str, Any]:
    """Who and what uses this campaign: streamers it is attached to, and videos/recordings carrying it."""
    from . import jobs

    if _own_row(key) is None:
        raise NotFound(key)
    key = str(key)
    linked = [
        {
            "id": str(c.get("id") or ""),
            "name": str(c.get("name") or c.get("id") or ""),
            "current": str(c.get("campaign_use") or "") == key,
        }
        for c in creators.all_creators()
        if key in [str(k) for k in (c.get("campaign_keys") or [])]
    ]
    videos: list[dict[str, Any]] = []
    recordings: list[dict[str, Any]] = []
    for job in jobs.list_jobs():
        options_value = job.get("options")
        options: Mapping[str, Any] = (
            options_value if isinstance(options_value, Mapping) else {}
        )
        campaign_value = options.get("campaign")
        campaign: Mapping[str, Any] = (
            campaign_value if isinstance(campaign_value, Mapping) else {}
        )
        if str(campaign.get("key") or "") != key:
            continue
        item = {
            "id": str(job.get("id") or ""),
            "title": str(job.get("title") or "")[:120],
        }
        (recordings if job.get("kind") == "live" else videos).append(item)
    return {
        "campaign": key,
        "creators": linked,
        "videos": videos[:50],
        "recordings": recordings[:50],
    }


# ------------------------------------------------------------------ clip generation & submissions


def _resolve_or_import_own(key: str) -> dict[str, Any]:
    """Return the user's own campaign for `key`, auto-importing a public UUID once if needed."""
    cleaned = str(key or "").strip().lower()
    saved = get_own(cleaned)
    if saved is not None:
        return saved
    pub = public_key(cleaned)
    if not pub:
        raise NotFound(key)
    t = db.campaigns
    with db.engine.connect() as c:
        existing = c.execute(
            sa.select(t).where(t.c.user_id == ctx.uid(), t.c.imported_id == pub)
        ).first()
    if existing is not None:
        return _row_to_campaign(existing)
    if OWN_KEY_RE.fullmatch(cleaned):
        try:
            known = any(str(row.get("id")) == cleaned for row in listing())
        except Unavailable as e:
            raise NotFound(key) from e
        if not known:
            raise NotFound(key)
    imported = detail(pub)
    return own_create({}, imported=imported)


def _clean_platform(value: Any) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    if raw == "twitter":
        raw = "x"
    if raw not in SUBMISSION_PLATFORMS:
        raise ValueError("Choose a supported platform (youtube, instagram, tiktok).")
    return raw


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).isoformat().replace("+00:00", "Z")


def _default_requirements(campaign: Mapping[str, Any]) -> dict[str, Any]:
    raw_tags = campaign.get("hashtags")
    tags = [str(tag) for tag in raw_tags] if isinstance(raw_tags, (list, tuple)) else []
    return {
        "min_duration_sec": 15,
        "max_duration_sec": 60,
        "aspect_ratio": "9:16",
        "required_hashtags": tags,
    }


def _submission_video_url(row: Any) -> str:
    from . import jobs

    source_kind = str(getattr(row, "source_kind", "") or "upload")
    if source_kind == "upload" and getattr(row, "file_name", None):
        return f"/api/campaigns/{row.campaign_key}/submissions/{row.id}/video"
    job_id = getattr(row, "job_id", None)
    clip_id = getattr(row, "clip_id", None)
    if job_id and clip_id:
        try:
            job = jobs.get(str(job_id))
            if job:
                clip = next(
                    (
                        c
                        for c in (job.get("clips") or [])
                        if str(c.get("id")) == str(clip_id)
                    ),
                    None,
                )
                clip_file = str((clip or {}).get("file") or "").strip()
                if clip_file:
                    if clip_file.startswith(("/", "http")):
                        return clip_file
                    return f"/media/{job_id}/{clip_file}"
        except (KeyError, TypeError, ValueError, AttributeError, OSError):
            return ""
    return ""


def _submission_to_dict(row: Any) -> dict[str, Any]:
    updated_raw = getattr(row, "updated_at", None) or getattr(row, "created_at", 0)
    earnings_status = str(getattr(row, "earnings_status", None) or "estimated")
    earnings_source = str(getattr(row, "earnings_source", None) or "manual")
    raw_duration = getattr(row, "duration", None)
    duration = round(_num(raw_duration), 2) if raw_duration is not None else None
    width = int(_num(row.width)) if row.width is not None else None
    height = int(_num(row.height)) if row.height is not None else None
    return {
        "id": str(row.id),
        "campaign_key": str(row.campaign_key),
        "source_kind": str(row.source_kind),
        "job_id": str(row.job_id) if row.job_id else None,
        "clip_id": str(row.clip_id) if row.clip_id else None,
        "video_url": _submission_video_url(row),
        "status": str(row.status),
        "earnings_status": earnings_status,
        "earnings_source": earnings_source,
        "platform": str(row.platform) if row.platform else None,
        "post_url": str(row.post_url) if row.post_url else None,
        "source_url": str(row.source_url) if row.source_url else None,
        "width": width,
        "height": height,
        "duration": duration,
        "views": int(_num(row.views)),
        "estimated_cents": int(_num(row.estimated_cents)),
        "created_at": _iso_utc(_num(row.created_at)),
        "updated_at": _iso_utc(_num(updated_raw)),
    }


def _derive_membership_status(sub_rows: list[Any]) -> str:
    if not sub_rows:
        return "joined"
    if any(str(getattr(r, "earnings_status", "") or "") == "paid" for r in sub_rows):
        return "paid"
    if any(
        str(r.status or "") == "verified"
        or str(getattr(r, "earnings_status", "") or "") == "payable"
        for r in sub_rows
    ):
        return "approved"
    return "submitted"


def _ensure_membership(conn: Any, camp_key: str, now: float) -> Any:
    mt = db.campaign_memberships
    existing = conn.execute(
        sa.select(mt).where(mt.c.user_id == ctx.uid(), mt.c.campaign_key == camp_key)
    ).first()
    if existing is not None:
        return existing
    mem_id = f"mem_{secrets.token_hex(6)}"
    conn.execute(
        mt.insert().values(
            id=mem_id,
            user_id=ctx.uid(),
            campaign_key=camp_key,
            status="joined",
            joined_at=now,
            updated_at=now,
        )
    )
    return conn.execute(sa.select(mt).where(mt.c.id == mem_id)).first()


def _sync_membership_status(conn: Any, camp_key: str, *, create: bool = False) -> None:
    mt = db.campaign_memberships
    st = db.campaign_submissions
    now = time.time()
    mem = conn.execute(
        sa.select(mt).where(mt.c.user_id == ctx.uid(), mt.c.campaign_key == camp_key)
    ).first()
    if mem is None:
        if not create:
            return
        mem = _ensure_membership(conn, camp_key, now)
    sub_rows = conn.execute(
        sa.select(st).where(st.c.user_id == ctx.uid(), st.c.campaign_key == camp_key)
    ).all()
    next_status = _derive_membership_status(list(sub_rows))
    if str(mem.status) != next_status:
        conn.execute(
            mt.update()
            .where(mt.c.id == mem.id)
            .values(status=next_status, updated_at=now)
        )


def _membership_map() -> dict[str, dict[str, Any]]:
    mt = db.campaign_memberships
    st = db.campaign_submissions
    with db.engine.connect() as c:
        mem_rows = c.execute(sa.select(mt).where(mt.c.user_id == ctx.uid())).all()
        if not mem_rows:
            return {}
        sub_rows = c.execute(
            sa.select(st.c.campaign_key, st.c.status, st.c.earnings_status).where(
                st.c.user_id == ctx.uid()
            )
        ).all()
    by_key: dict[str, list[Any]] = {}
    for row in sub_rows:
        by_key.setdefault(str(row.campaign_key), []).append(row)
    out: dict[str, dict[str, Any]] = {}
    for row in mem_rows:
        key = str(row.campaign_key)
        subs = by_key.get(key, [])
        out[key] = {
            "status": str(row.status or _derive_membership_status(subs)),
            "joined_at": _iso_utc(float(row.joined_at)),
            "submission_count": len(subs),
        }
    return out


def _membership_detail(camp_key: str) -> dict[str, Any] | None:
    mt = db.campaign_memberships
    st = db.campaign_submissions
    with db.engine.connect() as c:
        mem = c.execute(
            sa.select(mt).where(
                mt.c.user_id == ctx.uid(), mt.c.campaign_key == camp_key
            )
        ).first()
        if mem is None:
            return None
        sub_rows = c.execute(
            sa.select(st)
            .where(st.c.user_id == ctx.uid(), st.c.campaign_key == camp_key)
            .order_by(st.c.created_at.desc())
        ).all()
    return {
        "status": str(mem.status or _derive_membership_status(list(sub_rows))),
        "joined_at": _iso_utc(float(mem.joined_at)),
        "submissions": [_submission_to_dict(r) for r in sub_rows],
    }


def join_campaign(key: str, *, auto_import: bool = True) -> dict[str, Any]:
    """Join a campaign (auto-importing a public campaign into own campaigns when requested)."""
    with _write_lock:
        campaign: dict[str, Any] | None
        if auto_import:
            campaign = _resolve_or_import_own(key)
        else:
            campaign = get_own(str(key).strip().lower())
            if campaign is None:
                raise NotFound(key)
        camp_key = str(campaign["key"])
        now = time.time()
        with db.engine.begin() as c:
            _ensure_membership(c, camp_key, now)
            _sync_membership_status(c, camp_key, create=False)
        ctx.bump()
        membership = _membership_detail(camp_key)
        return {
            "campaign_key": camp_key,
            "campaign": {
                **campaign,
                "membership": membership,
                "requirements": _default_requirements(campaign),
            },
            "membership": membership,
        }


def leave_campaign(key: str) -> None:
    """Leave a campaign when no clips have been submitted yet."""
    with _write_lock:
        cleaned = str(key or "").strip().lower()
        camp = get_own(cleaned)
        if camp is None:
            pub = public_key(cleaned)
            if pub:
                t = db.campaigns
                with db.engine.connect() as c:
                    existing = c.execute(
                        sa.select(t.c.key).where(
                            t.c.user_id == ctx.uid(), t.c.imported_id == pub
                        )
                    ).first()
                if existing is not None:
                    camp = get_own(str(existing.key))
        if camp is None:
            raise NotFound(key)
        camp_key = str(camp["key"])
        mt = db.campaign_memberships
        st = db.campaign_submissions
        with db.engine.begin() as c:
            mem = c.execute(
                sa.select(mt).where(
                    mt.c.user_id == ctx.uid(), mt.c.campaign_key == camp_key
                )
            ).first()
            if mem is None:
                raise NotFound(key)
            sub_count = c.execute(
                sa.select(sa.func.count())
                .select_from(st)
                .where(st.c.user_id == ctx.uid(), st.c.campaign_key == camp_key)
            ).scalar_one()
            if int(sub_count or 0) > 0:
                raise Conflict("You can't leave this campaign after submitting clips.")
            c.execute(mt.delete().where(mt.c.id == mem.id))
        ctx.bump()


def start_clip_job(
    key: str,
    body: Mapping[str, Any],
    *,
    enqueue: bool = True,
) -> dict[str, Any]:
    """Queue a VOD or bounded live clip-generation job linked to a campaign."""
    from . import jobs

    with _write_lock:
        campaign = _resolve_or_import_own(key)
        raw_source_id = str(body.get("source_id") or "").strip()
        matched_source: dict[str, Any] | None = None
        if raw_source_id:
            for item in campaign.get("suggested_sources") or []:
                if str(item.get("id") or "") == raw_source_id:
                    matched_source = item
                    break
        raw_url = body.get("source_url") or (
            matched_source.get("url") if matched_source else ""
        )
        source_url = _url(raw_url)
        if not source_url:
            raise ValueError("Provide a source_url or a valid suggested source_id.")
        if not media.site_allowed(source_url):
            raise ValueError("Source links must be from a supported site.")

        raw_mode = (
            str(
                body.get("mode")
                or (matched_source.get("kind") if matched_source else "vod")
            )
            .strip()
            .lower()
        )
        if raw_mode not in ("vod", "live"):
            raise ValueError("mode must be 'vod' or 'live'.")

        platform = _infer_source_platform(
            body.get("platform")
            or (matched_source.get("platform") if matched_source else ""),
            source_url,
        )
        raw_creator_id = str(body.get("creator_id") or "").strip() or None
        creator_obj = creators.get(raw_creator_id) if raw_creator_id else None

        clip_count_raw = body.get("clip_count")
        if clip_count_raw is None:
            clip_count = 4
        else:
            if isinstance(clip_count_raw, bool):
                raise ValueError("clip_count must be a whole number.")
            clip_count = max(1, min(int(clip_count_raw), 20))

        auto_raw = body.get("auto_submit")
        if isinstance(auto_raw, Mapping):
            auto_enabled = bool(auto_raw.get("enabled"))
            top_n = max(1, min(int(auto_raw.get("top_n") or clip_count), 10))
        else:
            auto_enabled = bool(auto_raw)
            top_n = max(1, min(clip_count, 10))

        campaign_opt: dict[str, Any] = {
            "key": campaign["key"],
            "title": campaign["title"],
            "brand": campaign["brand"],
            "hashtags": campaign["hashtags"],
            "source_url": source_url,
            "source_platform": platform,
            "mode": raw_mode,
            "creator_id": raw_creator_id,
            "auto_submit": {
                "enabled": auto_enabled,
                "top_n": top_n,
                "min_status": "done",
            },
        }
        source: dict[str, Any] = {
            "type": "url",
            "url": source_url,
            "name": (
                str(matched_source.get("label") or "")
                if matched_source
                else campaign["title"]
            )
            or campaign["title"],
        }
        if raw_mode == "live":
            cap_raw = body.get("max_live_seconds") or body.get("duration_sec") or 300
            if isinstance(cap_raw, bool):
                raise ValueError("max_live_seconds must be a whole number.")
            cap_sec = max(30, min(int(cap_raw), 14400))
            campaign_opt["max_live_seconds"] = cap_sec
            source["is_live"] = True
            source["live_window_sec"] = cap_sec

        options: dict[str, Any] = {
            "max_clips": clip_count,
            "campaign": campaign_opt,
        }
        job = jobs.create(
            source,
            options,
            enqueue=enqueue,
            creator=str(creator_obj["id"]) if creator_obj else None,
            kind="live" if raw_mode == "live" else "video",
        )
        ctx.bump()
        return {
            "job_id": str(job["id"]),
            "status": str(job["status"]),
            "campaign_key": campaign["key"],
            "mode": raw_mode,
            "auto_submit": auto_enabled,
        }


def _parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    raise ValueError("Expected true or false.")


def create_submission_from_upload(
    key: str,
    filename: str,
    data: bytes,
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate, probe, store and record a directly uploaded campaign clip."""
    from . import jobs

    info_meta = meta or {}
    with _write_lock:
        campaign = _resolve_or_import_own(key)
        camp_key = str(campaign["key"])
        if not data:
            raise ValueError("That clip file is empty.")
        max_bytes = config.MAX_CLIP_MB * 1024 * 1024
        if len(data) > max_bytes:
            raise ValueError(
                f"That clip is too big. The limit is {config.MAX_CLIP_MB} MB."
            )
        ext = Path(filename or "clip.mp4").suffix.lower()
        if ext not in CLIP_EXTS:
            raise ValueError("Upload an .mp4, .mov, or .webm clip.")

        platform = _clean_platform(info_meta.get("platform"))
        post_url = _url(info_meta.get("post_url")) or None
        source_url = _url(info_meta.get("source_url")) or None
        render_vertical = _parse_bool(info_meta.get("render_vertical"), default=False)

        _logo_room(len(data), 0)
        folder = _submission_folder(camp_key, create=True)
        sub_id = f"sub_{secrets.token_hex(6)}"
        target = _safe_child_path(folder, f"{sub_id}{ext}")

        temporary: list[Path] = []
        installed = False
        probed: dict[str, Any]
        try:
            with tempfile.NamedTemporaryFile(
                prefix="clip-", suffix=ext, dir=config.TMP_DIR, delete=False
            ) as handle:
                tmp = Path(handle.name)
                temporary.append(tmp)
                handle.write(data)
            try:
                probed = media.probe(tmp)
            except Exception as e:
                raise ValueError(
                    "Couldn't read that clip. Make sure it is a valid video with audio."
                ) from e

            with tempfile.NamedTemporaryFile(
                prefix=".sub-", suffix=".tmp", dir=folder, delete=False
            ) as handle:
                staged = Path(handle.name)
                temporary.append(staged)
            shutil.copyfile(tmp, staged)
            os.replace(staged, target)
            installed = True

            job_id: str | None = None
            status = "draft"
            if render_vertical:
                job = jobs.create(
                    {
                        "type": "file",
                        "path": str(target),
                        "name": _text(Path(filename or "clip").stem, 120) or "Clip",
                    },
                    {
                        "aspectRatio": "9:16",
                        "campaign": {
                            "key": camp_key,
                            "title": campaign["title"],
                            "brand": campaign["brand"],
                            "hashtags": campaign["hashtags"],
                            "source_url": source_url,
                            "source_platform": platform,
                            "mode": "vod",
                            "auto_submit": {
                                "enabled": False,
                                "top_n": 1,
                                "min_status": "done",
                            },
                        },
                    },
                    enqueue=True,
                    kind="video",
                )
                job_id = str(job["id"])
                status = "processing"

            now = time.time()
            st = db.campaign_submissions
            with db.engine.begin() as c:
                c.execute(
                    st.insert().values(
                        id=sub_id,
                        user_id=ctx.uid(),
                        campaign_key=camp_key,
                        source_kind="upload",
                        job_id=job_id,
                        clip_id=None,
                        file_name=target.name,
                        source_url=source_url,
                        platform=platform,
                        post_url=post_url,
                        status=status,
                        render_vertical=render_vertical,
                        width=int(probed.get("width") or 0) or None,
                        height=int(probed.get("height") or 0) or None,
                        duration=float(probed.get("duration") or 0.0) or None,
                        views=0,
                        estimated_cents=0,
                        created_at=now,
                        updated_at=now,
                    )
                )
                _sync_membership_status(c, camp_key, create=True)
                row = c.execute(sa.select(st).where(st.c.id == sub_id)).first()
            ctx.bump()
            if row is None:
                raise ValueError("Couldn't save that submission. Try again.")
            return _submission_to_dict(row)
        except BaseException:
            if installed:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    # Best-effort cleanup; ignore filesystem errors.
                    pass
            raise
        finally:
            for path in temporary:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    # Best-effort cleanup; ignore filesystem errors.
                    pass


def create_submission_from_job(
    key: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach an existing rendered clip from one of the user's jobs to a campaign."""
    from . import jobs

    with _write_lock:
        campaign = _resolve_or_import_own(key)
        camp_key = str(campaign["key"])
        source_kind = str(body.get("source_kind") or "job_clip").strip().lower()
        if source_kind not in ("job_clip", "auto"):
            raise ValueError("source_kind must be 'job_clip' or 'auto'.")
        job_id = str(body.get("job_id") or "").strip()
        clip_id = str(body.get("clip_id") or "").strip()
        if not job_id or not clip_id:
            raise ValueError("Provide both job_id and clip_id.")

        job = jobs.get(job_id)
        if not job:
            raise NotFound(job_id)
        clip = next(
            (c for c in (job.get("clips") or []) if str(c.get("id")) == clip_id),
            None,
        )
        if not clip:
            raise NotFound(clip_id)
        if str(clip.get("status") or "") != "done":
            raise ValueError("Only finished clips can be attached to a campaign.")

        platform = _clean_platform(body.get("platform"))
        post_url = _url(body.get("post_url")) or None
        raw_source_url = body.get("source_url") or (job.get("source") or {}).get("url")
        source_url = _url(raw_source_url) or None

        st = db.campaign_submissions
        with db.engine.begin() as c:
            existing = c.execute(
                sa.select(st).where(
                    st.c.user_id == ctx.uid(),
                    st.c.campaign_key == camp_key,
                    st.c.job_id == job_id,
                    st.c.clip_id == clip_id,
                )
            ).first()
            if existing is not None:
                return _submission_to_dict(existing)
            sub_id = f"sub_{secrets.token_hex(6)}"
            now = time.time()
            dur = None
            if clip.get("duration") is not None:
                dur = float(clip["duration"])
            elif clip.get("start") is not None and clip.get("end") is not None:
                dur = max(0.0, float(clip["end"]) - float(clip["start"]))
            c.execute(
                st.insert().values(
                    id=sub_id,
                    user_id=ctx.uid(),
                    campaign_key=camp_key,
                    source_kind=source_kind,
                    job_id=job_id,
                    clip_id=clip_id,
                    file_name=None,
                    source_url=source_url,
                    platform=platform,
                    post_url=post_url,
                    status="draft",
                    render_vertical=False,
                    width=int(clip["width"]) if clip.get("width") else None,
                    height=int(clip["height"]) if clip.get("height") else None,
                    duration=dur,
                    views=0,
                    estimated_cents=0,
                    created_at=now,
                    updated_at=now,
                )
            )
            _sync_membership_status(c, camp_key, create=True)
            row = c.execute(sa.select(st).where(st.c.id == sub_id)).first()
        ctx.bump()
        if row is None:
            raise ValueError("Couldn't save that submission. Try again.")
        return _submission_to_dict(row)


def _parse_twitch_duration(raw: str) -> int:
    total = 0
    for amount, unit in re.findall(r"(\d+)([hms])", raw.lower()):
        n = int(amount)
        if unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        else:
            total += n
    return total


def _fetch_channel_streams(platform: str, channel_id: str) -> list[dict[str, Any]]:
    """Fetch live streams and recent VODs for a single approved channel.

    Uses offline fixtures when `config.FIXTURES` is set, otherwise YouTube Data API /
    Twitch Helix when credentials are configured. Safe to cache globally via `cache.shared()`.
    """
    plat = platform.lower().strip()
    cid = channel_id.strip()

    fixture = _fixture_text("campaign_streams.json")
    if fixture is not None:
        try:
            payload = json.loads(fixture)
        except ValueError:
            return []
        channels = payload.get("channels") if isinstance(payload, Mapping) else {}
        if isinstance(channels, Mapping):
            rows = (
                channels.get(f"{plat}:{cid.lower()}")
                or channels.get(f"{plat}:{cid}")
                or channels.get(cid)
            )
            if isinstance(rows, list):
                return [dict(r) for r in rows if isinstance(r, Mapping)]
        items = payload.get("streams") if isinstance(payload, Mapping) else None
        if isinstance(items, list):
            return [
                dict(r)
                for r in items
                if isinstance(r, Mapping)
                and str(r.get("platform") or "").lower() == plat
                and str(r.get("channel_id") or "").lower() == cid.lower()
            ]
        return []

    if plat == "youtube" and config.YOUTUBE_API_KEY:
        try:
            params: dict[str, str] = {
                "part": "snippet",
                "type": "video",
                "maxResults": "6",
                "order": "date",
                "key": config.YOUTUBE_API_KEY,
            }
            if cid.startswith("UC"):
                params["channelId"] = cid
            else:
                params["q"] = cid.lstrip("@")
            resp = httpx.get(
                "https://www.googleapis.com/youtube/v3/search",
                params=params,
                timeout=12,
            )
            if resp.status_code == 200:
                data = resp.json()
                out: list[dict[str, Any]] = []
                for item in data.get("items") or []:
                    vid = str(((item.get("id") or {}).get("videoId")) or "").strip()
                    snip = item.get("snippet") or {}
                    if not vid:
                        continue
                    live = str(snip.get("liveBroadcastContent") or "") == "live"
                    thumb = str(
                        (
                            ((snip.get("thumbnails") or {}).get("medium") or {}).get(
                                "url"
                            )
                        )
                        or ""
                    )
                    out.append(
                        {
                            "id": f"yt:{vid}",
                            "platform": "youtube",
                            "channel_id": cid,
                            "channel_name": _text(snip.get("channelTitle") or cid, 80),
                            "title": _text(snip.get("title") or vid, 160),
                            "url": f"https://www.youtube.com/watch?v={vid}",
                            "thumb": _image(thumb, 320),
                            "is_live": live,
                            "viewers": 0,
                            "duration_sec": 0,
                            "published_at": str(snip.get("publishedAt") or ""),
                        }
                    )
                return out
        except (httpx.HTTPError, OSError, ValueError):
            return []

    if plat == "twitch" and config.TWITCH_CLIENT_ID and config.TWITCH_CLIENT_SECRET:
        try:
            token = cache.shared(
                "twitch:app_token",
                3600,
                lambda: (
                    httpx.post(
                        "https://id.twitch.tv/oauth2/token",
                        data={
                            "client_id": config.TWITCH_CLIENT_ID,
                            "client_secret": config.TWITCH_CLIENT_SECRET,
                            "grant_type": "client_credentials",
                        },
                        timeout=10,
                    )
                    .json()
                    .get("access_token", "")
                ),
                stale_ok=False,
            )
            if token:
                headers = {
                    "Client-Id": config.TWITCH_CLIENT_ID,
                    "Authorization": f"Bearer {token}",
                }
                out = []
                s_resp = httpx.get(
                    "https://api.twitch.tv/helix/streams",
                    params={"user_login": cid.lower()},
                    headers=headers,
                    timeout=10,
                )
                if s_resp.status_code == 200:
                    for item in s_resp.json().get("data") or []:
                        thumb = (
                            str(item.get("thumbnail_url") or "")
                            .replace("{width}", "440")
                            .replace("{height}", "248")
                        )
                        out.append(
                            {
                                "id": f"tw_live:{item.get('id') or cid}",
                                "platform": "twitch",
                                "channel_id": cid.lower(),
                                "channel_name": _text(item.get("user_name") or cid, 80),
                                "title": _text(item.get("title") or cid, 160),
                                "url": f"https://www.twitch.tv/{cid.lower()}",
                                "thumb": _image(thumb, 320),
                                "is_live": True,
                                "viewers": int(_num(item.get("viewer_count"))),
                                "duration_sec": 0,
                                "published_at": str(item.get("started_at") or ""),
                            }
                        )
                u_resp = httpx.get(
                    "https://api.twitch.tv/helix/users",
                    params={"login": cid.lower()},
                    headers=headers,
                    timeout=10,
                )
                users = (
                    (u_resp.json().get("data") or [])
                    if u_resp.status_code == 200
                    else []
                )
                if users:
                    uid = str(users[0].get("id") or "")
                    v_resp = httpx.get(
                        "https://api.twitch.tv/helix/videos",
                        params={"user_id": uid, "type": "archive", "first": "4"},
                        headers=headers,
                        timeout=10,
                    )
                    if v_resp.status_code == 200:
                        for item in v_resp.json().get("data") or []:
                            thumb = (
                                str(item.get("thumbnail_url") or "")
                                .replace("%{width}", "440")
                                .replace("%{height}", "248")
                            )
                            out.append(
                                {
                                    "id": f"tw_vod:{item.get('id')}",
                                    "platform": "twitch",
                                    "channel_id": cid.lower(),
                                    "channel_name": _text(
                                        item.get("user_name") or cid, 80
                                    ),
                                    "title": _text(item.get("title") or cid, 160),
                                    "url": str(
                                        item.get("url")
                                        or f"https://www.twitch.tv/videos/{item.get('id')}"
                                    ),
                                    "thumb": _image(thumb, 320),
                                    "is_live": False,
                                    "viewers": int(_num(item.get("view_count"))),
                                    "duration_sec": _parse_twitch_duration(
                                        str(item.get("duration") or "")
                                    ),
                                    "published_at": str(item.get("published_at") or ""),
                                }
                            )
                return out
        except (httpx.HTTPError, OSError, ValueError):
            return []

    return []


def get_campaign_streams(key: str) -> dict[str, Any]:
    """Fetch curated active live streams and recent VODs for a campaign's allowed channels.

    Deduplicates channel lookups globally in `cache.shared()` by `(platform, channel_id)`
    with a 5-minute TTL so concurrent users and overlapping campaigns share one upstream fetch.
    """
    camp = detail_for_user(key)
    channels: list[dict[str, Any]] = list(camp.get("allowed_channels") or [])
    streams: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    notes: list[str] = []

    for ch in channels:
        plat = str(ch.get("platform") or "").lower()
        cid = str(ch.get("id") or "").strip()
        if plat not in ("youtube", "twitch") or not cid:
            continue
        cache_key = f"channel_streams:{plat}:{cid.lower()}"

        def _load(p: str = plat, c: str = cid) -> list[dict[str, Any]]:
            return _fetch_channel_streams(p, c)

        try:
            items = cache.shared(cache_key, STREAMS_TTL, _load)
        except (Unavailable, httpx.HTTPError, OSError, ValueError):
            items = []
            notes.append(f"Could not refresh {plat} channel {cid}.")
        for item in items:
            sid = str(item.get("id") or item.get("url") or "")
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            streams.append(item)

    for src in camp.get("suggested_sources") or []:
        url = str(src.get("url") or "")
        if not url or url in seen_ids or any(s.get("url") == url for s in streams):
            continue
        seen_ids.add(url)
        streams.append(
            {
                "id": str(src.get("id") or url),
                "platform": str(src.get("platform") or "vod"),
                "channel_id": "",
                "channel_name": str(camp.get("brand") or ""),
                "title": _text(src.get("label") or url, 160),
                "url": url,
                "thumb": "",
                "is_live": str(src.get("kind") or "") == "live",
                "viewers": 0,
                "duration_sec": 0,
                "published_at": "",
            }
        )

    streams.sort(
        key=lambda s: (0 if s.get("is_live") else 1, -int(_num(s.get("viewers"))))
    )
    return {
        "campaign_key": str(camp.get("key") or key),
        "channels": channels,
        "streams": streams[:30],
        "notes": notes,
    }


def auto_submit_job_clips(job: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Attach the top finished clips from a completed job to its configured campaign.

    Validates minimum duration, audio presence (when known), and respects
    `review_before_submit` (default True), placing clips in `"ready"` ("Ready to Post").
    """
    options = job.get("options")
    camp = options.get("campaign") if isinstance(options, Mapping) else None
    if not isinstance(camp, Mapping):
        return []
    camp_key = str(camp.get("key") or "").strip()
    auto = camp.get("auto_submit")
    if isinstance(auto, bool):
        auto_enabled = auto
        auto_cfg: Mapping[str, Any] = {}
    elif isinstance(auto, Mapping):
        auto_enabled = bool(auto.get("enabled"))
        auto_cfg = auto
    else:
        return []
    if not camp_key or not auto_enabled:
        return []

    top_n = max(1, min(int(auto_cfg.get("top_n") or 3), 10))
    min_duration = max(0.0, _num(auto_cfg.get("min_duration_sec"), 0.0))
    require_audio = bool(auto_cfg.get("require_audio", True))
    review_before = bool(auto_cfg.get("review_before_submit", True))
    raw_targets = camp.get("target_platforms") or auto_cfg.get("target_platforms") or []
    target_platforms = [
        str(p).strip().lower()
        for p in (raw_targets if isinstance(raw_targets, (list, tuple)) else [])
        if str(p).strip().lower() in SUBMISSION_PLATFORMS
    ]
    default_platform = target_platforms[0] if target_platforms else None

    eligible: list[Mapping[str, Any]] = []
    for c in job.get("clips") or []:
        if not isinstance(c, Mapping):
            continue
        if str(c.get("status") or "") != "done" or c.get("rejected") or not c.get("id"):
            continue
        dur = c.get("duration")
        if dur is None and c.get("start") is not None and c.get("end") is not None:
            dur = max(0.0, _num(c.get("end")) - _num(c.get("start")))
        if min_duration > 0 and dur is not None and _num(dur) < min_duration:
            continue
        if require_audio and c.get("has_audio") is False:
            continue
        eligible.append(c)

    eligible.sort(key=lambda c: _num(c.get("score")), reverse=True)
    created: list[dict[str, Any]] = []
    uid = str(job.get("user") or "") or ctx.uid()
    with ctx.as_user(uid):
        for clip in eligible[:top_n]:
            payload: dict[str, Any] = {
                "source_kind": "auto",
                "job_id": str(job["id"]),
                "clip_id": str(clip["id"]),
            }
            if default_platform:
                payload["platform"] = default_platform
            sub = create_submission_from_job(camp_key, payload)
            if review_before and sub.get("status") == "draft":
                sub = update_submission(
                    camp_key,
                    str(sub["id"]),
                    {"status": "ready"},
                )
            created.append(sub)
    return created


def list_submissions(key: str) -> list[dict[str, Any]]:
    """List the active user's submissions for a campaign (own key or imported public UUID)."""
    cleaned = str(key or "").strip().lower()
    camp_key = cleaned if _own_row(cleaned) is not None else ""
    if not camp_key:
        if OWN_KEY_RE.fullmatch(cleaned):
            raise NotFound(key)
        pub = public_key(cleaned)
        if not pub:
            raise NotFound(key)
        t = db.campaigns
        with db.engine.connect() as c:
            existing = c.execute(
                sa.select(t.c.key).where(
                    t.c.user_id == ctx.uid(), t.c.imported_id == pub
                )
            ).first()
        if existing is None:
            return []
        camp_key = str(existing.key)
    st = db.campaign_submissions
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(st)
            .where(st.c.user_id == ctx.uid(), st.c.campaign_key == camp_key)
            .order_by(st.c.created_at.desc())
        ).all()
    return [_submission_to_dict(row) for row in rows]


def delete_submission(key: str, sub_id: str) -> bool:
    """Delete one submission owned by the active user and remove its uploaded file if any."""
    try:
        sub_key = _clean_sub_id(sub_id)
        cleaned = _clean_own_key(key)
    except NotFound:
        return False
    with _write_lock:
        row_camp = _own_row(cleaned)
        if row_camp is None:
            return False
        st = db.campaign_submissions
        with db.engine.begin() as c:
            row = c.execute(
                sa.select(st).where(
                    st.c.id == sub_key,
                    st.c.user_id == ctx.uid(),
                    st.c.campaign_key == cleaned,
                )
            ).first()
            if row is None:
                return False
            file_name = str(row.file_name or "")
            c.execute(
                st.delete().where(
                    st.c.id == sub_key,
                    st.c.user_id == ctx.uid(),
                    st.c.campaign_key == cleaned,
                )
            )
            _sync_membership_status(c, cleaned, create=False)
        if file_name:
            ext = _ALLOWED_CLIP_EXTS.get(Path(file_name).suffix.lower())
            if ext is not None:
                try:
                    folder = _submission_folder(cleaned, create=False)
                    path = _safe_child_path(folder, f"{sub_key}{ext}")
                    if path.is_file():
                        path.unlink(missing_ok=True)
                except (OSError, ValueError):
                    # Best-effort cleanup after DB delete.
                    pass
        ctx.bump()
        return True


def _parse_date_bound(raw: str, *, end_of_day: bool = False) -> float | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        if end_of_day and len(text) == 10:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt.timestamp()
    except ValueError as e:
        raise ValueError(f"Invalid date filter: {text}") from e


def update_submission(
    key: str,
    sub_id: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Update posted URL, platform, views or creator status and recalculate earnings."""
    sub_key = str(sub_id or "").strip().lower()
    if not SUBMISSION_ID_RE.fullmatch(sub_key):
        raise NotFound(sub_id)
    with _write_lock:
        cleaned = str(key or "").strip().lower()
        camp = get_own(cleaned)
        if camp is None:
            raise NotFound(key)
        camp_key = str(camp["key"])
        st = db.campaign_submissions
        with db.engine.begin() as c:
            existing = c.execute(
                sa.select(st).where(
                    st.c.id == sub_key,
                    st.c.user_id == ctx.uid(),
                    st.c.campaign_key == camp_key,
                )
            ).first()
            if existing is None:
                raise NotFound(sub_id)

            updates: dict[str, Any] = {}
            if "platform" in body:
                updates["platform"] = _clean_platform(body.get("platform"))
            if "post_url" in body:
                post_url = _url(body.get("post_url")) or None
                updates["post_url"] = post_url
                if post_url and str(existing.status or "") in ("draft", "ready"):
                    updates["status"] = "posted"
            if "status" in body:
                wanted_status = str(body.get("status") or "").strip().lower()
                if wanted_status not in CREATOR_SUBMISSION_STATUSES:
                    raise ValueError("Status must be 'draft', 'ready', or 'posted'.")
                if str(existing.status or "") not in ("verified", "rejected"):
                    updates["status"] = wanted_status
            views = int(existing.views or 0)
            if "views" in body:
                raw_views = body.get("views")
                if isinstance(raw_views, bool):
                    raise ValueError("Views must be a whole number.")
                views = int(_input_number(raw_views, "Views", 1_000_000_000.0))
                updates["views"] = views
                updates["earnings_source"] = "manual"
            if "views" in body or "post_url" in body:
                rate = _num(camp.get("rate"))
                updates["estimated_cents"] = max(
                    0, round((views / 1000.0) * rate * 100.0)
                )
                if (
                    str(getattr(existing, "earnings_status", "") or "estimated")
                    == "estimated"
                    and updates.get("status", str(existing.status or "")) == "posted"
                ):
                    updates["earnings_status"] = "estimated"

            if updates:
                updates["updated_at"] = time.time()
                c.execute(
                    st.update()
                    .where(
                        st.c.id == sub_key,
                        st.c.user_id == ctx.uid(),
                        st.c.campaign_key == camp_key,
                    )
                    .values(**updates)
                )
                _sync_membership_status(c, camp_key, create=True)
            row = c.execute(sa.select(st).where(st.c.id == sub_key)).first()
        ctx.bump()
        if row is None:
            raise NotFound(sub_id)
        return _submission_to_dict(row)


def submission_video_file(key: str, sub_id: str) -> tuple[Path, str] | None:
    """Resolve an uploaded submission's video file for the active user."""
    sub_key = _clean_sub_id(sub_id)
    cleaned = _clean_own_key(key)
    if _own_row(cleaned) is None:
        raise NotFound(key)
    st = db.campaign_submissions
    with db.engine.connect() as c:
        row = c.execute(
            sa.select(st.c.file_name).where(
                st.c.id == sub_key,
                st.c.user_id == ctx.uid(),
                st.c.campaign_key == cleaned,
            )
        ).first()
    if row is None:
        raise NotFound(sub_id)
    file_name = str(row.file_name or "")
    if not file_name:
        return None
    ext = _ALLOWED_CLIP_EXTS.get(Path(file_name).suffix.lower())
    if ext is None:
        return None
    folder = _submission_folder(cleaned, create=False)
    path = _safe_child_path(folder, f"{sub_key}{ext}")
    if not path.is_file():
        return None
    mime = CLIP_MIME.get(ext, "video/mp4")
    return path, mime


def record_ledger_event(
    *,
    campaign_key: str,
    amount_cents: int,
    source_provider: str = "manual",
    currency: str = "USD",
    status: str = "pending",
    submission_id: str | None = None,
    external_event_id: str | None = None,
    views: int = 0,
    recorded_at: float | None = None,
) -> dict[str, Any]:
    """Insert a `campaign_ledger` entry, deduplicating webhook events by `external_event_id`."""
    prov = str(source_provider or "manual").strip().lower()[:32]
    if not prov:
        prov = "manual"
    norm_status = str(status or "pending").strip().lower()
    if norm_status not in LEDGER_STATUSES:
        if norm_status in ("payable", "verified"):
            norm_status = "approved"
        else:
            norm_status = "pending"
    curr = str(currency or "USD").strip().upper()[:8] or "USD"
    ext_id = str(external_event_id or "").strip()[:128] or None
    camp_key = str(campaign_key or "").strip().lower()[:64]
    if not camp_key:
        raise ValueError("campaign_key is required.")
    sub_id = str(submission_id or "").strip().lower()[:32] or None
    now = time.time()
    rec_ts = float(recorded_at) if recorded_at is not None else now
    cents = int(amount_cents)
    view_count = max(0, int(views))
    lt = db.campaign_ledger

    with db.engine.begin() as c:
        if ext_id is not None:
            existing = c.execute(
                sa.select(lt).where(
                    lt.c.user_id == ctx.uid(),
                    lt.c.source_provider == prov,
                    lt.c.external_event_id == ext_id,
                )
            ).first()
            if existing is not None:
                return {
                    "id": str(existing.id),
                    "deduplicated": True,
                    "campaign_key": str(existing.campaign_key),
                    "submission_id": existing.submission_id,
                    "source_provider": str(existing.source_provider),
                    "external_event_id": existing.external_event_id,
                    "amount_cents": int(existing.amount_cents),
                    "currency": str(existing.currency),
                    "status": str(existing.status),
                    "views": int(existing.views or 0),
                    "recorded_at": _iso_utc(float(existing.recorded_at)),
                }

        row_id = f"led_{secrets.token_hex(8)}"
        c.execute(
            lt.insert().values(
                id=row_id,
                user_id=ctx.uid(),
                campaign_key=camp_key,
                submission_id=sub_id,
                source_provider=prov,
                external_event_id=ext_id,
                amount_cents=cents,
                currency=curr,
                status=norm_status,
                views=view_count,
                recorded_at=rec_ts,
                created_at=now,
            )
        )
    ctx.bump()
    return {
        "id": row_id,
        "deduplicated": False,
        "campaign_key": camp_key,
        "submission_id": sub_id,
        "source_provider": prov,
        "external_event_id": ext_id,
        "amount_cents": cents,
        "currency": curr,
        "status": norm_status,
        "views": view_count,
        "recorded_at": _iso_utc(rec_ts),
    }


def _ledger_to_earnings_status(raw: str) -> str:
    val = str(raw or "pending").lower()
    if val == "paid":
        return "paid"
    if val == "approved":
        return "payable"
    return "pending_review"


def earnings_summary(
    *,
    status: str = "",
    date_from: str = "",
    date_to: str = "",
    campaign_key: str = "",
) -> dict[str, Any]:
    """Aggregate the active user's campaign earnings from submissions and `campaign_ledger`."""
    status_filter = str(status or "").strip().lower()
    if status_filter and status_filter not in (
        "all",
        *EARNINGS_STATUSES,
        *LEDGER_STATUSES,
    ):
        raise ValueError("Invalid earnings status filter.")
    if status_filter == "all":
        status_filter = ""
    elif status_filter == "pending":
        status_filter = "pending_review"
    elif status_filter == "approved":
        status_filter = "payable"
    key_filter = str(campaign_key or "").strip().lower()
    from_ts = _parse_date_bound(date_from, end_of_day=False)
    to_ts = _parse_date_bound(date_to, end_of_day=True)

    st = db.campaign_submissions
    ct = db.campaigns
    lt = db.campaign_ledger
    query = (
        sa.select(
            st.c.id,
            st.c.campaign_key,
            st.c.platform,
            st.c.views,
            st.c.estimated_cents,
            st.c.status,
            st.c.earnings_status,
            st.c.earnings_source,
            st.c.post_url,
            st.c.updated_at,
            st.c.created_at,
            ct.c.name.label("campaign_title"),
            ct.c.brand.label("brand"),
            ct.c.rate.label("rate"),
        )
        .select_from(
            st.outerjoin(
                ct,
                sa.and_(ct.c.user_id == st.c.user_id, ct.c.key == st.c.campaign_key),
            )
        )
        .where(st.c.user_id == ctx.uid())
        .order_by(st.c.updated_at.desc())
    )
    lquery = (
        sa.select(
            lt.c.id,
            lt.c.campaign_key,
            lt.c.submission_id,
            lt.c.source_provider,
            lt.c.amount_cents,
            lt.c.currency,
            lt.c.status,
            lt.c.views,
            lt.c.recorded_at,
            ct.c.name.label("campaign_title"),
            ct.c.brand.label("brand"),
            ct.c.rate.label("rate"),
        )
        .select_from(
            lt.outerjoin(
                ct,
                sa.and_(ct.c.user_id == lt.c.user_id, ct.c.key == lt.c.campaign_key),
            )
        )
        .where(lt.c.user_id == ctx.uid())
        .order_by(lt.c.recorded_at.desc())
    )
    if key_filter:
        query = query.where(st.c.campaign_key == key_filter)
        lquery = lquery.where(lt.c.campaign_key == key_filter)
    if from_ts is not None:
        query = query.where(st.c.updated_at >= from_ts)
        lquery = lquery.where(lt.c.recorded_at >= from_ts)
    if to_ts is not None:
        query = query.where(st.c.updated_at <= to_ts)
        lquery = lquery.where(lt.c.recorded_at <= to_ts)

    with db.engine.connect() as c:
        rows = c.execute(query).all()
        ledger_rows = c.execute(lquery).all()

    total_estimated = 0
    total_earned = 0
    pending_cents = 0
    payable_cents = 0
    paid_cents = 0
    total_views = 0
    entries: list[dict[str, Any]] = []
    daily_buckets: dict[str, dict[str, Any]] = {}
    campaign_buckets: dict[str, dict[str, Any]] = {}
    covered_submissions: set[str] = set()

    def _add_bucket(
        ts: float,
        camp_key: str,
        title: str,
        brand: str,
        cents: int,
        views_n: int,
        estimated: bool,
    ) -> None:
        day = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
        d = daily_buckets.setdefault(
            day, {"date": day, "amount_cents": 0, "estimated_cents": 0}
        )
        if estimated:
            d["estimated_cents"] += cents
        else:
            d["amount_cents"] += cents
        cb = campaign_buckets.setdefault(
            camp_key,
            {
                "campaign_key": camp_key,
                "campaign_title": title,
                "brand": brand,
                "amount_cents": 0,
                "estimated_cents": 0,
                "views": 0,
                "clips": 0,
            },
        )
        if estimated:
            cb["estimated_cents"] += cents
        else:
            cb["amount_cents"] += cents
        cb["views"] += views_n
        cb["clips"] += 1

    # Webhook / ledger rows are authoritative when present for a submission.
    for lrow in ledger_rows:
        if lrow.submission_id:
            covered_submissions.add(str(lrow.submission_id))
        mapped_status = _ledger_to_earnings_status(str(lrow.status))
        cents = int(lrow.amount_cents or 0)
        views = int(lrow.views or 0)
        rate = _num(lrow.rate)
        ts = float(lrow.recorded_at or 0)
        title = str(lrow.campaign_title or "Untitled campaign")
        brand = str(lrow.brand or "")

        total_views += views
        total_estimated += cents
        if mapped_status == "pending_review":
            pending_cents += cents
        elif mapped_status == "payable":
            payable_cents += cents
            total_earned += cents
        elif mapped_status == "paid":
            paid_cents += cents
            total_earned += cents

        _add_bucket(
            ts,
            str(lrow.campaign_key),
            title,
            brand,
            cents,
            views,
            mapped_status == "pending_review",
        )

        if status_filter and mapped_status != status_filter:
            continue

        entries.append(
            {
                "id": str(lrow.id),
                "campaign_key": str(lrow.campaign_key),
                "campaign_title": title,
                "brand": brand,
                "submission_id": str(lrow.submission_id or ""),
                "platform": str(lrow.source_provider or ""),
                "post_url": "",
                "views": views,
                "rpm_cents": round(rate * 100.0)
                if rate > 0
                else (round((cents / views) * 1000.0) if views > 0 else 0),
                "amount_cents": cents,
                "currency": str(lrow.currency or "USD"),
                "status": mapped_status,
                "source": "webhook" if lrow.source_provider != "manual" else "manual",
                "estimated": mapped_status not in ("payable", "paid"),
                "updated_at": _iso_utc(ts),
            }
        )

    for row in rows:
        if str(row.id) in covered_submissions:
            continue
        entry_status = str(row.earnings_status or "estimated").lower()
        if entry_status not in EARNINGS_STATUSES:
            entry_status = "estimated"
        entry_source = str(row.earnings_source or "manual").lower()
        if entry_source not in EARNINGS_SOURCES:
            entry_source = "manual"
        views = int(row.views or 0)
        rate = _num(row.rate)
        amount_cents = int(row.estimated_cents or 0)
        if amount_cents == 0 and views > 0 and rate > 0:
            amount_cents = round((views / 1000.0) * rate * 100.0)
        ts = float(row.updated_at or row.created_at or 0)
        title = str(row.campaign_title or "Untitled campaign")
        brand = str(row.brand or "")

        total_views += views
        total_estimated += amount_cents
        if entry_status == "pending_review":
            pending_cents += amount_cents
        elif entry_status == "payable":
            payable_cents += amount_cents
            total_earned += amount_cents
        elif entry_status == "paid":
            paid_cents += amount_cents
            total_earned += amount_cents

        _add_bucket(
            ts,
            str(row.campaign_key),
            title,
            brand,
            amount_cents,
            views,
            entry_status not in ("payable", "paid"),
        )

        if status_filter and entry_status != status_filter:
            continue

        entries.append(
            {
                "id": f"earn_{row.id}",
                "campaign_key": str(row.campaign_key),
                "campaign_title": title,
                "brand": brand,
                "submission_id": str(row.id),
                "platform": str(row.platform or ""),
                "post_url": str(row.post_url or ""),
                "views": views,
                "rpm_cents": round(rate * 100.0),
                "amount_cents": amount_cents,
                "currency": "USD",
                "status": entry_status,
                "source": entry_source,
                "estimated": entry_status not in ("payable", "paid"),
                "updated_at": _iso_utc(ts),
            }
        )

    effective_rpm_cents = (
        round((total_estimated / total_views) * 1000.0) if total_views > 0 else 0
    )
    daily_series = [daily_buckets[k] for k in sorted(daily_buckets)]
    by_campaign = sorted(
        campaign_buckets.values(),
        key=lambda b: -(b["amount_cents"] + b["estimated_cents"]),
    )

    return {
        "total_estimated_cents": total_estimated,
        "total_earned_cents": total_earned,
        "pending_cents": pending_cents,
        "payable_cents": payable_cents,
        "available_cents": payable_cents,
        "paid_cents": paid_cents,
        "effective_rpm_cents": effective_rpm_cents,
        "currency": "USD",
        "daily_series": daily_series,
        "by_campaign": by_campaign,
        "entries": entries,
    }


def _csv_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def earnings_csv(
    *,
    status: str = "",
    date_from: str = "",
    date_to: str = "",
    campaign_key: str = "",
) -> str:
    """Serialize filtered earnings ledger entries as RFC-4180 CSV."""
    summary = earnings_summary(
        status=status,
        date_from=date_from,
        date_to=date_to,
        campaign_key=campaign_key,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Campaign Key",
            "Campaign",
            "Brand",
            "Submission ID",
            "Platform",
            "Post URL",
            "Views",
            "RPM (USD)",
            "Amount (USD)",
            "Status",
            "Source",
            "Updated At",
        ]
    )
    for entry in summary["entries"]:
        writer.writerow(
            [
                _csv_cell(entry["campaign_key"]),
                _csv_cell(entry["campaign_title"]),
                _csv_cell(entry["brand"]),
                _csv_cell(entry["submission_id"]),
                _csv_cell(entry["platform"]),
                _csv_cell(entry.get("post_url", "")),
                entry["views"],
                f"{entry.get('rpm_cents', 0) / 100:.2f}",
                f"{entry['amount_cents'] / 100:.2f}",
                _csv_cell(entry["status"]),
                _csv_cell(entry["source"]),
                _csv_cell(entry["updated_at"]),
            ]
        )
    return buf.getvalue()


# ------------------------------------------------------------------ both together


def merged() -> dict[str, Any]:
    """The person's own campaigns first, then the public catalogue with anything they already copied removed.

    When the public list is unavailable the person's own campaigns are still returned, with
    `"public": false`, so one unreachable website never hides work they saved themselves.
    """
    own = own_list()
    memberships = _membership_map()
    for row in own:
        mem = memberships.get(str(row["key"]))
        if mem is not None:
            row["membership"] = mem
    public: list[dict[str, Any]] = []
    sources: dict[str, bool] = {}
    public_ok = True
    try:
        public, sources = _listing_with_sources()
        if not any(sources.values()):
            raise Unavailable(CAMPAIGNS_DOWN)
    except Unavailable:
        if not own:
            raise
        public_ok = False

    imported = {str(row.get("imported_id") or "") for row in own}
    own_keys = {str(row["key"]) for row in own}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in own:
        rows.append(row)
        seen.add(str(row["id"]))
    for row in public:
        if (
            str(row["id"]) in seen
            or str(row["id"]) in imported
            or str(row["key"]) in own_keys
        ):
            continue
        rows.append(row)
        seen.add(str(row["id"]))
    rows = _dedupe_public_campaigns(rows)
    return {
        "campaigns": rows,
        "source": SOURCE if public_ok else "",
        "sources": sources,
        "own": len(own),
        "public": public_ok,
        "revision": ctx.version(),
    }


def _norm_match_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _dedupe_public_campaigns(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group cross-posted public campaigns by fuzzy title + brand similarity.

    Own campaigns are never merged or hidden. Duplicate public listings from another
    network attach their slug onto the primary card's `alt_sources` / `sources_list`.
    """
    from difflib import SequenceMatcher

    out: list[dict[str, Any]] = []
    public_index: list[tuple[dict[str, Any], str, str]] = []
    for row in rows:
        if row.get("mine"):
            out.append(row)
            continue
        norm_title = _norm_match_text(row.get("title"))
        norm_brand = _norm_match_text(row.get("brand"))
        src = str(row.get("source") or "")
        matched_target: dict[str, Any] | None = None
        for existing, ex_title, ex_brand in public_index:
            ex_src = str(existing.get("source") or "")
            if ex_src == src or not norm_title or not ex_title:
                continue
            title_ratio = SequenceMatcher(None, norm_title, ex_title).ratio()
            same_brand = bool(norm_brand and ex_brand and norm_brand == ex_brand)
            if (same_brand and title_ratio >= 0.85) or title_ratio >= 0.94:
                matched_target = existing
                break
        if matched_target is not None:
            alts: list[str] = list(matched_target.get("alt_sources") or [])
            if src and src not in alts and src != matched_target.get("source"):
                alts.append(src)
            matched_target["alt_sources"] = alts
            matched_target["sources_list"] = [
                str(matched_target.get("source") or ""),
                *alts,
            ]
            # Prefer higher CPM rate if duplicate network pays more.
            if int(_num(row.get("cpm_cents"))) > int(
                _num(matched_target.get("cpm_cents"))
            ):
                matched_target["rate"] = row["rate"]
                matched_target["cpm_cents"] = row["cpm_cents"]
            continue
        copied = dict(row)
        copied["alt_sources"] = list(copied.get("alt_sources") or [])
        copied["sources_list"] = [src, *copied["alt_sources"]] if src else []
        out.append(copied)
        public_index.append((copied, norm_title, norm_brand))
    return out


# ------------------------------------------------------------------ connected accounts

CONNECTED_PROVIDERS = frozenset(
    {"contentrewards", "whop", "youtube", "twitch", "tiktok", "instagram", "x"}
)


def _hash_secret(raw: str) -> str:
    import hashlib

    # Not a password hash: opaque provider tokens stored by their SHA-256 digest.
    return (
        hashlib.sha256(raw.encode("utf-8")).hexdigest() if raw else ""
    )  # codeql[py/weak-sensitive-data-hashing]


def _connected_account_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "provider": str(row.provider),
        "external_user_id": str(row.external_user_id),
        "handle": str(row.handle or ""),
        "has_token": bool(row.access_token_enc),
        "has_webhook_secret": bool(row.webhook_secret),
        "verification_code": str(row.verification_code or ""),
        "status": str(row.status or "pending"),
        "created_at": _iso_utc(float(row.created_at or 0)),
        "updated_at": _iso_utc(float(row.updated_at or 0)),
    }


def list_connected_accounts() -> list[dict[str, Any]]:
    t = db.connected_accounts
    with db.engine.connect() as c:
        rows = c.execute(
            sa.select(t).where(t.c.user_id == ctx.uid()).order_by(t.c.updated_at.desc())
        ).all()
    return [_connected_account_to_dict(r) for r in rows]


def link_connected_account(body: Mapping[str, Any]) -> dict[str, Any]:
    provider = str(body.get("provider") or "").strip().lower()
    if provider not in CONNECTED_PROVIDERS:
        raise ValueError(
            "Choose a supported provider (contentrewards, whop, youtube, twitch, tiktok, instagram, x)."
        )
    ext_id = _text(body.get("external_user_id") or body.get("handle") or "", 120)
    if not ext_id:
        raise ValueError("Enter a handle or account ID.")
    handle = _text(body.get("handle") or ext_id, 120)
    raw_token = str(body.get("access_token") or "").strip()
    raw_secret = str(body.get("webhook_secret") or "").strip()
    token_store = _hash_secret(raw_token) if raw_token else ""
    secret_store = _hash_secret(raw_secret) if raw_secret else ""
    status = "connected" if (raw_token or raw_secret) else "pending"
    verification_code = f"cg-verify-{secrets.token_hex(6)}"
    now = time.time()
    t = db.connected_accounts

    with db.engine.begin() as c:
        existing = c.execute(
            sa.select(t).where(
                t.c.user_id == ctx.uid(),
                t.c.provider == provider,
                t.c.external_user_id == ext_id,
            )
        ).first()
        if existing is not None:
            updates: dict[str, Any] = {"handle": handle, "updated_at": now}
            if token_store:
                updates["access_token_enc"] = token_store
                updates["status"] = "connected"
            if secret_store:
                updates["webhook_secret"] = secret_store
                updates["status"] = "connected"
            c.execute(t.update().where(t.c.id == existing.id).values(**updates))
            row = c.execute(sa.select(t).where(t.c.id == existing.id)).first()
        else:
            acc_id = f"acc_{secrets.token_hex(6)}"
            c.execute(
                t.insert().values(
                    id=acc_id,
                    user_id=ctx.uid(),
                    provider=provider,
                    external_user_id=ext_id,
                    handle=handle,
                    access_token_enc=token_store,
                    webhook_secret=secret_store,
                    verification_code=verification_code,
                    status=status,
                    created_at=now,
                    updated_at=now,
                )
            )
            row = c.execute(sa.select(t).where(t.c.id == acc_id)).first()
    ctx.bump()
    if row is None:
        raise ValueError("Couldn't save connected account.")
    return _connected_account_to_dict(row)


def verify_connected_account(
    account_id: str, body: Mapping[str, Any]
) -> dict[str, Any]:
    acc_id = str(account_id or "").strip()
    t = db.connected_accounts
    with db.engine.begin() as c:
        row = c.execute(
            sa.select(t).where(t.c.id == acc_id, t.c.user_id == ctx.uid())
        ).first()
        if row is None:
            raise NotFound(acc_id)
        expected = str(row.verification_code or "")
        provided = str(body.get("code") or "").strip()
        if expected and provided and provided != expected:
            raise ValueError("Verification code does not match.")
        if not provided and not body.get("confirmed"):
            raise ValueError(
                "Paste the verification code or confirm it is in your bio."
            )
        c.execute(
            t.update()
            .where(t.c.id == acc_id, t.c.user_id == ctx.uid())
            .values(status="connected", updated_at=time.time())
        )
        updated = c.execute(sa.select(t).where(t.c.id == acc_id)).first()
    ctx.bump()
    if updated is None:
        raise NotFound(acc_id)
    return _connected_account_to_dict(updated)


def delete_connected_account(account_id: str) -> bool:
    acc_id = str(account_id or "").strip()
    t = db.connected_accounts
    with db.engine.begin() as c:
        res = c.execute(t.delete().where(t.c.id == acc_id, t.c.user_id == ctx.uid()))
    if res.rowcount:
        ctx.bump()
        return True
    return False


def detail_for_user(cid: str) -> dict[str, Any]:
    saved = get_own(str(cid))
    if saved is not None:
        mem = _membership_detail(str(saved["key"]))
        if mem is not None:
            saved["membership"] = mem
        saved["requirements"] = _default_requirements(saved)
        return saved
    pub = public_key(cid)
    if pub:
        t = db.campaigns
        with db.engine.connect() as c:
            existing = c.execute(
                sa.select(t.c.key).where(
                    t.c.user_id == ctx.uid(), t.c.imported_id == pub
                )
            ).first()
        if existing is not None:
            imported = get_own(str(existing.key))
            if imported is not None:
                mem = _membership_detail(str(imported["key"]))
                if mem is not None:
                    imported["membership"] = mem
                imported["requirements"] = _default_requirements(imported)
                return imported
    # Own keys are eight hex characters; real public keys are UUIDs. Retain compatibility with
    # short public snapshot IDs only when they actually occur in the public catalogue, so a
    # missing/private own key never becomes an upstream error or a different detail record.
    if OWN_KEY_RE.fullmatch(str(cid)):
        try:
            known = any(str(row.get("id")) == str(cid) for row in listing())
        except Unavailable as e:
            raise NotFound(cid) from e
        if not known:
            raise NotFound(cid)
    data = dict(detail(str(cid)))
    data["requirements"] = _default_requirements(data)
    return data
