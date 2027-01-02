"""Start clipping jobs and supply the dashboard overview.

The upload routes accept whole videos or numbered parts and let the client
finish or cancel a multipart upload.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import (
    APIRouter,
    Body,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import (
    Response,
)

from app import (
    auth,
    config,
    creators,
    ctx,
    jobs,
    load,
    media,
)
from app.http_helpers import (
    _throttle,
    disk_usage_cache,
)
from app.spa import _spa_fallback

router = APIRouter()
logger = logging.getLogger(__name__)

VIDEO_TYPES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".ts", ".flv"}
VIDEO_EXT_MAP: dict[str, str] = {ext: ext for ext in VIDEO_TYPES}

_UPID_RE = re.compile(r"^[0-9a-f]{24}$")


def _safe_video_name_and_ext(raw_name: str | None) -> tuple[str, str]:
    # Force basename to prevent path traversal, then validate with strict regex
    bounded = os.path.basename(raw_name or "video.mp4")[:120]
    if not re.match(r"^[\w.\-]{1,120}$", bounded):
        raise HTTPException(400, "Invalid filename.")
    cleaned = bounded
    ext = VIDEO_EXT_MAP.get(Path(cleaned).suffix.lower())
    if not ext:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    return cleaned, ext


def _need_verified() -> None:
    if not auth.is_verified(ctx.uid()):
        raise HTTPException(403, "Confirm your email first.")


@router.get("/app")
def app_page(request: Request, rest: str = "") -> Response:
    return _spa_fallback(request, shared=False)


# ================================================================ videos


def _job_slots() -> None:
    from app import tools

    if tools.missing():
        raise HTTPException(503, tools.HELP)
    if jobs.busy_count() >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(
            429,
            f"You already have {config.MAX_ACTIVE_JOBS_PER_USER} videos in progress.",
        )


_create_lock = threading.Lock()


def _quota() -> None:
    if load.disk_full():
        from app import storage

        raise HTTPException(507, storage.full_message())
    uid = ctx.uid()
    now = time.time()
    got = disk_usage_cache.get(uid)
    if not got or now - got[0] > 60:
        total = 0
        root_dir = Path(config.user_dir(uid)).resolve()
        for root, _dirs, files in os.walk(root_dir):
            root_path = Path(root).resolve()
            if not root_path.is_relative_to(root_dir):
                continue
            for f in files:
                fp = (root_path / f).resolve()
                if fp.is_relative_to(root_path):
                    with contextlib.suppress(OSError):
                        total += fp.stat().st_size
        if len(disk_usage_cache) >= 1024:
            expired = [k for k, (ts, _) in disk_usage_cache.items() if now - ts > 300]
            for k in expired[:512]:
                disk_usage_cache.pop(k, None)
        got = disk_usage_cache[uid] = (now, total)
    if got[1] > config.MAX_USER_GB * 1e9:
        raise HTTPException(
            507, "Your storage is full. Delete some older videos to make room."
        )


@router.get("/api/jobs")
def list_jobs(
    status: str | None = None,
    limit: int | None = None,
) -> list[Any]:
    rows = jobs.list_jobs()
    if status:
        wanted = status.strip().lower()
        rows = [j for j in rows if str(j.get("status") or "").lower() == wanted]
    if limit is not None:
        capped = max(1, min(limit, 200))
        rows = rows[:capped]
    return [jobs.public(j) for j in rows]


@router.post("/api/jobs")
def create_from_link(
    body: dict[str, Any] = Body(...),
) -> Any:
    _need_verified()
    _quota()
    _throttle("newjob:" + ctx.uid(), 30, 600)
    url = str(body.get("url", "")).strip()[:500]
    # Resolve through the DS-07 source registry first. An unknown scheme/URL
    # still falls back to the site_allowed check with the original refusal.
    resolved_source = None
    resolved_ref: dict[str, Any] | None = None
    try:
        from app.ingest import registry as ingest_registry

        resolved_source = ingest_registry.resolve(url)
    except (KeyError, ValueError, TypeError, OSError):
        resolved_source = None
    if resolved_source is None:
        if not media.site_allowed(url):
            raise HTTPException(400, "Paste a full link.")
    else:
        # Provider kinds need their value/auth fields; URLs use the value as-is.
        resolved_ref = {
            "kind": getattr(resolved_source, "kind", ""),
            "value": url,
            "auth": body.get("auth"),
        }
        if resolved_ref["kind"] == "public_mp4" and not config.INGEST_ALLOW_PUBLIC_MP4:
            raise HTTPException(400, "Paste a full link.")
    creator = str(body.get("creator") or "") or None
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        opts = jobs.clean_options(body.get("options") or {})
    except (ValueError, TypeError) as e:
        raise HTTPException(
            400, str(e) if isinstance(e, ValueError) else "Those options aren't valid."
        ) from e
    try:
        media.check_youtube(url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e)) from e
    source_payload: dict[str, Any] = {"type": "url", "url": url, "name": url}
    if resolved_ref is not None and resolved_ref.get("auth"):
        source_payload["source_ref"] = resolved_ref
    with _create_lock:
        _job_slots()
        job = jobs.create(
            source_payload,
            opts,
            creator=creator,
        )
    seen = media._PREVIEWS.get(url)
    if seen:
        job.update(
            title=seen["title"], uploader=seen["uploader"], duration=seen["duration"]
        )
        if media.save_thumb(jobs.job_dir(job["id"]), url=url):
            job["thumb"] = True
        jobs.save(job)
    return jobs.public(job)


@router.post("/api/upload")
def create_from_file(
    file: UploadFile = File(...), options: str = Form(""), creator: str = Form("")
) -> Any:
    _need_verified()
    _quota()
    name, ext = _safe_video_name_and_ext(file.filename)
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        raw_opts = json.loads(options) if options else {}
        if not isinstance(raw_opts, dict):
            raise TypeError("Options must be an object.")
        opts = jobs.clean_options(raw_opts)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e
    _job_slots()
    updir = (config.TMP_DIR / "uploads").resolve()
    updir.mkdir(parents=True, exist_ok=True)
    name_safe = os.path.basename(name)  # prevent path traversal in filename
    tmp = (updir / f"{os.urandom(8).hex()}{name_safe}").resolve()
    if not tmp.is_relative_to(updir):
        raise HTTPException(400, "Invalid upload path.")
    limit, size = config.MAX_UPLOAD_MB * 1024 * 1024, 0
    try:
        with tmp.open("wb") as f:
            while chunk := file.file.read(4 * 1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "That file is too big.")
                f.write(chunk)
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create(
                    {"type": "file", "path": str(tmp), "name": name},
                    opts,
                    enqueue=False,
                    creator=creator or None,
                )
        except (ValueError, TypeError) as e:
            raise HTTPException(400, "Those options aren't valid.") from e
        disk_usage_cache.pop(ctx.uid(), None)
        job_root = Path(jobs.job_dir(job["id"])).resolve()
        dest = (job_root / f"source{ext}").resolve()
        if not dest.is_relative_to(job_root):
            raise HTTPException(400, "Invalid destination path.")
        shutil.move(str(tmp), str(dest))
    finally:
        tmp.unlink(missing_ok=True)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


# ================================================================ chunked uploads


_UP_ROOT: Path | None = None


def _up_root() -> Path:
    global _UP_ROOT
    if _UP_ROOT is None:
        _UP_ROOT = (config.TMP_DIR / "uploads").resolve()
        _UP_ROOT.mkdir(parents=True, exist_ok=True)
    return _UP_ROOT


def _up_dir(upid: str) -> Path | None:
    if not _UPID_RE.fullmatch(upid):
        return None
    root = _up_root().resolve()
    candidate = root / f"up-{int(upid, 16):024x}"
    if candidate.resolve() != candidate:
        return None
    return candidate


def _up_get(d: Path | None) -> dict[str, Any] | None:
    if not d or not d.is_dir():
        return None
    meta_file = (d / "meta.json").resolve()
    if not meta_file.is_relative_to(d) or not meta_file.is_file():
        return None
    try:
        loaded = json.loads(meta_file.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except (OSError, ValueError):
        return None


def _up_sweep() -> None:
    now = time.time()
    uid = ctx.uid()
    root = _up_root().resolve()
    for entry in root.glob("up-*"):
        d = entry.resolve()
        if not d.is_relative_to(root) or not d.is_dir():
            continue
        try:
            meta_file = (d / "meta.json").resolve()
            if not meta_file.is_relative_to(d) or not meta_file.is_file():
                continue
            m = json.loads(meta_file.read_text(encoding="utf-8"))
            if m.get("user") != uid:
                continue
            mtime = d.stat().st_mtime
            if now - mtime > 900:
                shutil.rmtree(d, ignore_errors=True)
        except (OSError, ValueError):
            continue


@router.post("/api/upload/start")
def upload_start(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _need_verified()
    _job_slots()
    _quota()
    try:
        auth.throttle("upstart:" + ctx.uid(), 30, 600)
    except auth.AuthError as e:
        raise HTTPException(429, "Too many upload starts. Wait a moment.") from e
    name, ext = _safe_video_name_and_ext(str(body.get("name") or "video.mp4"))
    size = body.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise HTTPException(400, "Bad file size.")
    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(
            413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB."
        )
    creator = str(body.get("creator") or "")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    try:
        jobs.clean_options(opts)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e
    _up_sweep()
    mine = 0
    root = _up_root().resolve()
    for entry in root.glob("up-*"):
        d_item = entry.resolve()
        if not d_item.is_relative_to(root):
            continue
        try:
            meta_file = (d_item / "meta.json").resolve()
            if meta_file.is_relative_to(d_item) and meta_file.is_file():
                mine += (
                    json.loads(meta_file.read_text(encoding="utf-8")).get("user")
                    == ctx.uid()
                )
        except (OSError, ValueError):
            continue
    if mine >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(
            429, f"You already have {mine} uploads in progress. Let one finish first."
        )
    part = config.UPLOAD_PART_MB * 1024 * 1024
    upid = os.urandom(12).hex()
    d = _up_dir(upid)
    if not d:
        raise HTTPException(500, "Could not initialize upload.")
    d.mkdir()
    meta = {
        "user": ctx.uid(),
        "name": name,
        "ext": ext,
        "size": size,
        "part": part,
        "parts": -(-size // part),
        "options": opts,
        "creator": creator,
        "t": time.time(),
    }
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return {"id": upid, "part": part, "parts": meta["parts"]}


@router.put("/api/upload/{upid}/{n}")
async def upload_part(request: Request, upid: str, n: int) -> dict[str, Any]:
    d = _up_dir(upid)
    meta = _up_get(d)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    if not 0 <= n < meta["parts"]:
        raise HTTPException(400, "No such piece.")
    want = (
        meta["part"]
        if n < meta["parts"] - 1
        else meta["size"] - meta["part"] * (meta["parts"] - 1)
    )
    tmp = d / f"{os.urandom(16).hex()}.tmp"
    final_part = d / f"{int(n):05d}.part"
    if tmp.resolve() != tmp or final_part.resolve() != final_part:
        raise HTTPException(400, "Invalid piece path.")
    got = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > want:
                    raise HTTPException(400, "That piece is the wrong size.")
                f.write(chunk)
        if got != want:
            raise HTTPException(400, "That piece is the wrong size.")
        tmp.replace(final_part)
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "n": n}


@router.post("/api/upload/{upid}/finish")
def upload_finish(upid: str) -> Any:
    d = _up_dir(upid)
    meta = _up_get(d)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    safe_ext = VIDEO_EXT_MAP.get(str(meta.get("ext") or "").lower())
    if not safe_ext:
        raise HTTPException(400, "Invalid upload format.")
    _need_verified()
    _quota()
    try:
        meta_file = (d / "meta.json").resolve()
        if not meta_file.is_relative_to(d) or not meta_file.is_file():
            raise HTTPException(404, "This upload is gone.")
        parts: list[Path] = []
        for idx in range(int(meta["parts"])):
            p = (d / f"{idx:05d}.part").resolve()
            if not p.is_relative_to(d) or not p.is_file():
                raise HTTPException(409, "A piece is missing.")
            parts.append(p)
        updir = (config.TMP_DIR / "uploads").resolve()
        updir.mkdir(parents=True, exist_ok=True)
        tmp = (updir / f"{os.urandom(8).hex()}{safe_ext}").resolve()
        if not tmp.is_relative_to(updir):
            raise HTTPException(400, "Invalid upload path.")
        try:
            # The merge can copy gigabytes; hold _create_lock only for the quick job-create + move.
            with tmp.open("wb") as out:
                for p in parts:
                    with p.open("rb") as part_in:
                        shutil.copyfileobj(part_in, out, length=1024 * 1024)
                    p.unlink(missing_ok=True)
            shutil.rmtree(d, ignore_errors=True)
            name, _ = _safe_video_name_and_ext(str(meta.get("name") or "video.mp4"))
            opts = meta.get("options") or {}
            with _create_lock:
                job = jobs.create(
                    {"type": "file", "path": str(tmp), "name": name},
                    opts,
                    enqueue=False,
                    creator=meta.get("creator") or None,
                )
                disk_usage_cache.pop(ctx.uid(), None)
                job_root = Path(jobs.job_dir(job["id"])).resolve()
                dest = (job_root / f"source{safe_ext}").resolve()
                if not dest.is_relative_to(job_root):
                    raise HTTPException(400, "Invalid destination path.")
                shutil.move(str(tmp), str(dest))
        finally:
            tmp.unlink(missing_ok=True)
        job["source"]["path"] = str(dest)
        jobs.enqueue(job)
        return jobs.public(job)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to finish chunked upload")
        raise HTTPException(400, "Couldn't finish the upload.") from None


@router.delete("/api/upload/{upid}")
def upload_cancel(upid: str) -> dict[str, Any]:
    d = _up_dir(upid)
    meta = _up_get(d)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


@router.get("/api/overview")
def overview() -> dict[str, Any]:
    return {"creators": creators.all_creators()}
