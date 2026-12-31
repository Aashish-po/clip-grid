"""Job pipeline: get video -> audio -> transcript -> AI picks -> rendered clips. One heavy task at a time."""

from __future__ import annotations

import collections
import copy
import hashlib
import json
import logging
import math
import os
import queue
import re
import shutil
import socket
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from . import (
    brain,
    config,
    creators,
    ctx,
    facecam,
    fetch_model,
    games,
    hashtags,
    job_recovery,
    load,
    media,
    quality,
    render,
    roman,
    safe,
    templates,
    transcribe,
    usage,
)
from . import (
    db as _db,
)
from .understand import audio_events as _audio_events_mod
from .understand import vision as review_gate

logger = logging.getLogger(__name__)
_render_slots = threading.BoundedSemaphore(config.RENDER_WORKERS)


class _FairQueue:
    """Whose video is next. Each person has their own line and the lines take turns, so someone who adds ten
    videos does not make everyone else wait behind all ten. Small tasks (re-making one clip) go first."""

    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.quick: collections.deque[Any] = collections.deque()
        self.lines: dict[
            Any, collections.deque[Any]
        ] = {}  # user -> their waiting videos, oldest first
        self.turn: collections.deque[Any] = (
            collections.deque()
        )  # users with something waiting, in the order they will be served
        self.epoch = 0  # goes up whenever the line moves
        self._pos: tuple[float, dict[Any, Any]] = (0.0, {})
        self.running = 0  # videos being worked on right now
        self.last_start = 0.0
        self.held = False  # videos are waiting only because the machine is near full

    def _room(self) -> bool:
        """May one more video start? One always may. More only while the machine has room, and a few seconds
        after the last one started, so its weight is already showing in the measurements."""
        if self.running == 0:
            return True
        return (
            self.running < config.JOB_WORKERS
            and time.time() - self.last_start > 6
            and not load.busy()
        )

    def done(self, job_id: str | None = None) -> None:
        with self.cv:
            self.running = max(0, self.running - 1)
            self.cv.notify_all()
        if job_id is not None:
            try:
                release_job_slot(job_id)
            except Exception as exc:  # noqa: BLE001 - never crash a worker over a slot release
                logger.debug("Ignored exception releasing job slot %s: %r", job_id, exc)

    def put(self, item: Any, user: Any = None) -> None:
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                if user not in self.lines:
                    self.lines[user] = collections.deque()
                    self.turn.append(user)
                self.lines[user].append(item)
            self.epoch += 1
            self.cv.notify()

    def get(self, quick_only: bool = False) -> Any:
        with self.cv:
            while True:
                if _shutdown.is_set():
                    return None
                if self.quick:
                    self.epoch += 1
                    return self.quick.popleft()
                if not quick_only and self.turn:
                    if not self._room():
                        if not self.held:
                            self.held = True
                            self.epoch += 1
                        self.cv.wait(1.0)
                        continue
                    admitted = False
                    for _ in range(len(self.turn)):
                        user = self.turn[0]
                        item = self.lines[user][0]
                        job_id = item[1]
                        try:
                            slot_ok = acquire_job_slot(user, job_id)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("Ignored exception checking job slot: %r", exc)
                            slot_ok = False
                        if slot_ok:
                            self.turn.popleft()
                            self.lines[user].popleft()
                            if self.lines[user]:
                                self.turn.append(user)
                            else:
                                del self.lines[user]
                            self.epoch += 1
                            self.held = False
                            self.running += 1
                            self.last_start = time.time()
                            return item
                        # Rotate capped user to the back so other users are not blocked
                        self.turn.append(self.turn.popleft())
                    if not admitted and not self.held:
                        self.held = True
                        self.epoch += 1
                elif self.held:
                    self.held = False
                    self.epoch += 1
                self.cv.wait(
                    1.0
                )  # looked at again every second: the line moves the moment there is room

    def ahead(self) -> dict[Any, Any]:
        """job id -> how many videos will start before it. Worked out at most once a second."""
        with self.cv:
            if time.time() - self._pos[0] < 1:
                return self._pos[1]
            out, lines, order, n = (
                {},
                {u: list(q) for u, q in self.lines.items()},
                list(self.turn),
                0,
            )
            depth = 0
            while order:
                nxt = []
                for u in order:
                    if depth < len(lines[u]):
                        out[lines[u][depth][1]] = n
                        n += 1
                        if depth + 1 < len(lines[u]):
                            nxt.append(u)
                order, depth = nxt, depth + 1
            self._pos = (time.time(), out)
            return out


# One opaque id per worker process, so leases held by a different (or crashed)
# worker are never confused with this one.
_WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


import random


def _run_locked_tx(fn: Callable[[sa.Connection], Any], max_attempts: int = 6) -> Any:
    """Execute fn(conn) inside an immediate write transaction with busy-retry."""
    for attempt in range(max_attempts):
        try:
            with _db.engine.connect() as conn:
                if _db._SQLITE:
                    # Commit any implicit SQLAlchemy autobegin before issuing BEGIN IMMEDIATE
                    if conn.in_transaction():
                        conn.commit()
                    conn.exec_driver_sql("BEGIN IMMEDIATE")
                else:
                    conn.begin()
                try:
                    result = fn(conn)
                    conn.commit()
                    return result
                except Exception:
                    conn.rollback()
                    raise
        except sa_exc.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == max_attempts - 1:
                raise
            time.sleep(min(0.05 * (2**attempt) + random.uniform(0, 0.03), 1.0))


def _begin_locked(conn: Any) -> None:
    """Start a transaction that blocks concurrent writers immediately.

    SQLite uses BEGIN IMMEDIATE (a write lock is taken up front, serializing
    all workers on this one machine). PostgreSQL uses a plain BEGIN; the count
    checks plus INSERT inside the transaction are the serialization point.
    """
    if _db._SQLITE:
        conn.execute(sa.text("BEGIN IMMEDIATE"))
    else:
        conn.execute(sa.text("BEGIN"))


def acquire_job_slot(user_id: str | None, job_id: str | None) -> bool:
    if job_id is None:
        return True
    now = time.time()
    expires_at = now + config.JOB_LEASE_SECONDS

    def _tx(conn: sa.Connection) -> bool:
        conn.execute(_db.job_leases.delete().where(_db.job_leases.c.expires_at <= now))
        if user_id is not None:
            user_count = conn.execute(
                sa.select(sa.func.count())
                .select_from(_db.job_leases)
                .where(
                    _db.job_leases.c.user_id == user_id,
                    _db.job_leases.c.expires_at > now,
                )
            ).scalar()
            if (user_count or 0) >= config.MAX_ACTIVE_JOBS_PER_USER:
                return False
        global_count = conn.execute(
            sa.select(sa.func.count())
            .select_from(_db.job_leases)
            .where(_db.job_leases.c.expires_at > now)
        ).scalar()
        if (global_count or 0) >= config.JOB_WORKERS:
            return False
        try:
            conn.execute(
                _db.job_leases.insert().values(
                    id=job_id,
                    user_id=user_id or "",
                    worker_id=_WORKER_ID,
                    acquired_at=now,
                    expires_at=expires_at,
                )
            )
        except sa_exc.IntegrityError:
            return False
        return True

    return bool(_run_locked_tx(_tx))


def renew_job_slot(job_id: str | None) -> None:
    """Extend lease TTL while a long job is actively making progress."""
    if job_id is None:
        return
    now = time.time()

    def _tx(conn: sa.Connection) -> None:
        conn.execute(
            _db.job_leases.update()
            .where(
                _db.job_leases.c.id == job_id,
                _db.job_leases.c.worker_id == _WORKER_ID,
            )
            .values(expires_at=now + config.JOB_LEASE_SECONDS)
        )

    try:
        _run_locked_tx(_tx)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception renewing job slot %s: %r", job_id, exc)


def release_job_slot(job_id: str | None) -> None:
    if job_id is None:
        return

    def _tx(conn: sa.Connection) -> None:
        conn.execute(_db.job_leases.delete().where(_db.job_leases.c.id == job_id))

    _run_locked_tx(_tx)


def reclaim_stale_leases() -> list[str]:
    """Remove leases that are expired or whose owning worker process is gone.

    Called at startup. A crashed worker's unexpired lease would otherwise block
    its job slot (and the global/per-user caps) until JOB_LEASE_SECONDS passes.
    Leases from other hosts are left to their expiry: we cannot tell whether
    that process is alive from here.
    """
    now = time.time()

    def _tx(conn: sa.Connection) -> list[str]:
        rows = conn.execute(
            sa.select(
                _db.job_leases.c.id,
                _db.job_leases.c.worker_id,
                _db.job_leases.c.expires_at,
            )
        ).fetchall()
        dead = [
            str(row[0])
            for row in rows
            if float(row[2]) <= now or _worker_gone(str(row[1]))
        ]
        if dead:
            conn.execute(_db.job_leases.delete().where(_db.job_leases.c.id.in_(dead)))
        return dead

    return list(_run_locked_tx(_tx))


def _worker_gone(worker_id: str) -> bool:
    """True if `worker_id` (host:pid:nonce) names a dead process on this host."""
    parts = worker_id.rsplit(":", 2)
    if len(parts) != 3 or parts[0] != socket.gethostname():
        return False
    try:
        pid = int(parts[1])
    except ValueError:
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    return _pid_dead(pid)


def _pid_dead(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        kernel32 = windll.kernel32
        handle = kernel32.OpenProcess(
            0x1000, False, pid
        )  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            kernel32.CloseHandle(handle)
            return False
        # ERROR_INVALID_PARAMETER: no such process. Anything else (e.g. access
        # denied) means we cannot prove it is gone, so treat it as alive.
        return bool(kernel32.GetLastError() == 87)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False
    return False


_q = _FairQueue()
_live_q: queue.Queue[Any] = queue.Queue()  # live clips never wait behind a long video
_jobs: dict[str, Any] = {}
_by_user: dict[
    str, dict[str, Any]
] = {}  # user -> {job id: job}: listing one person's videos never scans everyone's
_lock = threading.RLock()
_shutdown = threading.Event()
on_clip_ready: list[
    Any
] = []  # callbacks (job, clip), run once when a clip first finishes

DEFAULTS = {
    "max_clips": 6,
    "min_len": 15,
    "max_len": 60,
    "style": "bounce",
    "layout": "blur",
    "quality": 720,
    "range_start": None,
    "range_end": None,
    "captions": True,
    "template": "bounce",
    "look": copy.deepcopy(templates.DEFAULT_LOOK),
    "hook_text": "",
    "description_text": "",
    "lang": "en",
}  # lang: the language spoken


_CAMPAIGN_PLATFORMS = frozenset(
    {
        "youtube",
        "twitch",
        "kick",
        "vod",
        "tiktok",
        "instagram",
        "x",
        "twitter",
        "facebook",
        "rumble",
        "vimeo",
    }
)


def validate_source_url(value: Any) -> str:
    """Validate an http/https media URL without credentials or control characters."""
    from urllib.parse import urlsplit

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
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "Give a valid http:// or https:// source link without login details."
        )
    return url


