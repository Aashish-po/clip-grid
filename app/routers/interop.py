"""NLE export endpoints.

Gated individually by ``CLIPGRID_INTEROP_OTIO`` (default 1),
``CLIPGRID_INTEROP_PREMIERE_XML`` (default 1), and
``CLIPGRID_INTEROP_FCPXML`` (default 0). Ownership is resolved through
``_job_or_404`` / ``_clip_or_404`` (which scope to ``ctx.uid()``).
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import config, ctx
from app.api_contracts import _clip_or_404, _job_or_404
from app.edit import service as edit_service
from app.interop import fcpxml, handles, manifest, otio_doc, premiere_xml
from app.interop.path_guard import resolve_within, validate_id

router = APIRouter(tags=["interop"])

_SAFE_EXPORT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,180}$")

_FORMAT_META: dict[str, tuple[str, str, str]] = {
    "otio": ("INTEROP_OTIO", ".otio", "application/json"),
    "premiere_xml": ("INTEROP_PREMIERE_XML", ".xml", "application/xml"),
    "fcpxml": ("INTEROP_FCPXML", ".fcpxml", "application/xml"),
}


class ExportRequest(BaseModel):
    format: Literal["otio", "premiere_xml", "fcpxml"] = "otio"
    handle_s: float | None = Field(default=None, ge=0.0, le=300.0)
    include_subtitles: bool = True
    use_extended_render: bool = False


def _flag_enabled(fmt: str) -> bool:
    attr = _FORMAT_META[fmt][0]
    return bool(getattr(config, attr, False))


def _resolve_media_item(
    job: dict[str, Any],
    clip: dict[str, Any],
    export_dir: Path,
    handle_s: float,
    max_s: float,
    *,
    use_extended_render: bool = False,
) -> tuple[Path | None, str, str, float, float | None]:
    """Prefer the original source; use extended render or clip-file fallback.

    Returns ``(media_path, media_url, media_kind, media_origin_s, media_duration_s)``
    so callers can rebase cut coordinates and declared handles to match the
    actual selected media file.
    """
    src_raw = job.get("source_path")
    src_path = Path(str(src_raw)) if src_raw else None
    has_source = bool(src_path and src_path.is_file())
    wants_extended = (
        use_extended_render or str(clip.get("export_mode") or "") == "extended"
    )
    src_dur = float(
        job.get("duration")
        or clip.get("source_duration")
        or (float(clip.get("end") or 0.0) + handle_s)
    )

    if has_source and src_path is not None:
        if wants_extended and handle_s > 0.0:
            ext_info = handles.render_extended(
                src_path,
                str(job["dir"]),
                str(clip["id"]),
                clip,
                source_duration=src_dur,
                handle_s=handle_s,
                max_s=max_s,
                src_w=int(job.get("width") or job.get("src_w") or 0),
                src_h=int(job.get("height") or job.get("src_h") or 0),
            )
            ext_path = Path(ext_info["path"])
            hw = ext_info["window"]
            return (
                ext_path,
                otio_doc.relative_media_url(
                    ext_path, export_dir, allowed_root=config.DATA_DIR
                ),
                "extended",
                float(hw.ext_start),
                max(0.0, float(hw.ext_end) - float(hw.ext_start)),
            )
        return (
            src_path,
            otio_doc.relative_media_url(
                src_path, export_dir, allowed_root=config.DATA_DIR
            ),
            "source",
            0.0,
            src_dur,
        )

    clip_file = clip.get("file")
    if clip_file and job.get("dir"):
        try:
            job_dir = resolve_within(config.DATA_DIR, str(job["dir"]))
            clips_dir = resolve_within(job_dir, "clips")
            candidate = resolve_within(clips_dir, str(clip_file))
        except ValueError:
            raise HTTPException(404, "Clip media not found") from None
        if candidate.is_file():
            cut_start = float(clip.get("start") or 0.0)
            cut_end = float(clip.get("end") or cut_start)
            return (
                candidate,
                otio_doc.relative_media_url(
                    candidate, export_dir, allowed_root=config.DATA_DIR
                ),
                "clip",
                cut_start,
                max(0.0, cut_end - cut_start),
            )
    return None, "", "source", 0.0, None


def _rebase_timeline(timeline: Any, origin_s: float) -> Any:
    """Shift timeline cut and keep ranges by ``-origin_s`` for a trimmed media file."""
    if origin_s <= 0.0:
        return timeline
    data = timeline.model_dump()
    cut = data["layers"]["cut"]
    cut["start"] = max(0.0, round(float(cut["start"]) - origin_s, 6))
    cut["end"] = max(cut["start"], round(float(cut["end"]) - origin_s, 6))
    keep = []
    for seg in cut.get("keep") or []:
        s = max(0.0, round(float(seg[0]) - origin_s, 6))
        e = max(s, round(float(seg[1]) - origin_s, 6))
        if e > s:
            keep.append((s, e))
    cut["keep"] = keep
    return type(timeline).model_validate(data)


@router.post("/api/jobs/{jid}/clips/{cid}/export")
def export_clip_interop(jid: str, cid: str, body: ExportRequest) -> dict[str, Any]:
    fmt = body.format or "otio"
    if fmt not in _FORMAT_META or not _flag_enabled(fmt):
        raise HTTPException(404, f"Export format {fmt} is disabled.")

    validate_id(jid, "jid")
    validate_id(cid, "cid")
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    if clip.get("status") not in ("done", None):
        raise HTTPException(409, "Clip is not finished yet.")

    handle_s = (
        float(body.handle_s)
        if body.handle_s is not None
        else float(getattr(config, "PUBLISH_HANDLE_S", 30))
    )
    max_s = float(getattr(config, "PUBLISH_HANDLE_MAX_S", 120))
    timeline = edit_service.timeline_for(job, clip)
    export_dir = handles.exports_dir(str(Path(job["dir"])), cid).resolve()
    export_dir.mkdir(parents=True, exist_ok=True)

    media_path, media_url, media_kind, media_origin_s, media_dur_s = (
        _resolve_media_item(
            job,
            clip,
            export_dir,
            handle_s,
            max_s,
            use_extended_render=body.use_extended_render,
        )
    )
    build_timeline = _rebase_timeline(timeline, media_origin_s)
    build_handle_s = 0.0 if media_kind == "clip" else handle_s
    build_words: list[dict[str, Any]] | None = None
    if media_origin_s > 0.0:
        orig_words = otio_doc._load_words(job, clip, None)
        build_words = [
            {
                **dict(w),
                "s": float(w.get("s", 0.0)) - media_origin_s,
                "e": float(w.get("e", 0.0)) - media_origin_s,
            }
            for w in orig_words
        ]
    ext = _FORMAT_META[fmt][1]
    out_filename = f"{cid}{ext}"

    tmp_root = config.DATA_DIR / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)

    try:
        doc = otio_doc.build(
            job,
            clip,
            timeline=build_timeline,
            handle_s=build_handle_s,
            max_handle_s=max_s,
            export_dir=export_dir,
            words=build_words,
            source_duration=media_dur_s,
            media_url=media_url or None,
        )
        spec_handles = (
            doc.metadata.get("clipgrid", {}).get("handles", [])
            if isinstance(doc.metadata, dict)
            else []
        )
        with tempfile.TemporaryDirectory(prefix="exp_", dir=str(tmp_root)) as tmp:
            staged = Path(tmp) / out_filename
            if fmt == "otio":
                otio_doc.write_otio(doc, staged, allowed_root=tmp_root)
            elif fmt == "premiere_xml":
                premiere_xml.export_premiere_xml(
                    doc,
                    staged,
                    media_url=media_url,
                    handles=spec_handles,
                    allowed_root=tmp_root,
                )
            else:
                fcpxml.export_fcpxml(
                    doc,
                    staged,
                    media_url=media_url,
                    handles=spec_handles,
                    allowed_root=tmp_root,
                )
            dest = export_dir / out_filename
            os.replace(str(staged), str(dest))
    except (
        otio_doc.OtioUnavailableError,
        premiere_xml.AdapterUnavailableError,
        fcpxml.AdapterUnavailableError,
    ) as exc:
        raise HTTPException(501, str(exc)) from exc

    manifest_items: list[dict[str, Any]] = []
    if media_path is not None:
        manifest_items.append(
            manifest.manifest_item(
                media_path,
                export_dir=export_dir,
                kind=media_kind,
                allowed_root=config.DATA_DIR,
            )
        )

    srt_filename: str | None = None
    if body.include_subtitles:
        words = otio_doc._load_words(job, clip, None)
        cap = timeline.layers.cap
        if words and cap is not None and cap.enabled:
            srt_text = manifest.cut_window_srt(
                words,
                float(timeline.layers.cut.start),
                float(timeline.layers.cut.end),
                per=otio_doc._caption_per(cap.style_id),
            )
            if srt_text:
                srt_filename = f"{cid}.srt"
                srt_path = resolve_within(export_dir, srt_filename)
                srt_path.write_text(srt_text, encoding="utf-8")
                manifest_items.append(
                    manifest.manifest_item(
                        srt_path,
                        export_dir=export_dir,
                        kind="sidecar",
                        allowed_root=export_dir,
                    )
                )

    manifest_path = manifest.write_manifest(
        export_dir,
        timeline_digest=timeline.digest(),
        items=manifest_items,
        allowed_root=config.DATA_DIR,
    )
    ctx.bump()

    base_url = f"/api/jobs/{jid}/clips/{cid}/exports"
    return {
        "format": fmt,
        "filename": out_filename,
        "url": f"{base_url}/{out_filename}",
        "mediaKind": media_kind,
        "manifest": manifest_path.name,
        "manifestUrl": f"{base_url}/{manifest_path.name}",
        "subtitle": srt_filename,
        "subtitleUrl": f"{base_url}/{srt_filename}" if srt_filename else None,
        "handleS": min(handle_s, max_s),
        "handles": spec_handles,
        "timelineDigest": timeline.digest(),
    }


@router.get("/api/jobs/{jid}/clips/{cid}/exports/{filename}")
def download_clip_export(jid: str, cid: str, filename: str) -> FileResponse:
    safe_name = os.path.basename(filename)
    if not _SAFE_EXPORT_NAME_RE.fullmatch(safe_name) or safe_name in (".", ".."):
        raise HTTPException(400, "Invalid filename")
    job = _job_or_404(jid)
    validate_id(jid, "jid")
    validate_id(cid, "cid")
    job_dir = resolve_within(config.DATA_DIR, str(job["dir"]))
    export_dir = handles.exports_dir(str(job_dir), cid).resolve()
    target = (export_dir / safe_name).resolve()
    if not target.is_relative_to(export_dir) or not target.is_file():
        raise HTTPException(404, "Export file not found")
    media_type = "application/octet-stream"
    if target.suffix == ".otio" or target.suffix == ".json":
        media_type = "application/json"
    elif target.suffix in (".xml", ".fcpxml"):
        media_type = "application/xml"
    elif target.suffix == ".srt":
        media_type = "text/plain; charset=utf-8"
    return FileResponse(target, filename=safe_name, media_type=media_type)
