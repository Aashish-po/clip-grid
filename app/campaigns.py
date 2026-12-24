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
import importlib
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
from typing import Any, Callable
from urllib.parse import urlparse, urlsplit

import httpx
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from . import cache, config, creators, ctx, db, media

SOURCE = "Content Rewards"
SOURCE_KEY = "contentrewards"

_jobs_getter: Callable[[str], Mapping[str, Any] | None] | None = None


def set_jobs_getter(getter: Callable[[str], Mapping[str, Any] | None]) -> None:
    """Inject the jobs lookup function to avoid direct module imports/cycles."""
    global _jobs_getter
    _jobs_getter = getter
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
        from . import profiles

        r = httpx.get(
            url,
            headers={**profiles.UA, "Accept": "text/html"},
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


def public_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if PUBLIC_KEY_RE.fullmatch(text) else ""


def normalise_public(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """One campaign from the public page, in the shared shape."""
    cid = public_key(raw.get("id"))
    if not cid:
        return None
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
        "source": SOURCE_KEY,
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
        "url": f"https://contentrewards.com/c/campaigns/{cid}",
        "mine": False,
        "ready": True,
        "hashtags": [],
        "suggested_sources": _suggested_sources(
            raw.get("suggested_sources") or raw.get("suggestedSources")
        ),
        "color": 0,
        "imported_id": "",
    }


def _image(url: str, width: int) -> str:
    from . import discover

    return discover.image_url(url, width)


def _public_list() -> list[dict[str, Any]]:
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


def listing() -> list[dict[str, Any]]:
    """The public catalogue, cached half an hour for the whole server (stale served through an outage)."""
    return cache.shared("campaigns:v1", KEEP_FOR, _public_list)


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


def detail(cid: str) -> dict[str, Any]:
    """One public campaign with its full brief and per-platform pay."""
    key = public_key(cid)
    if not key:
        raise NotFound(cid)
    return cache.shared(f"campaign:{key}", KEEP_FOR, lambda: _public_detail(key))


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
    part = str(name or "").strip()
    if not part:
        raise ValueError("Invalid path.")
    name_path = Path(part)
    if name_path.is_absolute():
        raise ValueError("Invalid path.")
    if any(p == ".." for p in name_path.parts):
        raise ValueError("Invalid path.")
    if len(name_path.parts) != 1:
        raise ValueError("Invalid path.")
    candidate = (base_resolved / name_path).resolve(strict=False)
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
    sub_dir = _safe_child_path(base, f"{key_str}/submissions")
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
            c.execute(t.delete().where(t.c.user_id == ctx.uid(), t.c.key == key_str))
        # A busy/locked file must not turn a committed deletion into an apparent failure.
        for path in files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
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


def _list_jobs_for_usage() -> list[Mapping[str, Any]]:
    """Return jobs as mapping objects for campaign usage reporting.

    Import is intentionally local to avoid module-level circular imports.
    """
    from . import jobs as jobs_module

    return [
        j if isinstance(j, Mapping) else {}
        for j in (jobs_module.list_jobs() or [])
    ]


def usage(key: str) -> dict[str, Any]:
    """Who and what uses this campaign: streamers it is attached to, and videos/recordings carrying it."""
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
    for job in _list_jobs_for_usage():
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
    enqueue_fn: Any | None = None,
) -> dict[str, Any]:
    """Queue a VOD or bounded live clip-generation job linked to a campaign."""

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
    if _jobs_getter is None:
        raise RuntimeError("Jobs getter is not configured.")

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

        job = _jobs_getter(job_id)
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


def auto_submit_job_clips(job: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Attach the top finished clips from a completed job to its configured campaign."""
    options = job.get("options")
    camp = options.get("campaign") if isinstance(options, Mapping) else None
    if not isinstance(camp, Mapping):
        return []
    camp_key = str(camp.get("key") or "").strip()
    auto = camp.get("auto_submit")
    if not camp_key or not isinstance(auto, Mapping) or not auto.get("enabled"):
        return []
    top_n = max(1, min(int(auto.get("top_n") or 3), 10))
    eligible = [
        c
        for c in (job.get("clips") or [])
        if isinstance(c, Mapping)
        and str(c.get("status") or "") == "done"
        and not c.get("rejected")
        and c.get("id")
    ]
    eligible.sort(key=lambda c: _num(c.get("score")), reverse=True)
    created: list[dict[str, Any]] = []
    uid = str(job.get("user") or "") or ctx.uid()
    with ctx.as_user(uid):
        for clip in eligible[:top_n]:
            created.append(
                create_submission_from_job(
                    camp_key,
                    {
                        "source_kind": "auto",
                        "job_id": str(job["id"]),
                        "clip_id": str(clip["id"]),
                    },
                )
            )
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
            stored_sub_key = str(row.id or "").strip().lower()
            if not SUBMISSION_ID_RE.fullmatch(stored_sub_key):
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
                    path = _safe_child_path(folder, f"{stored_sub_key}{ext}")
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


def earnings_summary(
    *,
    status: str = "",
    date_from: str = "",
    date_to: str = "",
    campaign_key: str = "",
) -> dict[str, Any]:
    """Aggregate the active user's campaign earnings directly from the database."""
    status_filter = str(status or "").strip().lower()
    if status_filter and status_filter not in ("all", *EARNINGS_STATUSES):
        raise ValueError("Invalid earnings status filter.")
    if status_filter == "all":
        status_filter = ""
    key_filter = str(campaign_key or "").strip().lower()
    from_ts = _parse_date_bound(date_from, end_of_day=False)
    to_ts = _parse_date_bound(date_to, end_of_day=True)

    st = db.campaign_submissions
    ct = db.campaigns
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
    if key_filter:
        query = query.where(st.c.campaign_key == key_filter)
    if from_ts is not None:
        query = query.where(st.c.updated_at >= from_ts)
    if to_ts is not None:
        query = query.where(st.c.updated_at <= to_ts)

    with db.engine.connect() as c:
        rows = c.execute(query).all()

    total_estimated = 0
    pending_cents = 0
    payable_cents = 0
    paid_cents = 0
    entries: list[dict[str, Any]] = []

    for row in rows:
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

        total_estimated += amount_cents
        if entry_status == "pending_review":
            pending_cents += amount_cents
        elif entry_status == "payable":
            payable_cents += amount_cents
        elif entry_status == "paid":
            paid_cents += amount_cents

        if status_filter and entry_status != status_filter:
            continue

        entries.append(
            {
                "id": f"earn_{row.id}",
                "campaign_key": str(row.campaign_key),
                "campaign_title": str(row.campaign_title or "Untitled campaign"),
                "brand": str(row.brand or ""),
                "submission_id": str(row.id),
                "platform": str(row.platform or ""),
                "post_url": str(row.post_url or ""),
                "views": views,
                "rpm_cents": round(rate * 100.0),
                "amount_cents": amount_cents,
                "status": entry_status,
                "source": entry_source,
                "updated_at": _iso_utc(float(row.updated_at or row.created_at or 0)),
            }
        )

    return {
        "total_estimated_cents": total_estimated,
        "pending_cents": pending_cents,
        "payable_cents": payable_cents,
        "paid_cents": paid_cents,
        "currency": "USD",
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
    public_ok = True
    try:
        public = listing()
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
    return {
        "campaigns": rows,
        "source": SOURCE if public_ok else "",
        "own": len(own),
        "public": public_ok,
    }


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