def clean_campaign_options(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize opts['campaign'] while preserving attribution keys and validating guardrails."""
    key = str(raw.get("key") or "").strip()
    if not key:
        raise ValueError("Campaign key is required.")
    mode = str(raw.get("mode") or "vod").strip().lower()
    if mode not in ("vod", "live"):
        raise ValueError("Campaign generation mode must be 'vod' or 'live'.")
    raw_url = raw.get("source_url")
    source_url = validate_source_url(raw_url) if raw_url else ""
    raw_platform = str(raw.get("source_platform") or "").strip().lower()
    source_platform = raw_platform if raw_platform in _CAMPAIGN_PLATFORMS else None
    raw_creator = str(raw.get("creator_id") or "").strip()
    creator_id = raw_creator[:80] if raw_creator else None
    auto_raw = raw.get("auto_submit")
    if isinstance(auto_raw, dict):
        auto_enabled = bool(auto_raw.get("enabled"))
        try:
            top_n_val = int(auto_raw.get("top_n") or 3)
        except (TypeError, ValueError):
            top_n_val = 3
        has_review = "review_before_submit" in auto_raw
        review_before = bool(auto_raw.get("review_before_submit", True))
        has_min_dur = "min_duration_sec" in auto_raw
        try:
            min_dur_val = max(0.0, float(auto_raw.get("min_duration_sec") or 0.0))
        except (TypeError, ValueError):
            min_dur_val = 0.0
        has_req_audio = "require_audio" in auto_raw
        require_audio = bool(auto_raw.get("require_audio", True))
    else:
        auto_enabled = bool(auto_raw)
        top_n_val = 3
        has_review = "review_before_submit" in raw
        review_before = bool(raw.get("review_before_submit", True))
        has_min_dur = False
        has_req_audio = False
        require_audio = True
    raw_targets = raw.get("target_platforms")
    if not isinstance(raw_targets, (list, tuple)) and isinstance(auto_raw, dict):
        raw_targets = auto_raw.get("target_platforms")
    target_platforms = [
        str(p).strip().lower()
        for p in (raw_targets or [])
        if str(p).strip().lower() in _CAMPAIGN_PLATFORMS
    ][:6]
    auto_out: dict[str, Any] = {
        "enabled": auto_enabled,
        "top_n": max(1, min(top_n_val, 10)),
        "min_status": "done",
    }
    if has_review:
        auto_out["review_before_submit"] = review_before
    if has_min_dur:
        auto_out["min_duration_sec"] = min_dur_val
    if has_req_audio:
        auto_out["require_audio"] = require_audio
        auto_out["require_audio"] = require_audio
        auto_out["require_audio"] = require_audio
    if target_platforms:
        auto_out["target_platforms"] = target_platforms
    out: dict[str, Any] = {
        "key": key,
        "title": str(raw.get("title") or "")[:160],
        "brand": str(raw.get("brand") or "")[:120],
        "hashtags": list(raw.get("hashtags") or [])[:10],
        "source_url": source_url or None,
        "source_platform": source_platform,
        "mode": mode,
        "creator_id": creator_id,
        "auto_submit": auto_out,
    }
    if target_platforms:
        out["target_platforms"] = target_platforms
    if mode == "live":
        try:
            cap_val = int(raw.get("max_live_seconds") or 300)
        except (TypeError, ValueError) as e:
            raise ValueError("max_live_seconds must be a whole number.") from e
        out["max_live_seconds"] = max(30, min(cap_val, 14400))
    return out


def _auto_submit_campaign_clips(job: dict[str, Any]) -> None:
    """Attach finished top clips to the job's campaign without ever failing the render job."""
    options = job.get("options")
    campaign = options.get("campaign") if isinstance(options, dict) else None
    if not isinstance(campaign, dict) or not campaign.get("key"):
        return
    auto = campaign.get("auto_submit")
    if not isinstance(auto, dict) or not auto.get("enabled"):
        return
    try:
        from . import campaigns

        campaigns.auto_submit_job_clips(job)
    except Exception as exc:  # noqa: BLE001 - submission/quota errors must not fail a finished render
        logger.warning(
            "Campaign auto-submit failed for job %s: %s",
            job.get("id"),
            exc,
        )


LIMITS = {
    "max_clips": (1, 20),
    "min_len": (5, 120),
    "max_len": (10, 180),
    "quality": (360, 1080),
}


def clean_options(options: Any) -> dict[str, Any]:
    """Only known settings, each inside its allowed range. Raises ValueError on nonsense."""
    out: dict[str, Any] = {}
    for k, v in (options if isinstance(options, dict) else {}).items():
        if k == "look":
            out[k] = templates.clean_look(v)
            continue
        if k == "template":
            if isinstance(v, str) and templates.get(v) is not None:
                out[k] = v
            else:
                out[k] = "bounce"
            continue
        if k == "captions":
            if not isinstance(v, bool):
                raise ValueError("Captions must be on or off.")
            out[k] = v
            continue
        if k in (
            "hook_text",
            "description_text",
        ):  # kept even when empty: it clears the creator's own text for this video
            out[k] = (
                creators.clean_hook(v)
                if k == "hook_text"
                else creators.clean_description(v)
            )
            continue
        if k not in DEFAULTS or v in ("", None):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            try:
                number = float(v)
            except (TypeError, ValueError, OverflowError) as e:
                raise ValueError("That setting must be a finite number.") from e
            if isinstance(v, bool) or not math.isfinite(number):
                raise ValueError("That setting must be a finite number.")
            v = max(lo, min(hi, int(number)))
        elif k == "style":
            v = v if v in render.STYLES else DEFAULTS["style"]
        elif k == "layout":
            v = v if v in render.LAYOUTS else DEFAULTS["layout"]
        elif k == "lang":
            v = v if fetch_model.known(v) else DEFAULTS["lang"]
        elif k == "aspectRatio":
            v = v if v in ("9:16", "1:1", "16:9") else "9:16"
        else:  # range_start, range_end: seconds into the video
            if isinstance(v, bool):
                raise ValueError("That part of the video isn't valid.")
            try:
                v = float(v)
            except (TypeError, ValueError, OverflowError) as e:
                raise ValueError("That part of the video isn't valid.") from e
            if not math.isfinite(v) or v < 0:
                raise ValueError("That part of the video isn't valid.")
        out[k] = v
    if out.get("range_end") is not None and out["range_end"] <= out.get(
        "range_start", 0
    ):
        raise ValueError("The end of the chosen part must be after its start.")
    return out


def job_dir(jid: str) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = (
    "dir",
    "user",
    "source_path",
    "recover",
    "traceback",
    "_checkpoint",
    "_captured",
    "_stage_cache_key",
    "_audio_origin",
)


_PLATFORM_DOMAINS = (
    ("youtube", ("youtube.com", "youtu.be")),
    ("twitch", ("twitch.tv",)),
    ("kick", ("kick.com",)),
    ("tiktok", ("tiktok.com",)),
    ("instagram", ("instagram.com",)),
    ("facebook", ("facebook.com", "fb.watch")),
    ("x", ("x.com", "twitter.com")),
    ("rumble", ("rumble.com",)),
    ("vimeo", ("vimeo.com",)),
    ("trovo", ("trovo.live",)),
    ("dlive", ("dlive.tv",)),
    ("bilibili", ("bilibili.com", "b23.tv")),
)


def source_kind(job: dict[str, Any]) -> str:
    """Coarse source category so the inbox and library can group clips."""
    src = job.get("source") or {}
    if src.get("type") == "file":
        return "upload"
    url = str(src.get("url") or "")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    platform = next(
        (
            name
            for name, domains in _PLATFORM_DOMAINS
            if any(host == d or host.endswith(f".{d}") for d in domains)
        ),
        "",
    )
    live = (
        job.get("kind") == "live"
        or src.get("type") == "live"
        or parsed.path.rstrip("/").endswith("/live")
        or "/live/" in parsed.path
    )
    if platform:
        return f"{platform}_{'live' if live else 'video'}"
    return "live" if live else "other"


def public(job: dict[str, Any]) -> dict[str, Any]:
    """What the browser may see: no server paths, no owner id."""
    out = {k: v for k, v in job.items() if k not in HIDDEN}
    out["source"] = {k: v for k, v in job["source"].items() if k != "path"}
    out["clips"] = [
        {k: v for k, v in c.items() if k not in ("src", "fixed_words", "fixed_for")}
        for c in job["clips"]
    ]
    ai = job.get("ai") or {}
    out["ai"] = {
        "tokens": ai.get("tokens", 0),
        "note": ai.get("note", ""),
        "used": bool(ai.get("model")),
    }  # never the model, never raw errors
    if job.get("status") == "queued":
        n = _q.ahead().get(job["id"])
        if n:
            out["stage"] = (
                f"High demand right now: {n} video{'s' if n != 1 else ''} ahead of yours"
                if _q.held
                else f"Waiting in line: {n} video{'s' if n != 1 else ''} ahead of yours"
            )
        elif n == 0 and _q.held:
            out["stage"] = "High demand right now: yours is next"
    return out


def save(job: dict[str, Any]) -> None:
    ctx.bump(job.get("user"))
    with _lock:
        d = Path(job["dir"])
        for _ in range(5):
            try:
                text = json.dumps(job, indent=1)
                break
            except RuntimeError:  # changed mid-dump by another thread
                time.sleep(0.05)
        else:
            return
        tmp = d / "job.json.tmp"
        tmp.write_text(text, encoding="utf-8")
        _put_in_place(tmp, d / "job.json")


def _put_in_place(tmp: Path, target: Path) -> None:
    """Move the freshly written job.json over the old one.

    Windows refuses this ("Access is denied") for a moment whenever anything else has the old file open: a virus
    scanner, the search indexer, or another part of ClipGrid reading it. A download saves many times a second, so it
    happens, and it used to stop the whole video. So it is tried again a few times, and if the file is still busy
    it is written in place; as a last resort this save is skipped, because the next one carries the same news."""
    for i in range(8):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    try:
        target.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def _set(job: dict[str, Any], **kw: Any) -> None:
    with _lock:
        job.update(kw)
    save(job)


def _remap(path: Any, folder: Path) -> Any:
    """Paths saved before data moved into per-user folders (or on another machine): find the file by name."""
    if path and not Path(path).exists():
        cand = folder / Path(str(path).replace("\\", "/")).name
        if cand.exists():
            return str(cand)
    return path


def _load_file(f: Path, uid: str) -> None:
    try:
        job = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("options", {}).setdefault("captions", True)
    if job.get("source_path"):
        job["source_path"] = _remap(job["source_path"], f.parent)
    if job.get("source", {}).get("path"):
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        # Picked up again as soon as the server is back (jobs.start), from the last finished part of the transcript.
        job.update(
            status="queued",
            stage="Picking up where it stopped",
            error=None,
            resume=True,
        )
    if job.get("status") == "live":
        job.update(
            status="done", stage="Recording paused by a server update", was_live=True
        )
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for c in job.get("clips", []):
        c.setdefault("captions", job["options"]["captions"])
        if "look" not in c:
            c["look"] = templates.for_legacy(
                str(c.get("style", job["options"].get("style", "bounce"))),
                str(c.get("layout", job["options"].get("layout", "blur"))),
                str(c.get("hook", "")),
            )
            c.setdefault("template", str(c.get("style", "bounce")))
        if c.get("src"):
            c["src"] = _remap(c["src"], f.parent / "clips")
        if c.get("status") in ("rendering", "queued"):
            if buffered and not c.get("src"):
                c["status"] = (
                    "queued"  # the stream is still on disk: live.recover() finishes these
                )
                job["recover"] = True
            elif job.get("resume"):
                c["status"] = (
                    "queued"  # the video is being picked up again: this clip is made then
                )
            elif job.get("kind") != "live" and (f.parent / "words.json").is_file():
                c["status"] = (
                    "queued"  # a single clip being re-made: jobs.start() makes it again
                )
                job.setdefault("remake", []).append(c["id"])
            else:
                c.update(
                    status="error",
                    error="Interrupted by a restart. Open it and press Save and re-make.",
                )
    _jobs[job["id"]] = job
    _by_user.setdefault(uid, {})[job["id"]] = job


def load_user(uid: str) -> None:
    d = config.USERS_DIR / uid
    for f in list((d / "jobs").glob("*/job.json")) + list(
        (d / "creators").glob("*/*/*/job.json")
    ):
        _load_file(f, uid)


def load_all() -> None:
    for d in config.USERS_DIR.iterdir():
        if d.is_dir():
            load_user(d.name)


def all_jobs() -> list[Any]:
    """Every user's jobs. Only for background work; never send this to a browser."""
    with _lock:
        return list(_jobs.values())


def restyle() -> int:
    """Apply the account default or named template to clips that are still queued."""
    uid = ctx.uid()
    count = 0
    with _lock:
        jobs = [job for job in _jobs.values() if job.get("user") == uid]
    for job in jobs:
        changed = False
        for clip in job.get("clips", []):
            if clip.get("status") != "queued":
                continue
            tid = clip.get("template")
            look = templates.pick(tid)
            clip["look"] = copy.deepcopy(look)
            clip["template"] = tid or "bounce"
            clip["layout"] = look["layout"]
            clip["captions"] = look["cap"]["show"]
            changed = True
            count += 1
        if changed:
            save(job)
    ctx.bump(uid)
    return count


def list_jobs() -> list[Any]:
    u = ctx.uid()
    with _lock:
        return sorted(
            (dict(j) for j in _by_user.get(u, {}).values()), key=lambda j: -j["created"]
        )


def get(jid: str) -> Any:
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    return job if job and job["user"] == ctx.uid() else None


def busy_count() -> int:
    u = ctx.uid()
    return sum(
        1
        for j in list(_by_user.get(u, {}).values())
        if j["kind"] == "video" and j["status"] in ("queued", "running")
    )


def waiting_total() -> int:
    return sum(
        1
        for j in list(_jobs.values())
        if j["kind"] == "video" and j["status"] == "queued"
    )


def queue_epoch() -> int:
    return _q.epoch


def running_now() -> int:
    return _q.running


def create(
    source: dict[str, Any],
    options: dict[str, Any],
    enqueue: bool = True,
    creator: Any = None,
    kind: str = "video",
) -> dict[str, Any]:
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    c = creators.get(creator) if creator else None
    if c:
        d = creators.root(c["id"]) / ("live" if kind == "live" else "videos") / jid
        base: dict[str, Any] = {
            **DEFAULTS,
            **{
                k: c[k]
                for k in (
                    "max_clips",
                    "min_len",
                    "max_len",
                    "style",
                    "layout",
                    "captions",
                    "lang",
                )
                if k in c
            },
            "hook_text": creators.clean_hook(c.get("hook_text")),
            "description_text": creators.clean_description(c.get("description_text")),
        }
    else:
        d, base, creator = (
            config.user_dir(ctx.uid()) / "jobs" / jid,
            dict(DEFAULTS),
            None,
        )

    # Normalize source for creator-triggered jobs (mode: "page" or "live")
    if "type" not in source and source.get("url"):
        resolved_url, is_live_src = _resolve_creator_source(source)
        source = {
            **source,
            "type": "url",
            "url": resolved_url,
            "is_live": is_live_src,
        }

    opts = {**base, **clean_options(options)}
    opts["template"] = str(opts.get("template") or "bounce")
    opts["look"] = copy.deepcopy(
        templates.pick(opts["template"])
        if not options.get("look")
        else templates.clean_look(options["look"])
    )
    raw_campaign = options.get("campaign") if isinstance(options, dict) else None
    if isinstance(raw_campaign, dict) and raw_campaign.get("key"):
        opts["campaign"] = clean_campaign_options(raw_campaign)
    elif c and str(c.get("campaign_use") or "") in c.get("campaign_keys", []):
        from . import campaigns

        campaign = campaigns.get_own(str(c["campaign_use"]))
        if campaign is not None:
            opts["campaign"] = {
                "key": campaign["key"],
                "title": campaign["title"],
                "brand": campaign["brand"],
                "hashtags": campaign["hashtags"],
            }
    camp_opt = opts.get("campaign")
    if isinstance(camp_opt, dict):
        if camp_opt.get("mode") == "live":
            kind = "live"
            cap_sec = int(camp_opt.get("max_live_seconds") or 300)
            source = {
                **source,
                "is_live": True,
                "live_window_sec": max(30, min(cap_sec, 14400)),
            }
        elif camp_opt.get("source_url") and source.get("type") == "url":
            validate_source_url(source.get("url"))
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    job = {
        "id": jid,
        "user": ctx.uid(),
        "kind": kind,
        "creator": creator,
        "dir": str(d),
        "created": time.time(),
        "source": source,
        "options": opts,
        "status": "queued",
        "stage": "Waiting",
        "progress": 0.0,
        "title": source.get("name", ""),
        "uploader": "",
        "duration": 0,
        "clips": [],
        "error": None,
        "ai": {},
    }
    d.mkdir(parents=True)
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    save(job)
    if enqueue:
        _q.put(("job", jid, None), user=job["user"])
    return job


def enqueue(job: dict[str, Any]) -> None:
    save(job)
    _q.put(("job", job["id"], None), user=job["user"])


def submit(fn: Callable[..., Any]) -> None:
    """Run any heavy task (a render, a cleanup) on the single worker, in order."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_live(fn: Callable[..., Any]) -> None:
    """Live-stream renders and cleanups: their own worker, so a long video can never hold them up."""
    _live_q.put(ctx.bind(fn))


def _live_worker() -> None:
    while not _shutdown.is_set():
        try:
            fn = _live_q.get(timeout=1.0)
        except queue.Empty:
            continue
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def delete(jid: str) -> bool:
    with _lock:
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
    return bool(job)


def cancel(jid: str) -> bool:
    """Mark a queued/running job cancelled without deleting its history."""
    job = get(jid)
    if not job:
        return False
    if job.get("status") in ("done", "failed", "cancelled", "completed"):
        return True
    _set(job, status="cancelled", stage="Cancelled")
    ctx.bump(job.get("user"))
    return True


def request_render(jid: str, cid: str, changes: dict[str, Any]) -> None:
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    new = copy.deepcopy(dict(clip))
    if "captions" in changes:
        new.update(clean_options({"captions": changes["captions"]}))
    for k in ("start", "end"):
        if k in changes:
            new[k] = round(float(changes[k]), 2)
    if (
        "src_offset" in clip
    ):  # live clip: can only move inside the saved piece of stream
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if (
        not (math.isfinite(new["start"]) and math.isfinite(new["end"]))
        or new["start"] < 0
    ):
        raise ValueError("Those times aren't valid.")
    if not 3 <= new["end"] - new["start"] <= 180:
        raise ValueError("A clip can be 3 to 180 seconds long.")
    for k in (
        "hook",
        "title",
        "description",
        "style",
        "layout",
        "template",
        "aspectRatio",
    ):
        if k in changes:
            new[k] = str(changes[k])[
                : {
                    "hook": 60,
                    "title": 100,
                    "description": 2000,
                    "template": 40,
                    "aspectRatio": 10,
                }.get(k, 20)
            ]
    if "look" in changes:
        new["look"] = templates.clean_look(changes["look"])
        new["layout"] = new["look"]["layout"]
        new["captions"] = new["look"]["cap"]["show"]
    elif "template" in changes:
        new["template"] = str(changes["template"])
        new["look"] = templates.pick(new["template"])
    if "hashtags" in changes:
        new["hashtags"] = clean_hashtags(changes["hashtags"])
    if "export_mode" in changes:
        # A bundle makes the clip once per platform; anything else clears it.
        new["export_mode"] = "bundle" if changes["export_mode"] == "bundle" else ""
    if new.get("style") not in render.STYLES:
        new["style"] = DEFAULTS["style"]
    if new.get("layout") not in render.LAYOUTS:
        new["layout"] = DEFAULTS["layout"]
    clip.update(new, status="queued")
    save(job)
    _q.put(("clip", jid, cid))


def clean_hashtags(v: Any) -> list[Any]:
    """Hashtags typed by a person ("#funny gaming") or sent by the page as a list: plain words, at most 12."""
    if isinstance(v, str):
        v = v.split()
    if not isinstance(v, list):
        # ValueError (not TypeError) is intentional: callers map it to an HTTP 400.
        raise ValueError("Hashtags must be words separated by spaces.")  # noqa: TRY004
    tags = [re.sub(r"\W", "", str(h))[:30] for h in v[:50] if isinstance(h, (str, int))]
    return [t for t in tags if t][:12]


def save_post_text(
    job: dict[str, Any], clip: dict[str, Any], changes: dict[str, Any]
) -> None:
    """Change a clip's title, description, hook, transcript and hashtags without making the clip again. Posting reads them
    from the clip when it uploads, so the next post (or one still waiting in the queue) uses the new text."""
    text: dict[str, Any] = {
        k: str(changes[k] or "")[
            : {"title": 100, "description": 2000, "hook": 80, "transcript": 8000}[k]
        ]
        for k in ("title", "description", "hook", "transcript")
        if k in changes and changes[k] is not None
    }
    if "hashtags" in changes:
        text["hashtags"] = clean_hashtags(changes["hashtags"])
    if (
        clip.get("hashtags_in_description")
        and not clip.get("fixed_description")
        and text
    ):
        # This clip's description ends with its hashtags, and posting does not add them again. So the
        # description is put back together from the Hashtags box: the words, then one line of tags.
        desc = hashtags._TAG_IN_TEXT.sub(
            "", text.get("description", clip.get("description") or "")
        ).strip()
        line = " ".join(
            "#" + t for t in text.get("hashtags", clip.get("hashtags") or [])
        )
        text["description"] = ((desc + "\n\n" + line).strip() if desc else line)[:2000]
    with _lock:
        clip.update(text)
    save(job)
    side = (
        Path(job["dir"]) / "clips" / f"{clip['id']}.json"
    )  # the copy that sits next to the video file
    try:
        if side.is_file():
            side.write_text(
                json.dumps(
                    {**json.loads(side.read_text(encoding="utf-8")), **text}, indent=1
                ),
                encoding="utf-8",
            )
    except (OSError, ValueError):
        pass


def spoken_in(job: dict[str, Any], clip: dict[str, Any]) -> str:
    """What is said during a clip: words.json first, then the words held on the
    job or clip itself (live recordings keep them in memory until finalized)."""
    try:
        words = json.loads(
            (Path(job["dir"]) / "words.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        words = list(job.get("words") or clip.get("words") or [])
    if not isinstance(words, list):
        words = []
    start = _f(clip.get("start"))
    end = _f(clip.get("end"))
    return " ".join(
        str(w.get("w", ""))
        for w in words
        if isinstance(w, dict) and start - 0.5 <= _f(w.get("s")) <= end + 0.5
    ).strip()


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1.0


def transcript_rev(words: list[Any]) -> str:
    """Short fingerprint of the source transcript: a clip is out of date when it differs."""
    return hashlib.sha256(
        json.dumps(words, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:12]


def load_words(job: dict[str, Any]) -> list[Any]:
    """The job's master transcript: words.json first, then the words kept on the job itself."""
    try:
        words = json.loads(
            (Path(job["dir"]) / "words.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        words = list(job.get("words") or [])
    return words if isinstance(words, list) else []


def edit_transcript(job: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Change the master transcript once, then mark only the clips that overlap it for a new caption.

    `changes` is {"edits": [{"s": 1.2, "w": "new"}...]} (words matched by their start second) or
    {"find": "clipgrid", "replace": "ClipGrid", "case": false} for a whole-video replace. A changed word keeps
    its timing, and the edit is written once at the end, not per word.
    """
    words = load_words(job)
    if not words:
        raise ValueError("This video has no transcript to edit yet.")
    before = transcript_rev(words)
    touched: list[tuple[float, float]] = []
    edits = changes.get("edits")
    if isinstance(edits, list):
        by_start = {round(_f(w.get("s")), 2): w for w in words if isinstance(w, dict)}
        for edit in edits[:500]:
            if not isinstance(edit, dict):
                continue
            w = by_start.get(round(_f(edit.get("s")), 2))
            if not w or not str(edit.get("w", "")).strip():
                continue
            touched.append((_f(w.get("s")), _f(w.get("e"))))
            w["w"] = str(edit["w"]).strip()[:80]
    elif isinstance(changes.get("find"), str):
        find = changes["find"]
        replace = str(changes.get("replace") or "")
        if not find.strip() or len(find) > 80 or len(replace) > 80:
            raise ValueError("Type what to find, and what to put in its place.")
        flags = 0 if changes.get("case") else re.IGNORECASE
        pattern = re.compile(re.escape(find), flags)
        for w in words:
            if not isinstance(w, dict):
                continue
            old = str(w.get("w", ""))
            new = pattern.sub(replace, old)
            if new != old:
                touched.append((_f(w.get("s")), _f(w.get("e"))))
                w["w"] = new
    else:
        raise ValueError("Send the words to change, or a find and a replace.")  # noqa: TRY004
    if not touched:
        return {"ok": True, "changed": 0, "rev": before, "clips": []}
    path = Path(job["dir"]) / "words.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    tmp.replace(
        path
    )  # once for the whole edit: a 3-hour stream is tens of thousands of words
    rev = transcript_rev(words)
    lo = min(s for s, _ in touched)
    hi = max(e for _, e in touched)
    dirty = []
    with _lock:
        for clip in job["clips"]:
            if clip.get("status") in ("queued", "rendering"):
                continue
            if _f(clip.get("start")) <= hi and _f(clip.get("end")) >= lo:
                # fixed_words is keyed only by the clip span, so it would otherwise be reused as is.
                clip.pop("fixed_words", None)
                clip.pop("fixed_for", None)
                clip.update(transcript_rev=rev, captions_dirty=True)
                dirty.append(clip["id"])
    save(job)
    return {"ok": True, "changed": len(touched), "rev": rev, "clips": dirty}


def clip_captions(job: dict[str, Any], clip: dict[str, Any]) -> list[dict[str, Any]]:
    """The words on screen for this clip, resolved right now: no render, no AI call.

    The clip window is cut out of the master transcript and its times start again at zero, exactly as
    render_one does it, so a caption edited in the transcript shows up in the preview at once.
    """
    start, end = _f(clip.get("start")), _f(clip.get("end"))
    return [
        dict(w, s=round(_f(w.get("s")) - start, 2), e=round(_f(w.get("e")) - start, 2))
        for w in load_words(job)
        if isinstance(w, dict)
        and start - 1 <= _f(w.get("s")) <= end + 1
        and str(w.get("w", "")).strip() != ">>"
    ]


def _review_candidate(
    job: dict[str, Any], clip: dict[str, Any], local: dict[str, Any], video: Path
) -> dict[str, Any]:
    """UN-06 on the rendered clip: pass 1 (contact sheets) then pass 2 (boundaries).

    Capped at CLIPGRID_REVIEW_MAX_CANDIDATES per video-hour: beyond the cap the clip
    proceeds un-reviewed with a limitation, so cost stays bounded."""
    if not config.VISION_REVIEW:
        return {
            "promoted": True,
            "closed": False,
            "reason": "review off",
            "limitations": ["review off"],
        }
    hours = max(1.0, float(job.get("duration") or 0) / 3600.0)
    cap = int(config.REVIEW_MAX_CANDIDATES * hours)
    seen = int(job.get("_reviewed", 0))
    if seen >= cap:
        return {
            "promoted": True,
            "closed": False,
            "reason": "review candidate cap reached",
            "limitations": ["review candidate cap reached"],
        }
    job["_reviewed"] = seen + 1
    job_dir = Path(job["dir"]) / "review" / str(clip["id"])
    job_dir.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, float(local.get("end", 0)) - float(local.get("start", 0)))
    # The rendered clip file starts at local time 0, so no t0 shift is needed.
    return review_gate.fire_review(video, job_dir, duration=duration)


def render_one(
    job: dict[str, Any],
    clip: dict[str, Any],
    words: Any,
    began: dict[Any, Any] | None = None,
) -> None:
    if began is not None:
        began[clip["id"]] = time.monotonic()
    # Governor: never render while the machine (or GPU) is hot. New work waits for room, backing off,
    # and waiting is not clip work: the deadline below runs only once the machine let the clip through.
    clip["status"] = "queued"
    save(job)
    if not load.wait_for_room(
        stop=lambda: clip.get("status") == "error", seconds=BUSY_WAIT_MINUTES * 60
    ):
        clip.update(status="error", error=BUSY_LATE)
        creators.log(
            job["creator"],
            f"Clip could not start, the machine stayed busy: {clip.get('title') or clip.get('hook') or clip['id']}",
        )
        save(job)
        return
    if clip.get("status") == "error":
        return
    if began is not None:
        began[clip["id"]] = time.monotonic()
    d = Path(job["dir"])
    try:
        if not clip.get("src") and not job.get("source_path"):
            _piece_again(job, clip)
        off = clip.get("src_offset", 0.0)
        src = Path(clip["src"]) if clip.get("src") else Path(job["source_path"])
        if not clip.get("src"):
            clip["end"] = min(clip["end"], job["duration"])
        local = copy.deepcopy(
            dict(
                clip,
                start=clip["start"] - off,
                end=clip["end"] - off,
                hook=roman.to_roman(clip.get("hook") or ""),
            )
        )
        near = (
            _caption_words(job, clip, words, off) if clip.get("captions", True) else []
        )
        if began is not None:
            began.pop(clip["id"], None)
        if clip.get("status") == "error":
            return
        if not _render_slots.acquire(timeout=CLIP_MINUTES * 60):
            raise TimeoutError(
                "The render queue stayed busy too long. Try making this clip again."
            )
        try:
            if clip.get("status") == "error":
                return
            if began is not None:
                began[clip["id"]] = time.monotonic()
            clip["status"] = "rendering"
            save(job)
            with media._stage_timer("clip_render", f"{job['id']}:{clip['id']}"):
                out = render.render_clip(
                    src,
                    d / "clips",
                    clip["id"],
                    local,
                    near,
                    job["width"],
                    job["height"],
                )
            if began is not None:
                began.pop(clip["id"], None)
        finally:
            _render_slots.release()
        # A watchdog may have marked the clip while FFmpeg was finishing.
        if clip.get("status") == "error":
            return
        promoted = True
        if config.VISION_REVIEW:
            # UN-06: two passes on the rendered file; only two approvals promote the clip.
            verdict = _review_candidate(job, clip, local, d / "clips" / out["file"])
            clip["review"] = verdict
            promoted = bool(verdict.get("promoted"))
            if not promoted:
                clip.update(
                    rejected=True,
                    error=f"AI review: {verdict.get('reason') or 'not approved'}",
                )
                creators.log(
                    job["creator"],
                    "Clip not promoted by AI review: "
                    f"{clip.get('title') or clip.get('hook') or clip['id']}",
                )
        clip.update(
            out,
            status="done",
            version=clip.get("version", 0) + 1,
            error=None if promoted else clip.get("error"),
            captions_dirty=False,
            transcript_rev=transcript_rev(words)
            if words
            else clip.get("transcript_rev"),
        )
        post = {
            k: clip[k]
            for k in (
                "title",
                "description",
                "hashtags",
                "hook",
                "start",
                "end",
                "score",
            )
        }
        (d / "clips" / f"{clip['id']}.json").write_text(
            json.dumps(post, indent=1), encoding="utf-8"
        )
        if clip["version"] == 1:
            clip.setdefault("made_at", time.time())
            if not clip.get("rejected"):
                creators.log(
                    job["creator"],
                    f"Clip ready (score {clip['score']}): {clip['title'] or clip['hook']}",
                )
            save(job)
            for fn in [] if clip.get("rejected") else on_clip_ready:
                try:
                    fn(job, clip)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=safe.friendly(e, 400))
        creators.log(job["creator"], f"Clip failed: {safe.friendly(e, 200)}")
    save(job)


def _caption_words(
    job: dict[str, Any], clip: dict[str, Any], words: Any, off: Any
) -> list[Any]:
    span = [
        round(clip["start"], 2),
        round(clip["end"], 2),
        "en2",
    ]  # "en2": captions made always-English
    if (
        clip.get("fixed_for") == span
        and clip.get("fixed_words")
        and not any(roman.needs_roman(w.get("w", "")) for w in clip["fixed_words"])
    ):
        raw = clip[
            "fixed_words"
        ]  # already tidied for this exact span: no second AI call
    else:
        raw = [
            w
            for w in words
            if clip["start"] - 1 <= w["s"] <= clip["end"] + 1
            and str(w.get("w", "")).strip() != ">>"
        ]
        try:
            usage.set_context(job.get("creator"), job.get("title") or "")
            raw = brain.english_captions(
                raw,
                job.get("lang") or "",
                job.get("title") or "",
                youtube_english=lambda: _english_part(job, clip),
            )
            clip.update(fixed_words=raw, fixed_for=span)
        except Exception as exc:  # noqa: BLE001 - captions still render with the words as heard
            logger.debug("English caption translation failed: %s", exc)
    # the last word on it: whatever was said, nothing is drawn in Hindi or Urdu script
    return [dict(w, s=w["s"] - off, e=w["e"] - off) for w in roman.words(raw)]


CLIP_MINUTES = float(
    config.env("CLIPGRID_CLIP_MINUTES", "15")
)  # the longest one clip may take to make
BUSY_WAIT_MINUTES = float(
    config.env("CLIPGRID_BUSY_WAIT_MINUTES", "15")
)  # how long a clip may wait for the machine to free up before it is told plainly
BUSY_LATE = "The machine stayed too busy to make this clip. Close some other apps and press Save and re-make."


def _wait_for_clips(
    job: dict[str, Any], futures: Any, began: dict[Any, Any], workers: int
) -> None:
    """Bound preparation and active rendering; waiting for a slot or for the machine does not count."""
    left = list(futures)
    abandoned: list[Future[None]] = []
    late = "This clip took too long and was stopped. Open it and press Save and re-make to try again."
    while left:
        still = []
        for f, clip in left:
            if f.done():
                f.result()
                continue
            t = began.get(clip["id"])
            expired = t is not None and time.monotonic() - t > CLIP_MINUTES * 60
            stranded = (
                t is None
                and sum(task.running() for task in abandoned) >= workers
                and f.cancel()
            )
            if expired or stranded:
                if expired:
                    abandoned.append(f)
                clip.update(status="error", error=late)
                creators.log(
                    job["creator"],
                    f"Clip stopped after {CLIP_MINUTES:g} minutes: {clip.get('title') or clip.get('hook') or clip['id']}",
                )
                save(job)
                continue
            still.append((f, clip))
        left = still
        if left:
            time.sleep(1)


def _english_part(job: dict[str, Any], clip: dict[str, Any]) -> list[Any] | None:
    """YouTube's English captions for just this clip, for a video in another language. Fetched once per video."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    f = Path(job["dir"]) / "words_en.json"
    if f.is_file():
        en = json.loads(f.read_text(encoding="utf-8"))
    else:
        try:
            en = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses its translations: the AI translates instead
            en = []
        f.write_text(
            json.dumps(en), encoding="utf-8"
        )  # asked once per video, refused or not
    return [w for w in en if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


LONG_VIDEO = 40 * 60  # above this, fetch only the pieces that become clips
PAD = 8  # seconds kept either side of a fetched piece, so clips can be re-trimmed
AUDIO_CONTEXT = PAD + 20 + 1.5  # correlation search and caption refinement context


def _source_range(options: dict[str, Any], duration: float) -> tuple[float, float]:
    """Validate before transfers without changing persisted options/checkpoint keys."""
    start = options.get("range_start")
    end = options.get("range_end")
    for value in (start, end):
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError("That part of the video isn't valid.")
    start = start if start is not None else 0.0
    # Old saved jobs used zero for an unspecified end.
    if end == 0:
        end = None
    end = (
        end if end is not None else (duration or start + config.MAX_VIDEO_HOURS * 3600)
    )
    if duration > 0:
        end = min(end, duration)
    if end <= start:
        raise ValueError("Choose a range containing audio.")
    if end - start > config.MAX_VIDEO_HOURS * 3600:
        raise RuntimeError(
            f"That is longer than {config.MAX_VIDEO_HOURS:g} hours. Choose a shorter part of it under Options."
        )
    return float(start), float(end)


def _audio_slice(
    job: dict[str, Any], audio: Any, start: int, end: int
) -> tuple[Any, int]:
    """Translate absolute sample bounds into a bounded buffer and its actual start."""
    origin = job.get("_audio_origin", 0)
    a = max(0, min(len(audio), start - origin))
    b = max(a, min(len(audio), end - origin))
    return audio[a:b], origin + a


def _piece_again(job: dict[str, Any], clip: dict[str, Any]) -> None:
    """Remaking a clip whose own piece of the video was never fetched (its first try failed) and whose whole video
    is not here: fetch the piece now, cut exactly at the asked time, so no sound matching is needed."""
    src = job.get("source") or {}
    if src.get("type") != "url" or not src.get("url"):
        raise RuntimeError(
            "The original video is no longer here, so this clip can't be made again. Add the video again."
        )
    d = Path(job["dir"])
    want = max(0.0, clip["start"] - PAD)
    until = (
        clip["end"] + PAD
        if not job.get("duration")
        else min(job["duration"], clip["end"] + PAD)
    )
    try:
        piece = media.download_section(
            src["url"],
            d / "clips",
            f"{clip['id']}.src",
            want,
            until,
            int(job["options"]["quality"]),
            exact=True,
        )
        meta = media.probe(piece)
    except Exception as e:
        raise RuntimeError(
            f"Could not fetch this part of the video: {safe.friendly(e, 250)}"
        ) from e
    clip.update(
        src=str(piece),
        src_offset=round(want, 2),
        src_end=round(want + meta["duration"], 2),
    )
    clip["end"] = min(clip["end"], clip["src_end"])
    job.setdefault("width", meta["width"])
    job.setdefault("height", meta["height"])


def _fetch_piece(job: dict[str, Any], clip: dict[str, Any], full_audio: Any) -> None:
    """Long videos: download just this clip's stretch and pin down exactly where it starts."""
    d = Path(job["dir"])
    o = job["options"]
    try:
        want = max(0.0, clip["start"] - PAD)
        piece = media.download_section(
            job["source"]["url"],
            d / "clips",
            f"{clip['id']}.src",
            want,
            min(job["duration"], clip["end"] + PAD),
            int(o["quality"]),
        )
        wav = d / "clips" / f"{clip['id']}.wav"
        media.extract_audio(piece, wav)
        part = media.load_audio(wav)
        wav.unlink(missing_ok=True)
        meta = media.probe(piece)
        with media._stage_timer("piece_alignment", f"{job['id']}:{clip['id']}"):
            off = media.find_offset(
                full_audio, part, want, origin=job.get("_audio_origin", 0)
            )
        clip.update(
            src=str(piece),
            src_offset=round(off, 2),
            src_end=round(off + meta["duration"], 2),
        )
        clip["start"], clip["end"] = (
            max(clip["start"], clip["src_offset"]),
            min(clip["end"], clip["src_end"]),
        )
        job.setdefault("width", meta["width"])
        job.setdefault("height", meta["height"])
    except Exception as e:  # noqa: BLE001
        clip.update(
            status="error",
            error=f"Could not fetch this part of the video: {safe.friendly(e, 250)}",
        )


BLOCK = 10 * 60  # long videos are transcribed and clipped one block at a time
PROGRESSIVE_FROM = 20 * 60


def _covers(words: list[Any], start: float, end: float) -> bool:
    """Is a borrowed transcript good enough to find clips with? It has to reach the end of the part being clipped
    and have a normal amount of talking in it; otherwise our own model writes the transcript."""
    inside = [w for w in words if start <= w["s"] <= end]
    minutes = max(0.5, (end - start) / 60)
    return len(inside) >= 25 * minutes and inside[-1]["s"] >= start + 0.85 * (
        end - start
    )


def _facecam(job: dict[str, Any]) -> list[Any] | None:
    """Where the webcam is in the source: once for the whole video, for every clip of it.

    Only a sure answer is used. A box that is a scoreboard drawn over the game would
    put a picture of a scoreboard in the corner of the clip. One frame is also shown to
    the AI, which tells a person from a game character better than any measurement can;
    what it says is measured again on the picture, so it cannot do any harm."""
    path = job.get("source_path")
    if not path or not Path(path).is_file():
        return None
    try:
        box = facecam.detect(path, ask=brain.look_for_facecam)
    except Exception:  # noqa: BLE001 - a missing facecam is not a failure
        return None
    if not box or box.get("conf") != "high":
        return None
    job["facecam"] = [box["x"], box["y"], box["w"], box["h"]]
    return cast("list[Any]", job["facecam"])


def _sync_creator_after_job(
    creator_id: str | None,
    clips_added: int = 0,
    failed: bool = False,
    user_id: str | None = None,
) -> None:
    if not creator_id:
        return
    from sqlalchemy import select, update

    from . import db as _db

    own = [_db.creators_table.c.id == creator_id]
    if user_id:
        own.append(_db.creators_table.c.user_id == user_id)
    with _db.engine.begin() as conn:
        row = conn.execute(
            select(_db.creators_table.c.auto_clip_live).where(*own)
        ).first()
        auto_clip = row[0] if row else False

        values: dict[str, Any] = {
            "workflow_stage": "monitoring"
            if failed and auto_clip
            else "ready"
            if not failed
            else "idle",
            "active_job_id": None,
        }
        if not failed and clips_added > 0:
            values["clips_generated"] = (
                _db.creators_table.c.clips_generated + clips_added
            )

        conn.execute(update(_db.creators_table).where(*own).values(**values))


def _prepare_job(job: dict[str, Any]) -> tuple[list[Any], int]:
    src = job["source"]
    # Which game this is: what the creator set, or what the title says. It decides the extra rules the AI
    # reads and the tags every post carries.
    game = job.get("game") or ""
    if not game and job.get("creator"):
        try:
            game = (creators.get(job["creator"]) or {}).get("game") or ""
        except Exception:  # noqa: BLE001
            game = ""
    if not game:
        game = games.detect(job["title"], src.get("name"))[0] or ""
    if game and job.get("game") != game:
        job["game"] = game
    usage.set_context(job["creator"], job["title"] or src.get("name"))
    key = job_recovery.cache_key(job)
    cp = job.get("_checkpoint") or {}
    resume = job.pop("resume", False)
    if resume and cp.get("key", key) != key and job.get("clips"):
        raise RuntimeError(
            "The source or options changed. Start a new job to keep the existing clips intact."
        )
    if resume and cp.get("key", key) == key:
        words, heard = job_recovery.restore(job, key)
        if not heard:
            job["_checkpoint"] = {"key": key}
        job.setdefault("done_blocks", 0)
        _set(job, status="running", stage="Picking up where it stopped", error=None)
        return words, heard
    job["_checkpoint"] = {"key": key}
    _set(
        job,
        status="running",
        stage="Getting the audio",
        progress=0.03,
        error=None,
        clips=[],
        ai={},
        done_blocks=0,
    )
    return [], 0


def _prepare_speech(job: dict[str, Any], speech: str) -> None:
    src = job["source"]
    if (
        speech == fetch_model.DEFAULT
        and not transcribe.model_ready()
        and not transcribe.REMOTE
    ):
        _set(job, stage="Getting the speech model (one time, about 480 MB)")
        fetch_model.ensure()
        _set(job, stage="Getting the audio")
    could_borrow = (
        src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"])
    )
    if (
        speech != fetch_model.DEFAULT
        and not transcribe.REMOTE
        and not could_borrow
        and fetch_model.status(speech) == "missing"
    ):
        fetch_model.ensure(
            speech, start=False
        )  # says what to do, before any time is spent on the download


def _download_source(
    job: dict[str, Any], fetch: ThreadPoolExecutor
) -> tuple[Any, bool, Any]:
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    video = None
    meta = media.info(src["url"])
    if meta["kind"] != "video":
        raise RuntimeError(
            "That link is a channel or playlist, not a single video. Paste the link of one video."
        )
    start, end = _source_range(o, meta["duration"])
    if meta["is_live"]:
        raise RuntimeError(
            "This link is a live stream, so it would never finish downloading. Open the creator, "
            "put this link under Setup, and press Start recording instead."
        )
    _set(
        job,
        title=meta["title"],
        uploader=meta["uploader"],
        duration=meta["duration"],
    )
    if not job.get("thumb") and media.save_thumb(d, url=src["url"]):
        _set(job, thumb=True)
    usage.set_context(job["creator"], meta["title"])
    selected = o.get("range_start") is not None or o.get("range_end") is not None
    pieces = selected or meta["duration"] > LONG_VIDEO or meta["duration"] <= 0
    if (
        not pieces
    ):  # shorter video: fetch all of it in the background while the audio is worked on
        video = fetch.submit(media.download, src["url"], d, int(o["quality"]))
    seen = [-1.0]

    def got(
        p: Any,
    ) -> None:  # the bar moves in whole percents: no need to save the file a hundred times a second
        if p - seen[0] >= 0.01 or p >= 1:
            seen[0] = p
            _set(job, progress=0.03 + 0.1 * p)

    job["_audio_origin"] = 0
    if pieces:
        # Normalize the origin once; every consumer works in integer 16 kHz samples.
        job["_audio_origin"] = int(max(0.0, start - AUDIO_CONTEXT) * 16000)
        audio_start = job["_audio_origin"] / 16000
        audio_end = min(meta["duration"] or end + AUDIO_CONTEXT, end + AUDIO_CONTEXT)
        audio_file = media.download_audio(
            src["url"], d, got, start=audio_start, end=audio_end
        )
    else:
        audio_file = media.download_audio(src["url"], d, got)
    return audio_file, pieces, video


def _prepare_source(
    job: dict[str, Any], fetch: ThreadPoolExecutor
) -> tuple[Any, bool, Any]:
    d = Path(job["dir"])
    src = job["source"]
    if src.get("is_live"):
        audio_file = d / "live_window.mp4"
        if not job.get("_captured"):
            _set(job, stage="Capturing live stream window")
            _capture_live_window(
                src["url"], audio_file, int(src.get("live_window_sec", 300))
            )
            job["_captured"] = True
        src = {"type": "file", "path": str(audio_file)}
    if src["type"] == "url":
        audio_file, pieces, video = _download_source(job, fetch)
    else:
        job["_audio_origin"] = 0
        video = None
        pieces, audio_file = False, Path(src["path"])
        info = media.probe(audio_file)
        _source_range(job["options"], info["duration"])
        if info["duration"] > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(
                f"That video is longer than {config.MAX_VIDEO_HOURS:g} hours, which is the limit."
            )
        _set(
            job,
            source_path=str(audio_file),
            width=info["width"],
            height=info["height"],
            duration=info["duration"],
        )
        if not job.get("thumb") and media.save_thumb(d, video=audio_file):
            _set(job, thumb=True)
    wav = d / "audio.wav"
    if src["type"] == "url" and pieces:
        media.extract_audio(audio_file, wav, reset_timestamps=True)
    else:
        media.extract_audio(audio_file, wav)
    audio = media.load_audio(wav)
    wav.unlink(missing_ok=True)
    if src["type"] == "url":
        audio_file.unlink(missing_ok=True)
    if not job["duration"]:
        job["duration"] = min(
            (job.get("_audio_origin", 0) + len(audio)) / 16000,
            (job["options"].get("range_start") or 0) + config.MAX_VIDEO_HOURS * 3600,
        )
    return audio, pieces, video


def _video_download(
    job: dict[str, Any], video: Any, notes: list[str]
) -> Callable[[], Any]:
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    vlock, vstate = threading.Lock(), {}

    def whole_video() -> Any:
        """Wait for the background download once; retry it, or give up and use pieces."""
        with vlock:
            if "path" not in vstate:
                path = None
                try:
                    if video is not None:
                        path = video.result()
                except Exception as e:  # noqa: BLE001 - sites sometimes refuse a download
                    notes.append(
                        f"Video download refused once ({str(e)[-80:]}), retrying"
                    )
                    try:
                        path = media.download(src["url"], d, int(o["quality"]))
                    except Exception as e2:  # noqa: BLE001
                        notes.append(
                            f"Whole-video download failed ({str(e2)[-80:]}), fetching clip parts instead"
                        )
                if path:
                    info = media.probe(path)
                    job.update(
                        source_path=str(path),
                        width=info["width"],
                        height=info["height"],
                    )
                vstate["path"] = path
            return vstate["path"]

    return whole_video


def _clip_renderer(
    job: dict[str, Any],
    audio: Any,
    lo: int,
    hi: int,
    pieces: bool,
    video: Any,
    yt_model: str,
    notes: list[str],
    exact: dict[Any, Any],
    began: dict[Any, Any],
) -> Callable[..., None]:
    src = job["source"]
    whole_video = _video_download(job, video, notes)

    def make(clip: dict[str, Any], words_now: Any, audio: Any = audio) -> None:
        began[clip["id"]] = time.monotonic()
        if (
            src["type"] == "url"
            and not src.get("is_live")
            and (pieces or not whole_video())
        ):
            _fetch_piece(job, clip, audio)
        if clip["status"] != "error" and clip.get("captions", True) and yt_model:
            # The clip was found with YouTube's transcript. What is shown on screen comes from our own model,
            # run on just this clip: full punctuation, nothing blanked out, timings to the word.
            a0, b0 = (
                max(lo, int((clip["start"] - 1.5) * 16000)),
                min(hi, int((clip["end"] + 1.5) * 16000)),
            )
            try:
                clip_audio, a0 = _audio_slice(job, audio, a0, b0)
                tw = [
                    dict(
                        w,
                        s=round(w["s"] + a0 / 16000, 2),
                        e=round(w["e"] + a0 / 16000, 2),
                    )
                    for w in transcribe.transcribe(clip_audio, lang=yt_model)
                ]
            except Exception:  # noqa: BLE001 - the clip is still made, with YouTube's words
                tw = []
            if len(tw) >= 3:
                exact[clip["id"]] = (a0 / 16000, b0 / 16000, tw)
                words_now = tw
        if clip["status"] != "error":
            render_one(job, clip, words_now, began)

    return make


def _transcript_source(
    job: dict[str, Any], speech: str, lo: int, hi: int
) -> tuple[Any, str]:
    src = job["source"]
    yt = None
    if (
        src["type"] == "url"
        and not src.get("is_live")
        and config.YT_TRANSCRIPT
        and media.is_youtube(src["url"])
    ):
        try:
            yt = media.youtube_words(src["url"])
        except Exception:  # noqa: BLE001 - no transcript to borrow: ours is written as usual
            yt = None
        if yt and not _covers(yt[0], lo / 16000, hi / 16000):
            yt = None
        job["transcript_from"] = "youtube" if yt else "own"
    # The language spoken decides the captions: YouTube's word for it when its transcript is used, else the choice made.
    job["lang"] = yt[1] if yt else speech
    # A clip found with YouTube's transcript gets its on-screen words from our own model, when there is one here
    # for the language YouTube says was spoken (English always; others once they are downloaded).
    yt_code = yt[1].lower().split("-")[0] if yt else ""
    yt_model = (
        yt_code
        if fetch_model.known(yt_code)
        and (yt_code == fetch_model.DEFAULT or fetch_model.ready(yt_code))
        else ""
    )
    if (
        not yt
        and speech != fetch_model.DEFAULT
        and not transcribe.REMOTE
        and not fetch_model.ready(speech)
    ):
        if fetch_model.state[speech]["doing"]:
            _set(
                job,
                stage=f"Waiting for the {fetch_model.label(speech)} speech model to finish downloading",
            )
        fetch_model.ensure(
            speech, start=False
        )  # waits for a download already running, else says what to do
    return yt, yt_model


def _discover_block(
    job: dict[str, Any],
    bw: list[Any],
    db: Any,
    a: int,
    b: int,
    lo: int,
    bi: int,
    remaining: int,
    statics: Any,
    notes: list[str],
    audio: Any = None,
) -> list[Any]:
    o = job["options"]
    game = job.get("game", "")
    shift = a / 16000
    left = int(o["max_clips"]) - len(job["clips"])
    if left <= 0 or len(bw) < 8:
        return []
    quota = max(1, math.ceil(left / remaining))
    s0 = int((a - lo) / 16000)
    found, ai = brain.find_clips(
        bw,
        db[s0 : s0 + int((b - a) / 16000) + 1],
        (b - a) / 16000,
        job["title"],
        job["uploader"],
        quota,
        int(o["min_len"]),
        int(o["max_len"]),
        notes.append,
        game=game,
        audio_events=_block_events(job, audio, a, b),
    )
    logger.info(
        "job %s block %s: find_clips returned %d (quota=%d, max_clips=%s)",
        job["id"],
        bi,
        len(found),
        quota,
        o.get("max_clips"),
    )
    previous = job.get("ai") or {}
    job["ai"] = {
        "tokens": previous.get("tokens", 0) + ai.get("tokens", 0),
        "model": ai.get("model") or previous.get("model"),
        "note": "",
        "log": notes[-5:],
        # Per job: how many candidate clips the self-contained boundary check refused,
        # and whether an AI stage was skipped for a budget.
        "boundary_rejected": previous.get("boundary_rejected", 0)
        + ai.get("boundary_rejected", 0),
        "degraded": bool(previous.get("degraded")) or bool(ai.get("degraded")),
    }
    if ai.get("note"):
        notes.append(ai["note"])
    # Filter out clips that sit mostly in ad breaks or static screens
    keep = []
    if found and statics:
        for c in found:
            a_s, b_s = c["start"] + shift, c["end"] + shift
            inside = quality.static_overlap(a_s, b_s, statics)
            if inside > 0.5 * max(1.0, b_s - a_s):
                notes.append(
                    f"A clip from {round(a_s)}s was left out: it sat in an ad break or a static screen."
                )
            else:
                keep.append(c)
    else:
        keep = list(found) if found else []
    return keep


def _queue_block(
    job: dict[str, Any],
    found: list[Any],
    words: list[Any],
    shift: float,
    bi: int,
    face: Any,
) -> Any:
    o = job["options"]
    game = job.get("game", "")
    pending: list[dict[str, Any]] = []
    for c in found:
        c.update(
            id=f"clip{len(job['clips']) + len(pending) + 1:02d}",
            start=round(c["start"] + shift, 2),
            end=round(c["end"] + shift, 2),
            style=o["style"],
            layout=o["layout"],
            captions=o.get("captions", True),
            template=o.get("template", "bounce"),
            look=copy.deepcopy(o.get("look", templates.DEFAULT_LOOK)),
            status="queued",
            version=0,
        )
        if o.get(
            "hook_text"
        ):  # the person's own big text, on every clip, in place of the AI's
            c["hook"] = o["hook_text"]
        if o.get(
            "description_text"
        ):  # ...and their own description, exactly as written
            c["description"], c["fixed_description"] = o["description_text"], True
        else:  # no description of their own: 3 to 5 fitting hashtags go at the end of the AI's
            hashtags.apply(c, words, job["title"], job["uploader"], game)
        # Only the gameplay layout uses a webcam, so it is only looked for then, and only once: a
        # stream with no webcam is not looked for again on every clip of it.
        if o["layout"] == "gameplay" and face is False:
            face = _facecam(job)
        if face:
            c["facecam"] = face
        pending.append(c)
    # A concurrent renderer must never persist only half a discovery block.
    with _lock:
        job["clips"].extend(pending)
        job["done_blocks"] = bi + 1
        save(job)
    renew_job_slot(job["id"])
    return face


def _transcriber(
    job: dict[str, Any],
    blocks: list[tuple[int, int]],
    audio: Any,
    speech: str,
    ahead: ThreadPoolExecutor,
    restored: int,
) -> Callable[[int], Any]:
    lo, hi = blocks[0][0], blocks[-1][1]
    # The transcript of the next part is written while the AI is still reading this one (the AI is a wait on the
    # network, the transcript is work on this machine), so neither waits for the other.
    heard, now_on = {}, [restored]

    def hear(i: int, audio: Any = audio) -> None:
        if i < len(blocks) and i >= restored and i not in heard:
            a_, b_ = blocks[i]
            last = [0.0]

            def tp(p: Any, i: int = i, a_: Any = a_, b_: Any = b_) -> None:
                if (
                    now_on[0] == i and p - last[0] > 0.05
                ):  # only the part being shown moves the bar
                    last[0] = p
                    _set(
                        job,
                        progress=max(
                            job["progress"],
                            0.14 + 0.78 * ((a_ - lo) + p * (b_ - a_)) / max(1, hi - lo),
                        ),
                    )

            heard[i] = ahead.submit(
                ctx.bind(transcribe.transcribe),
                _audio_slice(job, audio, a_, b_)[0],
                tp,
                speech,
            )

    def block(i: int) -> Any:
        now_on[0] = i
        hear(i)
        hear(i + 1)
        return heard.pop(i).result()

    return block


def _block_events(job: dict[str, Any], audio: Any, a: int, b: int) -> Any:
    """Audio events (UN-04) for the [a, b) sample block, or None when disabled.

    The cached envelope is computed once for the whole job's audio and stored on the job
    dict, so every block shares one inference run; a missing model becomes None, never an
    error."""
    if not config.AUDIO_EVENTS or audio is None:
        return None
    if "_audio_events" not in job:
        try:
            job["_audio_events"] = _audio_events_mod.from_audio(audio, Path(job["dir"]))
        except Exception:
            logger.exception("Audio events unavailable; continuing without them")
            job["_audio_events"] = None
    events = job.get("_audio_events")
    if not events:
        return None
    # Events are indexed from the start of the job's audio buffer (source second
    # _audio_origin + t); clips are indexed from the start of this block, so re-base.
    base = (a - int(job.get("_audio_origin", 0))) / 16000
    span = (b - a) / 16000
    raw = events.get("per_second", [])
    return {
        **events,
        "per_second": [
            {**row, "t": round(row["t"] - base, 3)}
            for row in raw
            if base <= row.get("t", -1) < base + span
        ],
    }


def _process_blocks(
    job: dict[str, Any],
    words: list[Any],
    restored: int,
    audio: Any,
    blocks: list[tuple[int, int]],
    yt: Any,
    speech: str,
    ahead: ThreadPoolExecutor,
    submit: Callable[..., None],
    notes: list[str],
) -> None:
    lo, hi = blocks[0][0], blocks[-1][1]
    span = (hi - lo) / 16000
    done_blocks = job["done_blocks"]
    if restored == done_blocks == len(blocks):
        return
    db = media.loudness_per_second(_audio_slice(job, audio, lo, hi)[0])
    face: Any = False
    transcribe_block = _transcriber(job, blocks, audio, speech, ahead, restored)

    # The ad breaks and static screens of the whole video, found once. It reads the video end to end,
    # so it is done here rather than for each clip, and only when asked for.
    statics = (
        quality.static_ranges(job.get("source_path") or "")
        if config.SKIP_STATIC
        else []
    )
    for bi, (a, b) in enumerate(blocks):
        if bi < min(restored, done_blocks):
            continue
        shift = a / 16000
        where = (
            f" (minute {round((a - lo) / 16000 / 60)} of {round(span / 60)})"
            if len(blocks) > 1
            else ""
        )
        if bi < restored:
            start = job["_checkpoint"]["start"]
            bw = [
                dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2))
                for w in words[start:]
            ]
        elif yt:
            _set(job, stage="Reading the transcript" + where)
            bw = [
                dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2))
                for w in yt[0]
                if a / 16000 <= w["s"] < b / 16000
            ]
        else:
            _set(job, stage="Writing the transcript" + where)
            bw = transcribe_block(bi)
        _set(
            job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo))
        )
        if bi >= restored:
            start = len(words)
            words += [
                dict(w, s=round(w["s"] + shift, 2), e=round(w["e"] + shift, 2))
                for w in bw
            ]
            job_recovery.write_words(job, words, bi + 1, len(blocks), start)
            save(job)
            job_recovery.mirror(job)
        if bi < done_blocks:
            renew_job_slot(job["id"])
            continue
        _set(job, stage="Finding the best moments" + where, word_count=len(words))
        found = _discover_block(
            job, bw, db, a, b, lo, bi, len(blocks) - bi, statics, notes, audio
        )
        face = _queue_block(job, found, words, shift, bi, face)
        for clip in found:
            submit(clip)


