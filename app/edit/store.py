"""Immutable version history on disk.

One directory per clip beside the clip files, matching the existing per-job
persistence style (stages.py / templates.py). Records are JSON, written once;
the only mutable file is the small `timeline.json` pointer.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.edit.operations.base import AppliedOp
from app.edit.timeline import Timeline

POINTER = "timeline.json"
SourceKind = Literal["user", "agent", "undo", "redo", "restore", "initial"]
SRC_KINDS: set[str] = {"user", "agent", "undo", "redo", "restore", "initial"}


class RenderRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    file: str = ""
    cover: str = ""
    base_key: str = ""
    fin_key: str = ""


class Version(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    parent: int | None = None
    timeline: Timeline
    ops: list[AppliedOp] = []
    source: SourceKind = "user"
    created_at: float = 0.0
    render: RenderRef | None = None


def _path(clip_dir: Path, name: str) -> Path:
    return clip_dir / name


def _write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp-", suffix=".json", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, separators=(",", ":"), ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError as cleanup_error:
            # Best-effort cleanup: ignore unlink failures so the original
            # write/replace exception can be re-raised below.
            _ = cleanup_error
        raise


def init(clip_dir: Path) -> None:
    clip_dir.mkdir(parents=True, exist_ok=True)
    ptr = _path(clip_dir, POINTER)
    if not ptr.is_file():
        _write_json_atomic(ptr, {"version": 0})


def pointer(clip_dir: Path) -> int:
    ptr = _path(clip_dir, POINTER)
    if not ptr.is_file():
        return 0
    try:
        return int(json.loads(ptr.read_text(encoding="utf-8")).get("version") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def record_path(clip_dir: Path, n: int) -> Path:
    return clip_dir / f"v{n}.json"


def tombstone_path(clip_dir: Path, n: int) -> Path:
    return clip_dir / f"v{n}.gone.json"


def read(clip_dir: Path, n: int) -> Version:
    p = record_path(clip_dir, n)
    if not p.is_file():
        gone = tombstone_path(clip_dir, n)
        if gone.is_file():
            data = json.loads(gone.read_text(encoding="utf-8"))
            raise KeyError(f"VERSION_GONE:{data.get('nearest')}")
        raise KeyError(f"VERSION_GONE:{n}")
    return Version.model_validate_json(p.read_text(encoding="utf-8"))


def write(clip_dir: Path, version: Version) -> None:
    """Write v<n>.json once, then atomically advance the pointer."""
    clip_dir.mkdir(parents=True, exist_ok=True)
    rec = record_path(clip_dir, version.version)
    if rec.exists():
        existing = rec.read_text(encoding="utf-8")
        if existing != version.model_dump_json():
            raise ValueError(f"version {version.version} already exists")
        return
    _write_json_atomic(rec, json.loads(version.model_dump_json()))
    _write_json_atomic(_path(clip_dir, POINTER), {"version": version.version})


def current(clip_dir: Path) -> Version | None:
    n = pointer(clip_dir)
    if n <= 0:
        return None
    try:
        return read(clip_dir, n)
    except KeyError:
        return None


def list_versions(clip_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not clip_dir.is_dir():
        return out
    for p in sorted(clip_dir.glob("v*.json")):
        if p.name.endswith(".gone.json"):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        n = int(data.get("version") or 0)
        if tombstone_path(clip_dir, n).is_file():
            continue
        ops = data.get("ops") or []
        summary = (
            "initial"
            if not ops
            else ", ".join(str(o.get("op") or "?") for o in ops[:4])
        )
        render = data.get("render") or {}
        file_name = render.get("file") or ""
        playable = bool(file_name and (clip_dir / file_name).is_file())
        out.append(
            {
                "version": n,
                "source": data.get("source") or "user",
                "created_at": float(data.get("created_at") or 0),
                "summary": summary[:120],
                "playable": playable,
            }
        )
    out.sort(key=lambda x: x["version"])
    return out


def gc(
    clip_dir: Path,
    *,
    keep: int = 20,
    protect: set[int] | None = None,
    budget_bytes: int | None = None,
) -> list[int]:
    """Evict old intermediate versions. Keep first, current, protected, newest (keep-2)."""
    protect = set(protect or ())
    versions = [v["version"] for v in list_versions(clip_dir)]
    if len(versions) <= keep:
        evicted: list[int] = []
    else:
        cur = pointer(clip_dir)
        keep_set = {versions[0], cur} | protect | set(versions[-(max(1, keep - 2)) :])
        evicted = [n for n in versions if n not in keep_set]
    removed: list[int] = []
    for n in evicted:
        p = record_path(clip_dir, n)
        if not p.is_file():
            continue
        nearest = max(
            (v for v in versions if v < n and v not in evicted), default=versions[0]
        )
        _write_json_atomic(
            tombstone_path(clip_dir, n), {"n": n, "gc": True, "nearest": nearest}
        )
        try:
            p.unlink()
        except OSError:
            continue
        for ext in (".mp4", ".jpg"):
            art = clip_dir / f"v{n}{ext}"
            try:
                art.unlink(missing_ok=True)
            except OSError:
                # Best-effort cleanup of derived artifacts; ignore unlink failures.
                continue
        removed.append(n)
    if budget_bytes is not None:
        _gc_budget(clip_dir, budget_bytes, protect)
    return removed


def _gc_budget(clip_dir: Path, budget_bytes: int, protect: set[int]) -> None:
    mp4s = sorted(clip_dir.glob("v*.mp4"), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in mp4s)
    cur = pointer(clip_dir)
    for p in mp4s:
        if total <= budget_bytes:
            break
        try:
            n = int(p.stem[1:])
        except ValueError:
            continue
        if n == cur or n in protect or n == 1:
            continue
        size = p.stat().st_size
        p.unlink(missing_ok=True)
        total -= size


def new_version(
    clip_dir: Path,
    timeline: Timeline,
    ops: list[AppliedOp],
    *,
    source: SourceKind = "user",
    render: RenderRef | None = None,
) -> Version:
    if source not in SRC_KINDS:
        raise ValueError(f"invalid version source: {source!r}")
    init(clip_dir)
    parent = pointer(clip_dir) or None
    n = (parent or 0) + 1
    v = Version(
        version=n,
        parent=parent,
        timeline=timeline,
        ops=ops,
        source=source,
        created_at=time.time(),
        render=render,
    )
    write(clip_dir, v)
    return v
