"""Handle windows, clamping and extended-render cache isolation .

Editors need frames outside the cut point to nudge in/out points or add
dissolves. The default handle is 30 s on each end, capped by
``CLIPGRID_PUBLISH_HANDLE_MAX_S`` and clamped to ``[0, source_duration]``.

Extended renders live under ``clips/<cid>/exports/`` with a distinct
``"extended:"``-prefixed key so they never collide with or invalidate the
clip's base render or variant artefacts.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, NamedTuple

from app import config

logger = logging.getLogger(__name__)


class HandleWindow(NamedTuple):
    """Clamped handle window around a cut. Unpacks as ``(head, tail, ext_start, ext_end)``."""

    head: float
    tail: float
    ext_start: float
    ext_end: float


def window(
    cut_start: float,
    cut_end: float,
    source_duration: float,
    handle_s: float | None = None,
    max_s: float | None = None,
) -> HandleWindow:
    """Compute clamped handle padding on both ends of ``[cut_start, cut_end]``.

    Clamping rule (Plan 08 §4.6):
        handle = min(handle_s, max_s)
        head = min(handle, max(0.0, cut_start))
        tail = min(handle, max(0.0, source_duration - cut_end))
    """
    if handle_s is None:
        handle_s = float(getattr(config, "PUBLISH_HANDLE_S", 30))
    if max_s is None:
        max_s = float(getattr(config, "PUBLISH_HANDLE_MAX_S", 120))
    start = float(cut_start)
    end = float(cut_end)
    dur = max(0.0, float(source_duration))
    capped = max(0.0, min(float(handle_s), float(max_s)))
    head = min(capped, max(0.0, start))
    tail = min(capped, max(0.0, dur - end))
    ext_start = max(0.0, start - head)
    ext_end = min(dur, end + tail) if dur > 0.0 else max(ext_start, end + tail)
    return HandleWindow(
        head=round(head, 6),
        tail=round(tail, 6),
        ext_start=round(ext_start, 6),
        ext_end=round(ext_end, 6),
    )


def extended_key(
    video_sha: str,
    cut_start: float,
    cut_end: float,
    plan_version: int | str,
    handle_s: float,
    max_s: float | None = None,
    *,
    layout: str = "",
    aspect_ratio: str = "",
    face: tuple[Any, ...] | list[Any] | None = None,
) -> str:
    """Deterministic cache key for an extended render, isolated from base renders."""
    if max_s is None:
        max_s = float(getattr(config, "PUBLISH_HANDLE_MAX_S", 120))
    capped = max(0.0, min(float(handle_s), float(max_s)))
    payload: dict[str, Any] = {
        "video_sha": str(video_sha or ""),
        "cut_start": round(float(cut_start), 6),
        "cut_end": round(float(cut_end), 6),
        "plan_version": str(plan_version),
        "handle_s": round(capped, 6),
        "max_s": round(float(max_s), 6),
    }
    if layout:
        payload["layout"] = str(layout)
    if aspect_ratio:
        payload["aspect_ratio"] = str(aspect_ratio)
    if face is not None:
        payload["face"] = [round(float(x), 4) for x in face]
    blob = "extended|" + json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    return f"extended:{digest}"


def extended_filename(key: str) -> str:
    """Filesystem-safe MP4 filename derived from an ``extended_key``."""
    suffix = key.split(":", 1)[-1]
    return f"ext_{suffix}.mp4"


def exports_dir(job_dir: Path | str, clip_id: str) -> Path:
    """Directory where NLE export bundles and extended renders are stored."""
    from app.interop.path_guard import resolve_within, validate_id

    safe_cid = validate_id(str(clip_id), "clip_id")
    clips_root = (Path(job_dir) / "clips").resolve()
    return resolve_within(clips_root, clips_root / safe_cid / "exports")


def render_extended(
    src: Path,
    job_dir: Path | str,
    clip_id: str,
    clip: dict[str, Any],
    *,
    source_duration: float,
    handle_s: float | None = None,
    max_s: float | None = None,
    plan_version: int | str = 1,
    video_sha: str = "",
    src_w: int = 0,
    src_h: int = 0,
) -> dict[str, Any]:
    """Render (or reuse cached) extended handle window without caption burn-in.

    Writes strictly inside ``clips/<clip_id>/exports/`` and never modifies the
    existing clip or variant artefacts.
    """
    from app import render

    cut_start = float(clip.get("start") or 0.0)
    cut_end = float(clip.get("end") or cut_start + 1.0)
    resolved_handle_s = (
        float(getattr(config, "PUBLISH_HANDLE_S", 30))
        if handle_s is None
        else float(handle_s)
    )
    layout = str(clip.get("layout") or "blur")
    aspect_ratio = str(clip.get("aspectRatio") or "9:16")
    raw_face = clip.get("facecam")
    face = (
        raw_face if isinstance(raw_face, (list, tuple)) and len(raw_face) == 4 else None
    )
    hw = window(
        cut_start,
        cut_end,
        source_duration,
        handle_s=resolved_handle_s,
        max_s=max_s,
    )
    key = extended_key(
        video_sha or str(clip.get("source_sha") or ""),
        cut_start,
        cut_end,
        plan_version,
        resolved_handle_s,
        max_s=max_s,
        layout=layout,
        aspect_ratio=aspect_ratio,
        face=face,
    )
    out_dir = exports_dir(job_dir, clip_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = extended_filename(key)
    target = out_dir / fname
    reused = target.is_file()
    if not reused:
        render.render_extended_clip(
            src,
            out_dir,
            target.stem,
            start=hw.ext_start,
            end=hw.ext_end,
            layout=layout,
            aspect_ratio=aspect_ratio,
            face=face,
            src_w=int(src_w or clip.get("src_w") or 0),
            src_h=int(src_h or clip.get("src_h") or 0),
        )
    return {
        "key": key,
        "path": target,
        "filename": fname,
        "reused": reused,
        "window": hw,
    }
