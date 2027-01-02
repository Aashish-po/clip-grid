"""OpenTimelineIO intermediate document builder .

Converts a ClipGrid ``Timeline`` (plus optional ``CameraPlan`` and transcript
words) into a normalized ``otio.schema.Timeline`` with frame-accurate
``RationalTime`` values everywhere — no floats enter the OTIO document.

The pure ``build_spec()`` function computes the exact structure and frame math
so it can be tested independently, while ``build()`` constructs real
``otio.schema.*`` objects (never hand-written JSON) using the installed
``opentimelineio`` package.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from app import config, render
from app.edit import service as edit_service
from app.edit.timeline import Timeline
from app.interop import handles
from app.interop.path_guard import resolve_within

logger = logging.getLogger(__name__)

_META_PASSTHROUGH_KEYS = ("file", "layout", "facecam", "src_offset", "src_end")
_NTSC_RATES = (
    (23.976, Fraction(24000, 1001)),
    (29.97, Fraction(30000, 1001)),
    (59.94, Fraction(60000, 1001)),
)


class OtioUnavailableError(RuntimeError):
    """Raised when the optional ``opentimelineio`` package is not installed."""


def require_otio() -> Any:
    """Import and return ``opentimelineio``, or raise ``OtioUnavailableError``."""
    try:
        import opentimelineio as otio  # type: ignore[import-untyped]
    except ImportError as exc:
        raise OtioUnavailableError(
            "OpenTimelineIO is not installed. Install opentimelineio>=0.17,<0.18 "
            "(e.g. `pip install 'clipgrid[interop]'`) to export OTIO timelines."
        ) from exc
    return otio


def available_adapters() -> list[str]:
    """Return adapter names registered with the installed OpenTimelineIO build."""
    otio = require_otio()
    return sorted(str(name) for name in otio.adapters.available_adapter_names())


def resolve_fps(
    job: Mapping[str, Any],
    camera_plan: Mapping[str, Any] | None = None,
) -> Fraction | int:
    """Derive timeline fps from job metadata or camera plan, else renderer default."""
    candidates: list[Any] = [
        job.get("fps"),
        job.get("source_fps"),
        (job.get("meta") or {}).get("fps")
        if isinstance(job.get("meta"), Mapping)
        else None,
        (job.get("source") or {}).get("fps")
        if isinstance(job.get("source"), Mapping)
        else None,
        camera_plan.get("fps") if isinstance(camera_plan, Mapping) else None,
    ]
    for raw in candidates:
        rate = _rate_fraction(raw)
        if rate is not None:
            return int(rate) if rate.denominator == 1 else rate
    return render._resolve_out_fps()


def _rate_fraction(raw: Any) -> Fraction | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        rate = Fraction(str(raw))
    except (OverflowError, TypeError, ValueError, ZeroDivisionError):
        return None
    if rate <= 0:
        return None
    for nominal, ntsc_rate in _NTSC_RATES:
        if abs(float(rate) - nominal) <= 0.001:
            return ntsc_rate
    return rate


def to_frames(seconds: float, rate: Fraction | float) -> int:
    """Convert seconds to integer frame count at *rate* (no float RationalTime values)."""
    exact_rate = _rate_fraction(rate)
    if exact_rate is None:
        raise ValueError("Frame rate must be a positive number")
    return round(Fraction(str(seconds)) * exact_rate)


def relative_media_url(
    target: Path | str, export_dir: Path | None, allowed_root: Path | None = None
) -> str:
    """Return a validated media URL relative to *export_dir* when possible.

    When *allowed_root* is omitted, *export_dir* acts as the root boundary so
    paths are never resolved without a root constraint. Fails closed with
    ``ValueError`` if *target* escapes the allowed root (or *export_dir* when
    *allowed_root* is ``None``). When *target* is validated inside
    *allowed_root* but outside *export_dir* (e.g. a job's ``source.mp4``),
    returns the resolved canonical path rather than raw input.
    """
    if not target:
        return ""
    raw = str(target)
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        return raw
    if export_dir is None:
        if allowed_root is None:
            raise ValueError(
                "export_dir or allowed_root is required for non-URI media paths"
            )
        root_path = Path(allowed_root).resolve()
        resolved = resolve_within(root_path, raw)
        if not resolved.is_relative_to(root_path):
            raise ValueError("Target path escapes allowed root")
        return os.fspath(resolved)
    e_path = Path(export_dir).resolve()
    base_root = Path(allowed_root).resolve() if allowed_root is not None else e_path
    t_path = resolve_within(base_root, raw)
    if not t_path.is_relative_to(base_root):
        raise ValueError("Target path escapes allowed root")
    if t_path.is_relative_to(e_path):
        return t_path.relative_to(e_path).as_posix()
    if allowed_root is None:
        raise ValueError("Target path escapes export_dir")
    return os.fspath(t_path)


def _caption_per(style_id: str) -> int:
    style = render.STYLES.get(str(style_id or "").lower())
    if isinstance(style, Mapping) and style.get("per"):
        return int(style["per"])
    return 3


def caption_cues(
    words: Sequence[Mapping[str, Any]],
    cut_start: float,
    cut_end: float,
    *,
    per: int = 3,
) -> list[dict[str, Any]]:
    """Group caption words using ``render._groups`` and ``CAPTION_LEAD`` rules.

    Times returned are cut-window relative (``0 .. cut_end - cut_start``) and
    are never shifted by handle padding.
    """
    shifted = [
        {
            **w,
            "s": float(w["s"]) - render.CAPTION_LEAD,
            "e": float(w["e"]) - render.CAPTION_LEAD,
        }
        for w in words
        if isinstance(w, Mapping) and "s" in w and "e" in w
    ]
    inside = [
        {**w, "w": render._clean(w.get("w", ""))}
        for w in shifted
        if float(w["s"]) >= cut_start - 0.05 and float(w["s"]) < cut_end
    ]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: float(w["s"]))
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(float(w["s"]), min(float(w["e"]), float(inside[i + 1]["s"])))
    groups = render._groups(inside, max(1, int(per)))
    cues: list[dict[str, Any]] = []
    for gi, grp in enumerate(groups):
        g_start = max(0.0, float(grp[0]["s"]) - cut_start)
        next_start = float(groups[gi + 1][0]["s"]) if gi + 1 < len(groups) else cut_end
        g_end = min(float(grp[-1]["e"]) + 0.25, next_start) - cut_start
        if g_end - g_start < 0.02:
            continue
        word_marks: list[dict[str, Any]] = []
        texts: list[str] = []
        for w in grp:
            cleaned = re.sub(r"[.,;:]+$", "", str(w["w"]))
            texts.append(cleaned)
            word_marks.append(
                {
                    "text": cleaned,
                    "start": max(g_start, float(w["s"]) - cut_start),
                    "end": max(g_start, min(g_end, float(w["e"]) - cut_start)),
                }
            )
        cues.append(
            {
                "start": g_start,
                "end": g_end,
                "text": " ".join(texts).strip(),
                "words": word_marks,
            }
        )
    return cues


def _resolve_kept_ranges(timeline: Timeline) -> list[tuple[float, float]]:
    cut = timeline.layers.cut
    if cut.keep:
        return [(float(s), float(e)) for s, e in cut.keep if float(e) > float(s)]
    return [(float(cut.start), float(cut.end))]


def _resolve_source_duration(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    kept: Sequence[tuple[float, float]],
    explicit: float | None,
) -> float:
    if explicit is not None and explicit > 0:
        return float(explicit)
    for field, raw in (
        ("duration", job.get("duration")),
        ("source_duration", clip.get("source_duration")),
    ):
        if raw is not None:
            try:
                val = float(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                logger.debug(
                    "Ignoring invalid %s value for source duration: %r", field, raw
                )
    return max((e for _s, e in kept), default=0.0)


def _resolve_media_url(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    timeline: Timeline,
    media_url: str | None,
    export_dir: Path | None,
) -> str:
    if media_url is not None:
        return relative_media_url(media_url, export_dir, allowed_root=config.DATA_DIR)
    if job.get("source_path"):
        return relative_media_url(
            str(job["source_path"]), export_dir, allowed_root=config.DATA_DIR
        )
    meta_file = timeline.meta.get("file") or clip.get("file")
    if meta_file and job.get("dir"):
        job_dir = job.get("dir", "")
        candidate = Path(str(job_dir)) / "clips" / str(meta_file)
        return relative_media_url(candidate, export_dir, allowed_root=config.DATA_DIR)
    return str(meta_file or "")


def _build_markers(
    timeline: Timeline,
    clip: Mapping[str, Any],
    rate: Fraction | int,
    *,
    cut_start_frame: int = 0,
) -> list[dict[str, Any]]:
    markers: list[dict[str, Any]] = []
    cut_len = max(
        0.0, float(timeline.layers.cut.end) - float(timeline.layers.cut.start)
    )
    dur_frames = to_frames(cut_len, rate)
    for txt in timeline.layers.txt:
        markers.append(
            {
                "name": txt.text,
                "role": txt.role,
                "start_frame": cut_start_frame,
                "duration_frames": max(1, dur_frames),
                "metadata": {
                    "clipgrid": {"role": txt.role, "layer_id": txt.id, "y": txt.y}
                },
            }
        )
    for raw_m in clip.get("markers") or ():
        if not isinstance(raw_m, Mapping):
            continue
        m_start = float(raw_m.get("start", 0.0))
        m_end = float(raw_m.get("end", m_start))
        markers.append(
            {
                "name": str(raw_m.get("name") or raw_m.get("role") or "marker"),
                "role": str(raw_m.get("role") or "marker"),
                "start_frame": to_frames(m_start, rate),
                "duration_frames": max(0, to_frames(max(0.0, m_end - m_start), rate)),
                "metadata": {"clipgrid": dict(raw_m)},
            }
        )
    return markers


def _load_camera_plan(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    camera_plan: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    if camera_plan is not None:
        return camera_plan
    inline = clip.get("camera_plan")
    if isinstance(inline, Mapping):
        return inline
    job_dir = job.get("dir")
    cid = clip.get("id")
    if job_dir and cid:
        p = Path(str(job_dir)) / "clips" / str(cid) / "camera_plan.json"
        if p.is_file():
            import json

            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, Mapping):
                    return loaded
            except (OSError, ValueError):
                return None
    return None


def _load_words(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    words: Sequence[Mapping[str, Any]] | None,
) -> list[Mapping[str, Any]]:
    if words is not None:
        return list(words)
    if clip.get("words") and isinstance(clip["words"], Sequence):
        return list(clip["words"])
    if job.get("words") and isinstance(job["words"], Sequence):
        return list(job["words"])
    job_dir = job.get("dir")
    if job_dir:
        wpath = Path(str(job_dir)) / "words.json"
        if wpath.is_file():
            import json

            try:
                loaded = json.loads(wpath.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    return loaded
            except (OSError, ValueError):
                return []
    return []


def build_spec(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    timeline: Timeline | None = None,
    camera_plan: Mapping[str, Any] | None = None,
    *,
    handle_s: float = 0.0,
    max_handle_s: float | None = None,
    export_dir: Path | None = None,
    words: Sequence[Mapping[str, Any]] | None = None,
    source_duration: float | None = None,
    media_url: str | None = None,
) -> dict[str, Any]:
    """Compute a normalized, frame-integer timeline spec per Plan 08 §4.3.5."""
    tl = (
        timeline
        if timeline is not None
        else edit_service.timeline_for(dict(job), dict(clip))
    )
    resolved_plan = _load_camera_plan(job, clip, camera_plan)
    rate = resolve_fps(job, resolved_plan)
    rate_value = float(rate)
    kept = _resolve_kept_ranges(tl)
    src_dur = _resolve_source_duration(job, clip, kept, source_duration)
    target_url = _resolve_media_url(job, clip, tl, media_url, export_dir)
    first_cut_start_f = to_frames(kept[0][0], rate) if kept else 0
    markers = _build_markers(tl, clip, rate, cut_start_frame=first_cut_start_f)

    cam_layer = tl.layers.cam
    camera_meta: dict[str, Any] | None = None
    if cam_layer is not None or resolved_plan is not None:
        camera_meta = {
            "layer": cam_layer.model_dump() if cam_layer is not None else None,
            "plan": dict(resolved_plan) if resolved_plan is not None else None,
        }

    brand_meta: dict[str, Any] = {
        "brand_kit": tl.brand_kit,
        "look": tl.meta.get("look"),
        "style": tl.meta.get("style"),
        "template": tl.meta.get("template"),
        "aspect": tl.aspect,
    }
    title = next(
        (t.text for t in tl.layers.txt if t.role == "title"),
        str(clip.get("title") or clip.get("hook") or tl.timeline_id),
    )
    publish_meta: dict[str, Any] = {
        "title": title,
        "description": str(tl.meta.get("description") or clip.get("description") or ""),
        "hashtags": list(tl.hashtags),
    }
    passthrough_meta = {k: tl.meta[k] for k in _META_PASSTHROUGH_KEYS if k in tl.meta}

    video_clips: list[dict[str, Any]] = []
    audio_clips: list[dict[str, Any]] = []
    handles_info: list[dict[str, float]] = []
    avail_frames = to_frames(src_dur, rate)

    for idx, (seg_start, seg_end) in enumerate(kept):
        hw = handles.window(
            seg_start,
            seg_end,
            src_dur,
            handle_s=handle_s,
            max_s=max_handle_s,
        )
        src_start_f = to_frames(hw.ext_start, rate)
        src_dur_f = max(1, to_frames(hw.ext_end - hw.ext_start, rate))
        cut_start_f = to_frames(seg_start, rate)
        cut_dur_f = max(1, to_frames(seg_end - seg_start, rate))
        h_dict = {
            "head": hw.head,
            "tail": hw.tail,
            "ext_start": hw.ext_start,
            "ext_end": hw.ext_end,
            "cut_start": seg_start,
            "cut_end": seg_end,
        }
        handles_info.append(h_dict)
        effects: list[dict[str, Any]] = []
        if cam_layer is not None:
            effects.append(
                {
                    "name": "ClipGrid.Reframe",
                    "effect_name": "ClipGrid.Reframe",
                    "metadata": {"clipgrid": {"camera": camera_meta}},
                }
            )
        clip_name = (
            f"{tl.timeline_id}" if len(kept) == 1 else f"{tl.timeline_id}_{idx + 1}"
        )
        video_clips.append(
            {
                "name": clip_name,
                "target_url": target_url,
                "available_start_frame": 0,
                "available_duration_frames": max(avail_frames, src_start_f + src_dur_f),
                # Active edit range uses the cut; handles live in available_range.
                "source_start_frame": cut_start_f,
                "source_duration_frames": cut_dur_f,
                "cut_start_frame": cut_start_f,
                "cut_duration_frames": cut_dur_f,
                "effects": effects,
                "markers": markers if idx == 0 else [],
                "handles": h_dict,
            }
        )
        if tl.layers.aud is not None:
            audio_clips.append(
                {
                    "name": f"{clip_name}_audio",
                    "target_url": target_url,
                    "available_start_frame": 0,
                    "available_duration_frames": max(
                        avail_frames, src_start_f + src_dur_f
                    ),
                    "source_start_frame": cut_start_f,
                    "source_duration_frames": cut_dur_f,
                    "handles": h_dict,
                }
            )

    cap_layer = tl.layers.cap
    subtitle_clips: list[dict[str, Any]] = []
    if cap_layer is not None and cap_layer.enabled:
        raw_words = _load_words(job, clip, words)
        if raw_words:
            cumulative_offset = 0.0
            ci = 0
            for seg_start, seg_end in kept:
                seg_cues = caption_cues(
                    raw_words,
                    seg_start,
                    seg_end,
                    per=_caption_per(cap_layer.style_id),
                )
                for cue in seg_cues:
                    cue_start = cumulative_offset + float(cue["start"])
                    cue_end = cumulative_offset + float(cue["end"])
                    c_start_f = to_frames(cue_start, rate)
                    c_dur_f = max(1, to_frames(cue_end - cue_start, rate))
                    w_markers = [
                        {
                            "name": wm["text"],
                            "start_frame": to_frames(
                                float(wm["start"]) - float(cue["start"]), rate
                            ),
                            "duration_frames": max(
                                0,
                                to_frames(float(wm["end"]) - float(wm["start"]), rate),
                            ),
                            "metadata": {"clipgrid": {"word": wm["text"]}},
                        }
                        for wm in cue["words"]
                    ]
                    subtitle_clips.append(
                        {
                            "name": cue["text"] or f"cue_{ci + 1}",
                            "source_start_frame": c_start_f,
                            "source_duration_frames": c_dur_f,
                            "text": cue["text"],
                            "markers": w_markers,
                        }
                    )
                    ci += 1
                cumulative_offset += max(0.0, float(seg_end) - float(seg_start))

    return {
        "name": title,
        "timeline_id": tl.timeline_id,
        "timeline_digest": tl.digest(),
        "rate": rate_value,
        "global_start_frame": 0,
        "tracks": {
            "video": video_clips,
            "audio": audio_clips if tl.layers.aud is not None else None,
            "subtitles": subtitle_clips
            if (cap_layer is not None and cap_layer.enabled and subtitle_clips)
            else None,
        },
        "metadata": {
            "clipgrid": {
                "timeline_id": tl.timeline_id,
                "timeline_digest": tl.digest(),
                "fps": rate_value,
                "camera": camera_meta,
                "brand": brand_meta,
                "publish": publish_meta,
                "handles": handles_info,
                "meta": passthrough_meta,
            }
        },
    }


def build(
    job: Mapping[str, Any],
    clip: Mapping[str, Any],
    timeline: Timeline | None = None,
    camera_plan: Mapping[str, Any] | None = None,
    *,
    handle_s: float = 0.0,
    max_handle_s: float | None = None,
    export_dir: Path | None = None,
    words: Sequence[Mapping[str, Any]] | None = None,
    source_duration: float | None = None,
    media_url: str | None = None,
) -> Any:
    """Build an ``otio.schema.Timeline`` from a ClipGrid timeline and camera plan."""
    otio = require_otio()
    spec = build_spec(
        job,
        clip,
        timeline=timeline,
        camera_plan=camera_plan,
        handle_s=handle_s,
        max_handle_s=max_handle_s,
        export_dir=export_dir,
        words=words,
        source_duration=source_duration,
        media_url=media_url,
    )
    rate = spec["rate"]
    rt = otio.opentime.RationalTime
    tr = otio.opentime.TimeRange

    doc = otio.schema.Timeline(
        name=spec["name"],
        global_start_time=rt(spec["global_start_frame"], rate),
        metadata=spec["metadata"],
    )

    video_track = otio.schema.Track(name="Video", kind=otio.schema.TrackKind.Video)
    for vc in spec["tracks"]["video"]:
        ref = otio.schema.ExternalReference(
            target_url=vc["target_url"],
            available_range=tr(
                rt(vc["available_start_frame"], rate),
                rt(vc["available_duration_frames"], rate),
            ),
        )
        otio_clip = otio.schema.Clip(
            name=vc["name"],
            media_reference=ref,
            source_range=tr(
                rt(vc["source_start_frame"], rate),
                rt(vc["source_duration_frames"], rate),
            ),
            metadata={
                "clipgrid": {
                    "cut_range": {
                        "start_frame": vc["cut_start_frame"],
                        "duration_frames": vc["cut_duration_frames"],
                    },
                    "handles": vc["handles"],
                }
            },
        )
        for ef in vc["effects"]:
            otio_clip.effects.append(
                otio.schema.Effect(
                    name=ef["name"],
                    effect_name=ef["effect_name"],
                    metadata=ef["metadata"],
                )
            )
        for mk in vc["markers"]:
            otio_clip.markers.append(
                otio.schema.Marker(
                    name=mk["name"],
                    marked_range=tr(
                        rt(mk["start_frame"], rate),
                        rt(mk["duration_frames"], rate),
                    ),
                    metadata=mk["metadata"],
                )
            )
        video_track.append(otio_clip)
    doc.tracks.append(video_track)

    if spec["tracks"]["audio"] is not None:
        audio_track = otio.schema.Track(name="Audio", kind=otio.schema.TrackKind.Audio)
        for ac in spec["tracks"]["audio"]:
            ref = otio.schema.ExternalReference(
                target_url=ac["target_url"],
                available_range=tr(
                    rt(ac["available_start_frame"], rate),
                    rt(ac["available_duration_frames"], rate),
                ),
            )
            audio_track.append(
                otio.schema.Clip(
                    name=ac["name"],
                    media_reference=ref,
                    source_range=tr(
                        rt(ac["source_start_frame"], rate),
                        rt(ac["source_duration_frames"], rate),
                    ),
                    metadata={"clipgrid": {"handles": ac["handles"]}},
                )
            )
        doc.tracks.append(audio_track)

    if spec["tracks"]["subtitles"] is not None:
        sub_kind = getattr(otio.schema.TrackKind, "Subtitles", "Subtitles")
        sub_track = otio.schema.Track(name="Subtitles", kind=sub_kind)
        cursor_frame = 0
        for sc in spec["tracks"]["subtitles"]:
            c_start_f = int(sc["source_start_frame"])
            c_dur_f = int(sc["source_duration_frames"])
            if c_start_f > cursor_frame:
                sub_track.append(
                    otio.schema.Gap(
                        source_range=tr(
                            rt(0, rate),
                            rt(c_start_f - cursor_frame, rate),
                        )
                    )
                )
            sub_clip = otio.schema.Clip(
                name=sc["name"],
                source_range=tr(rt(0, rate), rt(c_dur_f, rate)),
                metadata={
                    "clipgrid": {
                        "text": sc["text"],
                        "start_frame": c_start_f,
                    }
                },
            )
            for wm in sc["markers"]:
                sub_clip.markers.append(
                    otio.schema.Marker(
                        name=wm["name"],
                        marked_range=tr(
                            rt(wm["start_frame"], rate),
                            rt(wm["duration_frames"], rate),
                        ),
                        metadata=wm["metadata"],
                    )
                )
            sub_track.append(sub_clip)
            cursor_frame = max(cursor_frame, c_start_f + c_dur_f)
        doc.tracks.append(sub_track)

    return doc


def write_otio(
    doc: Any, out_path: Path | str, allowed_root: Path | None = None
) -> Path:
    """Serialize *doc* using OTIO's ``otio_json`` adapter inside *allowed_root*."""
    if allowed_root is None:
        raise ValueError("allowed_root is required when writing OTIO output")
    otio = require_otio()
    root_path = Path(allowed_root).resolve()
    dest = resolve_within(root_path, out_path)
    if not dest.is_relative_to(root_path):
        raise ValueError("Destination escapes allowed_root")
    dest.parent.mkdir(parents=True, exist_ok=True)
    otio.adapters.write_to_file(doc, os.fspath(dest), adapter_name="otio_json")
    return dest


def read_otio(path: Path | str) -> Any:
    """Read an OTIO document back through OTIO's ``otio_json`` adapter."""
    otio = require_otio()
    return otio.adapters.read_from_file(str(path), adapter_name="otio_json")
