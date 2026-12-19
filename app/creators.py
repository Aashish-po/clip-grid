"""Creator workspaces. Each user has their own: users/<user>/creators/<id>/{videos,live,creator.json,log.jsonl}."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import shutil
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import config, ctx, templates

logger = logging.getLogger(__name__)


def _root() -> Path:
    return Path(config.user_dir(ctx.uid())) / "creators"


_lock = threading.RLock()

DEFAULTS: dict[str, Any] = {
    "name": "",
    "channel": "",
    "style": "bounce",
    "layout": "blur",
    "captions": True,
    "min_len": 15,
    "max_len": 60,
    "max_clips": 6,
    "min_score": 60,
    "auto_watch": False,
    "buffer_min": 20,
    "live_per_hour": 4,
    "ai_every_min": 3,
    "ai_only_on_spike": True,
    "auto_jump_pct": 60,
    "plan": "free",
    "decide_mode": "both",
    "must_clip_min": 0,
    "min_gap_min": 2,
    "game": "",
    "hook_text": "",
    "description_text": "",
    "trigger_words": "clip that, clip it",
    "autopost": False,
    "accounts": [],
    "post_min_score": 75,
    "post_gap_min": 45,
    "daily_cap": 6,
    "privacy": "public",
    "post_footer": "",
    "rate_per_1k": 0.0,
    "campaign_keys": [],
    "campaign_use": "",
    "channels": {},
    "lang": "en",
    "template": "bounce",
    "look": copy.deepcopy(templates.DEFAULT_LOOK),
}  # the language this creator speaks: picks the speech model, for live recordings too
PLATFORMS = ("youtube", "twitch", "kick", "tiktok")


def clean_hook(v: Any) -> str:
    """The big text a person typed for their clips: one line, as they wrote it (links and @names stay, a campaign
    may need them), and short enough to sit in the box on the video."""
    return " ".join(
        "".join(ch if ch.isprintable() else " " for ch in str(v or "")).split()
    )[:60]


def clean_description(v: Any) -> str:
    """The description a person typed for their clips: as they wrote it, line breaks included, so a campaign's
    set text (links, @names, hashtags) is not changed. Control characters go, and it is cut at 2000 characters."""
    nl, cr, tab = chr(10), chr(13), chr(9)
    lines = (
        "".join(ch if ch.isprintable() or ch == tab else " " for ch in line).rstrip()
        for line in str(v or "").replace(cr + nl, nl).replace(cr, nl).split(nl)
    )
    return nl.join(lines).strip()[:2000]


def platform_key(url: str) -> str:
    from urllib.parse import urlparse

    h = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    return (
        "youtube"
        if "youtube" in h or h == "youtu.be"
        else "twitch"
        if "twitch" in h
        else "kick"
        if "kick" in h
        else "tiktok"
        if "tiktok" in h
        else ""
    )


def _fix(c: dict[str, Any]) -> dict[str, Any]:
    """One channel per platform in `channels`; `channel` is the one to record from and is always one of them."""
    raw_channels = c.get("channels")
    ch: dict[str, str] = {
        str(k): str(v)
        for k, v in (raw_channels.items() if isinstance(raw_channels, Mapping) else ())
        if k in PLATFORMS and v
    }
    current_channel = str(c.get("channel") or "")
    if (
        current_channel
        and platform_key(current_channel)
        and current_channel not in ch.values()
    ):
        ch.setdefault(platform_key(current_channel), current_channel)
    c["channels"] = ch
    if not c.get("ai_every_min"):
        c["ai_every_min"] = (
            3  # "Auto" (0) is gone: jumps in loudness and chat are now always checked
        )
    if c.get("channel") not in ch.values():
        c["channel"] = next((ch[k] for k in PLATFORMS if k in ch), "")
    keys = c.get("campaign_keys")
    keys = (
        list(
            dict.fromkeys(str(x) for x in keys if re.fullmatch(r"[0-9a-f]{8}", str(x)))
        )[:8]
        if isinstance(keys, list)
        else []
    )
    c["campaign_keys"] = keys
    campaign_use = str(c.get("campaign_use") or "")
    c["campaign_use"] = campaign_use if campaign_use in keys else ""
    if not isinstance(c.get("look"), Mapping):
        c["look"] = templates.for_legacy(
            str(c.get("style", DEFAULTS["style"])),
            str(c.get("layout", DEFAULTS["layout"])),
            str(c.get("hook_text") or ""),
        )
        c["template"] = str(c.get("template") or c.get("style") or "bounce")
    return c


NUMERIC: dict[str, tuple[int, int]] = {
    "min_len": (5, 120),
    "max_len": (10, 180),
    "max_clips": (1, 20),
    "min_score": (config.CLIP_SCORE_FLOOR, 100),
    "buffer_min": (5, 120),
    "live_per_hour": (1, 60),
    "ai_every_min": (1, 30),
    "auto_jump_pct": (20, 300),
    "must_clip_min": (0, 240),
    "min_gap_min": (0, 60),
    "post_min_score": (0, 100),
    "post_gap_min": (5, 1440),
    "daily_cap": (1, 50),
}


def root(cid: str | None) -> Path:
    if not cid or not re.fullmatch(r"[\w\-]{1,60}", cid):
        raise ValueError("bad creator id")
    return _root() / cid


_CREATOR_ID_RE = re.compile(r"^[\w\-]{1,64}$")
_CREATOR_FILE_RE = re.compile(r"^[\w.\-]{1,128}$")


def avatar_path(cid: str, platform: str) -> Path:
    if platform not in PLATFORMS:
        raise ValueError("Invalid platform.")
    return _creator_artifact_path(_root(), cid, f"avatar-{platform}.img")


def _creator_dir(creators_root: Path, cid: str) -> Path:
    cid = os.path.basename(cid or "")
    if not _CREATOR_ID_RE.fullmatch(cid) or cid in (".", ".."):
        raise ValueError("Invalid creator ID.")
    root = os.path.realpath(creators_root)
    cdir = os.path.realpath(os.path.join(root, cid))
    if not cdir.startswith(root + os.sep) or cdir == root:
        raise ValueError("Invalid creator directory.")
    return Path(cdir)


def _creator_artifact_path(creators_root: Path, cid: str, filename: str) -> Path:
    filename = os.path.basename(filename or "")
    if not _CREATOR_FILE_RE.fullmatch(filename) or filename in (".", ".."):
        raise ValueError("Invalid creator file name.")
    cdir = str(_creator_dir(creators_root, cid))
    artifact = os.path.realpath(os.path.join(cdir, filename))
    if not artifact.startswith(cdir + os.sep):
        raise ValueError("Creator file path escapes directory.")
    return Path(artifact)


def artifact_path(cid: str, filename: str) -> Path:
    return _creator_artifact_path(_root(), cid, filename)


def _number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError("That setting must be a finite number.") from e
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError("That setting must be a finite number.")
    return number


def _clean(data: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in DEFAULTS:
        if k == "captions":
            if k in data:
                if not isinstance(data[k], bool):
                    raise ValueError("Captions must be on or off.")
                out[k] = data[k]
            continue
        if k not in data or data[k] is None:
            continue
        v: Any = data[k]
        if k in NUMERIC:
            lo, hi = NUMERIC[k]
            v = max(lo, min(hi, int(_number(v))))
        elif k in ("auto_watch", "autopost", "ai_only_on_spike"):
            v = bool(v)
        elif k == "channels":
            v = {
                str(p): str(u).strip()[:300]
                for p, u in (v.items() if isinstance(v, Mapping) else ())
                if p in PLATFORMS and str(u).strip()
            }
        elif k == "accounts":
            v = [str(x) for x in v][:20] if isinstance(v, list) else []
        elif k == "campaign_keys":
            from . import campaigns

            if not isinstance(v, list):
                raise ValueError("Choose a list of campaigns.")
            v = list(dict.fromkeys(str(x) for x in v))[:8]
            if any(campaigns.get_own(key) is None for key in v):
                raise ValueError("Choose campaigns from your own saved campaigns.")
        elif k == "campaign_use":
            v = str(v).strip()[:8]
        elif k == "hook_text":
            v = clean_hook(v)
        elif k == "description_text":
            v = clean_description(v)
        elif k == "rate_per_1k":
            v = max(0.0, min(1000.0, _number(v)))
        elif k == "plan":
            v = v if v in ("free", "pro", "max") else "free"
        elif k == "decide_mode":
            v = v if v in ("both", "either") else "both"
        elif k == "privacy":
            v = v if v in ("public", "unlisted", "private") else "public"
        elif k == "lang":
            from . import fetch_model

            v = v if fetch_model.known(v) else "en"
        else:
            v = str(v).strip()[:300]
        out[k] = v
    return out


_mem: dict[str, dict[str, dict[str, Any]]] = {}
# user -> {creator id: creator}. The files stay the truth; this saves re-reading them on every page check.


def _mine() -> dict[str, dict[str, Any]]:
    u = str(ctx.uid())
    got = _mem.get(u)
    if got is None:
        loaded: dict[str, dict[str, Any]] = {}
        for f in sorted(_root().glob("*/creator.json")):
            try:
                c = _fix({**DEFAULTS, **json.loads(f.read_text(encoding="utf-8"))})
                cid = str(c.get("id") or f.parent.name)
                loaded[cid] = c
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/creators.py:272: %s", exc)
        with _lock:
            got = _mem.setdefault(u, loaded)
    return got


def forget(uid: str) -> None:
    """Files were changed from outside this module (old data moved in): read them again next time."""
    _mem.pop(uid, None)
    ctx.bump(uid)


def all_creators() -> list[dict[str, Any]]:
    return [copy.deepcopy(c) for c in list(_mine().values())]


def get(cid: str | None) -> dict[str, Any] | None:
    if not cid or not re.fullmatch(r"[\w\-]{1,60}", str(cid)):
        return None
    c = _mine().get(str(cid))
    return copy.deepcopy(c) if c else None


def _write(c: dict[str, Any]) -> None:
    with _lock:
        cid = str(c["id"])
        d = root(cid)
        for sub in ("videos", "live"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        tmp = d / "creator.json.tmp"
        tmp.write_text(json.dumps(c, indent=1), encoding="utf-8")
        tmp.replace(d / "creator.json")
        _mine()[cid] = copy.deepcopy(c)
    ctx.bump()


def create(data: Mapping[str, Any]) -> dict[str, Any]:
    c = _fix({**DEFAULTS, **_clean(data)})
    if not c["name"]:
        raise ValueError("Give the creator a name.")
    slug = (
        re.sub(r"[^a-z0-9]+", "-", str(c["name"]).lower()).strip("-")[:40] or "creator"
    )
    # Reuse an existing creator with the same slug instead of minting pgl-2, pgl-3, ...
    existing = get(slug)
    if (
        existing
        and existing.get("channel") == c.get("channel")
        and existing.get("channels") == c.get("channels")
    ):
        return existing
    cid, n = slug, 2
    while root(cid).exists():
        cid, n = f"{slug}-{n}", n + 1
    c.update(id=cid, created=time.time())
    _write(c)
    log(cid, f"Workspace created for {c['name']}")
    return c


def update(cid: str, data: Mapping[str, Any]) -> dict[str, Any]:
    c = get(cid)
    if not c:
        raise KeyError(cid)
    new = _clean(data)
    if (
        "channels" in new
        and "channel" not in new
        and c["channel"] not in new["channels"].values()
    ):
        c["channel"] = ""  # the recording channel was removed: fall back to another one
    if "channel" in new and new["channel"] and "channels" not in new:
        new["channels"] = {
            **c["channels"],
            platform_key(str(new["channel"])): new["channel"],
        }
    c.update(new)
    _fix(c)
    if c["min_len"] >= c["max_len"]:
        raise ValueError("Shortest clip must be shorter than longest clip.")
    _write(c)
    return c


def set_profiles(
    cid: str, profiles: Mapping[str, Any], extra: Mapping[str, Any] | None = None
) -> None:
    """Each channel's public profile and live state, written by profiles.refresh. `profile` is the recording
    channel's one, used for the creator's picture."""
    with _lock:
        c = get(cid)
        if not c:
            return
        extra_map: dict[str, Any] = dict(extra) if extra is not None else {}
        before = json.dumps(
            [c.get("profiles"), {k: c.get(k) for k in extra_map}],
            sort_keys=True,
            default=str,
        )
        c["profiles"] = {str(k): v for k, v in profiles.items() if k in c["channels"]}
        main = platform_key(str(c["channel"])) if c["channel"] else ""
        c["profile"] = c["profiles"].get(main) or next(iter(c["profiles"].values()), {})
        c.update(extra_map)
        same = re.sub(r'"live_at": [\d.]+', "", before) == re.sub(
            r'"live_at": [\d.]+',
            "",
            json.dumps(
                [c["profiles"], {k: c.get(k) for k in extra_map}],
                sort_keys=True,
                default=str,
            ),
        )
        if same:  # only "checked just now" moved on: remember it, but there is nothing new to save or show
            _mine()[str(c["id"])] = copy.deepcopy(c)
            return
        _write(c)


def log(cid: str | None, msg: str) -> None:
    if not cid or ctx.uid_or_none() is None or not root(cid).exists():
        return
    path = root(cid) / "log.jsonl"
    with _lock:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.time(), "msg": msg}) + "\n")
        try:
            if (
                path.stat().st_size > LOG_MAX_BYTES
            ):  # a stream that runs for weeks must not grow this for ever
                keep = path.read_text(encoding="utf-8", errors="ignore").splitlines()[
                    -LOG_KEEP_LINES:
                ]
                path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except OSError:
            pass
    ctx.bump()


LOG_MAX_BYTES, LOG_KEEP_LINES, LOG_TAIL_BYTES = 1_000_000, 500, 64 * 1024


def read_log(cid: str, n: int = 40) -> list[dict[str, Any]]:
    """The newest n lines, newest first. Only the end of the file is read: the page asks for this all the time."""
    f = root(cid) / "log.jsonl"
    try:
        size = f.stat().st_size
        with f.open("rb") as h:
            h.seek(max(0, size - LOG_TAIL_BYTES))
            raw = h.read()
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="ignore").splitlines()
    if size > LOG_TAIL_BYTES:
        lines = lines[1:]  # the first one starts in the middle of a line
    out: list[dict[str, Any]] = []
    for x in reversed(lines[-n:]):
        try:
            parsed = json.loads(x)
            if isinstance(parsed, dict):
                out.append(parsed)
        except ValueError:
            pass
    return out


def delete(cid: str) -> bool:
    """Delete a creator and its associated files."""
    p = _creator_dir(_root(), cid)
    if not p.exists():
        return False
    shutil.rmtree(str(p))
    # Creator IDs are per user: deleting 'streamer' must not evict another person's 'streamer'.
    with _lock:
        _mem.get(str(ctx.uid()), {}).pop(cid, None)
    ctx.bump()
    return True