def _process_video(
    job: dict[str, Any],
    words: list[Any],
    restored: int,
    pending: list[Any],
    notes: list[str],
    fetch: ThreadPoolExecutor,
    renders: ThreadPoolExecutor,
    ahead: ThreadPoolExecutor,
) -> None:
    o = job["options"]
    speech = (
        o.get("lang") if fetch_model.known(o.get("lang")) else fetch_model.DEFAULT
    )  # the language spoken
    complete = restored > 0 and restored == job["_checkpoint"]["total"]
    if not complete:
        _prepare_speech(job, speech)
    audio, pieces, video = _prepare_source(job, fetch)
    start, end = _source_range(o, job["duration"])
    lo = int(start * 16000)
    hi = min(job.get("_audio_origin", 0) + len(audio), int(end * 16000))
    span = (hi - lo) / 16000
    if hi <= lo:
        raise ValueError("Choose a range containing audio.")
    step = BLOCK * 16000 if span > PROGRESSIVE_FROM else hi - lo
    blocks = [(x, min(hi, x + step)) for x in range(lo, hi, step)] or [(lo, hi)]
    if restored and len(blocks) != job["_checkpoint"]["total"]:
        raise RuntimeError(
            "The video duration changed. Start a new job for the updated video."
        )
    if complete:
        yt, yt_model = None, job.get("_checkpoint", {}).get("caption_model", "")
    else:
        yt, yt_model = _transcript_source(job, speech, lo, hi)
        job["_checkpoint"]["caption_model"] = yt_model
    exact: dict[Any, Any] = {}
    began: dict[Any, Any] = {}
    make = _clip_renderer(
        job, audio, lo, hi, pieces, video, yt_model, notes, exact, began
    )
    futures = []

    def submit(clip: dict[str, Any]) -> None:
        clip["status"] = "queued"
        futures.append((renders.submit(ctx.bind(make), clip, list(words)), clip))

    _process_blocks(
        job, words, restored, audio, blocks, yt, speech, ahead, submit, notes
    )
    for clip in pending:
        submit(clip)
    if futures:
        _set(job, stage="Finishing the clips", progress=max(job["progress"], 0.92))
    _wait_for_clips(job, futures, began, renders._max_workers)
    if exact:  # keep our own words for the clips in the saved transcript, so editing a clip later uses them
        for a_s, b_s, tw in exact.values():
            words = [w for w in words if not a_s <= w["s"] < b_s] + tw
        words.sort(key=lambda w: w["s"])
        job_recovery.write_words(job, words, len(blocks), len(blocks), 0)
        save(job)
        job_recovery.mirror(job)


def _finish_job(job: dict[str, Any], t0: float, notes: list[str]) -> None:
    ai = job.get("ai") or {}
    tokens, model = ai.get("tokens", 0), ai.get("model")
    clips = job["clips"]
    job["ai"] = {
        "model": model,
        "tokens": tokens,
        "boundary_rejected": ai.get("boundary_rejected", 0),
        "degraded": bool(ai.get("degraded")),
        "log": notes[-5:],
        "note": "The AI was unavailable, so clips were picked by loudness only."
        if clips and not model
        else "",
    }
    stage = "Done" if clips else "Done, but nothing clip-worthy was found"
    _set(job, status="done", stage=stage, progress=1.0, took=round(time.time() - t0))
    tidy_source(job)
    _auto_submit_campaign_clips(job)
    try:
        from .api import webhooks as _webhooks

        _webhooks.emit_event(
            "job.completed",
            {"job_id": job.get("id"), "clip_count": len(clips), "status": "done"},
            user_id=job.get("user"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not emit job.completed webhook: %s", exc)
    try:
        from . import notices

        name = job.get("title") or job["source"].get("name") or "your video"
        notices.add(
            job.get("user"),
            "clips",
            f"{len(clips)} clip{'s' if len(clips) != 1 else ''} ready"
            if clips
            else "Nothing clip-worthy found",
            name,
            f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Could not notify creator of job completion: %s", exc)
    creators.log(
        job["creator"],
        f"Video finished with {len(clips)} clips in {round(time.time() - t0)}s: {job['title']}",
    )


def _run_job(job: dict[str, Any]) -> None:
    t0 = time.time()
    words, restored = _prepare_job(job)
    notes = list((job.get("ai") or {}).get("log", []))
    pending = [clip for clip in job["clips"] if job_recovery.needs_render(job, clip)]
    complete = (
        restored > 0 and restored == job["_checkpoint"]["total"] == job["done_blocks"]
    )
    if pending or not complete:
        fetch = ThreadPoolExecutor(1)
        ahead = ThreadPoolExecutor(2, thread_name_prefix="ahead")
        renders = ThreadPoolExecutor(
            config.DOWNLOAD_WORKERS + config.RENDER_WORKERS,
            thread_name_prefix="clip",
        )  # preparation may overlap encoding; shared stage slots bound heavy work
        try:
            _process_video(job, words, restored, pending, notes, fetch, renders, ahead)
        finally:
            for pool in (ahead, renders, fetch):
                pool.shutdown(wait=False, cancel_futures=True)
    _finish_job(job, t0, notes)


def _worker(quick_only: bool = False) -> None:
    while True:
        if _shutdown.is_set():
            break
        item = _q.get(quick_only)
        if item is None:
            break
        kind, a, cid = item
        if kind == "fn":
            try:
                a()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            continue
        job = _jobs.get(a)
        if not job:
            if kind == "job":
                _q.done(a)
            continue
        token = ctx._uid.set(job["user"])  # everything this job does runs as its owner
        try:
            if kind == "job":
                _run_job(job)
            else:
                clip = next(c for c in job["clips"] if c["id"] == cid)
                words = []
                if clip.get("captions", True):
                    words = json.loads(
                        (Path(job["dir"]) / "words.json").read_text(encoding="utf-8")
                    )
                render_one(job, clip, words)
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc()
            try:
                (Path(job["dir"]) / "error.log").write_text(tb, encoding="utf-8")
            except Exception as exc:  # noqa: BLE001 - error log is best-effort
                logger.debug("Ignored exception writing error.log: %s", exc)
            if kind == "job":
                for c in job["clips"]:
                    if c.get("status") in ("queued", "rendering"):
                        c.update(
                            status="error",
                            error="The video stopped before this clip was made.",
                        )
                _set(
                    job,
                    status="error",
                    error=safe.friendly(e),
                    stage="Stopped",
                    traceback=tb,
                )
                creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
        finally:
            ctx._uid.reset(token)
            if kind == "job":
                _q.done(a)
                cid_db = (job.get("source") or {}).get("creator_id")
                if cid_db is not None:
                    done_clips = sum(
                        1 for c in job.get("clips", []) if c.get("status") == "done"
                    )
                    _sync_creator_after_job(
                        cid_db,
                        clips_added=done_clips,
                        failed=(job.get("status") == "error"),
                        user_id=str(job.get("user") or "") or None,
                    )


def _pick_up_after_restart() -> None:
    """Videos and single clips that were being made when the server stopped: queued again, oldest first."""
    waiting = sorted(
        (j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")),
        key=lambda j: j["created"],
    )
    for j in waiting:
        _q.put(("job", j["id"], None), user=j["user"])
    for j in all_jobs():
        for cid in j.pop("remake", []):
            _q.put(("clip", j["id"], cid))
        if j.get("status") == "done":
            save(j)


def tidy_source(job: dict[str, Any]) -> None:
    """Delete or downscale the source video after its clips are made, when the owner has asked for it.

    KEEP_SOURCE=False deletes the source after clips are made.
    TIDY=True shrinks any kept source above MAX_SOURCE_HEIGHT.
    Both are off by default so the original is never lost without consent.
    """
    if not config.TIDY and config.KEEP_SOURCE:
        return
    if job.get("kind") == "live":
        return  # live streams don't have a single source file to tidy
    src = job.get("source") or {}
    path_str = job.get("source_path") or src.get("path")
    if not path_str:
        return
    path = Path(path_str)
    if not path.exists():
        return

    if not config.KEEP_SOURCE:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Ignored exception deleting source %s: %s", path, exc)
        return

    try:
        info = media.probe(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception probing source %s: %s", path, exc)
        return

    if info.get("height", 0) > config.MAX_SOURCE_HEIGHT:
        # Keep the original extension so ffmpeg knows which muxer to use
        tmp = path.with_name(f"{path.stem}.downscale{path.suffix}")
        try:
            from .media import run

            scale_filter = f"scale=-2:{config.MAX_SOURCE_HEIGHT}"
            run(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(path),
                    "-vf",
                    scale_filter,
                    "-c:a",
                    "copy",
                    str(tmp),
                ],
            )
            if tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(path)
        except Exception as exc:  # noqa: BLE001 - downscale is best-effort
            logger.debug("Ignored exception downscaling source %s: %s", path, exc)
        finally:
            tmp.unlink(missing_ok=True)


def shutdown() -> None:
    """Graceful shutdown: stop accepting new work, wait for running jobs to finish,
    flush all job.json files, and terminate live recording processes."""
    _shutdown.set()
    # Drain the fair queue: give existing items a chance to complete
    with _lock:
        # Stop new workers from picking up more work
        pass
    # Wait for running jobs to finish with a timeout
    deadline = time.time() + 120  # 2 minutes timeout
    while time.time() < deadline:
        remaining = sum(
            1 for j in _jobs.values() if j["status"] in ("queued", "running")
        )
        if remaining == 0:
            break
        time.sleep(5)
    # Flush all job.json files to disk
    with _lock:
        for j in _jobs.values():
            try:
                save(j)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not flush job on shutdown: %s", exc)
    # Terminate all live session recordings
    from . import live

    for s in live.SESSIONS.values():
        try:
            s.stop("Server shutting down")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not stop live session on shutdown: %s", exc)
    # Reset shutdown flag so future starts work normally
    _shutdown.clear()


def _purge_orphans() -> None:
    """Rows left behind by accounts deleted before SQLite enforced foreign keys. Best-effort, never blocks boot."""
    try:
        with _db.engine.begin() as conn:
            user_exists = sa.select(_db.users.c.id)
            for table in (
                _db.sessions,
                _db.usage,
                _db.email_ok,
                _db.email_tokens,
                _db.notices,
                _db.posts,
                _db.campaigns,
                _db.campaign_submissions,
                _db.campaign_ledger,
            ):
                if "user_id" in table.c:
                    conn.execute(
                        table.delete().where(
                            sa.and_(
                                table.c.user_id.isnot(None),
                                table.c.user_id.notin_(user_exists),
                            )
                        )
                    )
    except Exception as exc:  # noqa: BLE001 - cleanup is best-effort
        logger.debug("Ignored exception purging orphan rows: %r", exc)


def start() -> None:
    load.start()
    _purge_orphans()
    load_all()
    # 1. Reclaim expired cross-process leases first
    for jid in reclaim_stale_leases():
        job = _jobs.get(jid)
        if job is not None and job.get("status") == "running":
            _set(
                job,
                status="error",
                error="The worker stopped mid-job; its slot was reclaimed.",
                stage="Stopped",
            )
    # 2. Release any orphaned lease for jobs that are locally marked 'resume'
    for job in all_jobs():
        if job.get("resume"):
            try:
                release_job_slot(job["id"])
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Ignored exception releasing job slot %s: %s", job["id"], exc
                )
    # 3. Now re-enqueue interrupted jobs cleanly
    _pick_up_after_restart()
    for _ in range(max(1, config.JOB_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()
    threading.Thread(target=_live_worker, daemon=True).start()


import subprocess as _subprocess

from .config import DATA_DIR

CLIPS_DIR = DATA_DIR / "clips"
CLIPS_DIR.mkdir(parents=True, exist_ok=True)


def _resolve_creator_source(src: dict[str, Any]) -> tuple[str, bool]:
    url = str(src.get("url") or src.get("src") or "").strip()
    mode = src.get("mode", "video")
    if mode == "live":
        if ("youtube.com/" in url or "youtu.be/" in url) and not url.endswith("/live"):
            url = url.rstrip("/") + "/live"
        return url, True
    if mode == "page":
        latest_url = media.latest_channel_video(url)
        return latest_url, False
    return url, bool(src.get("is_live", False))


def _capture_live_window(
    stream_url: str, out_path: Path, duration_sec: int = 300
) -> Path:
    meta: dict[str, Any] = media.info(stream_url)
    manifest_url = str(meta.get("url") or meta.get("manifest_url") or stream_url)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        manifest_url,
        "-t",
        str(duration_sec),
        "-c",
        "copy",
        str(out_path),
    ]
    _subprocess.run(cmd, check=True)
    return out_path


def build_even_segments(
    total_duration: float, clip_len: float = 45.0, max_clips: int = 5
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    cursor = 0.0
    idx = 1
    while cursor + 15.0 <= total_duration and idx <= max_clips:
        end = min(cursor + clip_len, total_duration)
        segments.append(
            {
                "start": round(cursor, 2),
                "end": round(end, 2),
                "title": f"Highlight Part {idx}",
                "hook": "",
            }
        )
        cursor = end
        idx += 1
    return segments
