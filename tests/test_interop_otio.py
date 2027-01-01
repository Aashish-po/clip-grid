"""Tests for interop OTIO (OTIO intermediate document builder)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import render
from app.edit.timeline import (
    AudioLayer,
    CameraLayer,
    CaptionsLayer,
    CutLayer,
    Layers,
    TextLayer,
    Timeline,
)
from app.interop import otio_doc


def _sample_timeline() -> Timeline:
    return Timeline(
        timeline_id="clip-1",
        source_sha="abc123",
        aspect="9:16",
        brand_kit="creator-brand",
        hashtags=["#shorts", "#clipgrid"],
        meta={
            "file": "clip-1.mp4",
            "layout": "blur",
            "facecam": [10, 20, 100, 100],
            "src_offset": 0.0,
            "src_end": 120.0,
            "style": "bounce",
            "template": "bounce",
            "look": {"accent": "#ff0000"},
            "description": "Clip description",
        },
        layers=Layers(
            cut=CutLayer(
                id="cut_00000001",
                start=10.0,
                end=40.0,
                keep=[(10.0, 20.0), (25.0, 40.0)],
            ),
            cam=CameraLayer(
                id="cam_00000001", mode="plan", plan_key="plan-v1", zoom=1.1
            ),
            cap=CaptionsLayer(id="cap_00000001", style_id="bounce", enabled=True),
            txt=[
                TextLayer(
                    id="txt_00000001", text="Wait for this!", role="hook", y=12.0
                ),
                TextLayer(id="txt_00000002", text="My Best Clip", role="title", y=6.0),
            ],
            aud=AudioLayer(id="aud_00000001", music="", gain_db=-18.0, duck=True),
        ),
    )


def _sample_words() -> list[dict[str, Any]]:
    return [
        {"w": "Hello", "s": 10.5, "e": 11.0},
        {"w": "world.", "s": 11.1, "e": 11.6},
        {"w": "Second", "s": 12.5, "e": 13.0},
        {"w": "line", "s": 13.1, "e": 13.5},
    ]


def test_resolve_fps_and_integer_frames() -> None:
    assert otio_doc.resolve_fps({"fps": 29.97}) == 29.97
    assert otio_doc.resolve_fps({"source_fps": 60}) == 60
    assert otio_doc.resolve_fps({}, camera_plan={"fps": 24}) == 24
    assert otio_doc.resolve_fps({}) == render._resolve_out_fps()

    assert isinstance(otio_doc.to_frames(1.5, 30), int)
    assert otio_doc.to_frames(1.5, 30) == 45


def test_build_spec_mapping_counts_and_metadata(tmp_path: Path) -> None:
    src = tmp_path / "source.mp4"
    src.write_bytes(b"mp4")
    export_dir = tmp_path / "clips" / "clip-1" / "exports"
    export_dir.mkdir(parents=True)

    tl = _sample_timeline()
    job = {
        "id": "job-1",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
        "fps": 30,
    }
    clip = {
        "id": "clip-1",
        "title": "My Best Clip",
        "markers": [
            {"name": "Punchline", "role": "punchline", "start": 5.0, "end": 6.0}
        ],
    }
    cam_plan = {"version": 1, "fps": 30, "n_frames": 900, "confidence": 0.9}

    spec = otio_doc.build_spec(
        job,
        clip,
        timeline=tl,
        camera_plan=cam_plan,
        handle_s=5.0,
        export_dir=export_dir,
        words=_sample_words(),
    )

    assert spec["rate"] == 30
    assert isinstance(spec["global_start_frame"], int)
    # Multi-segment cut keep -> 2 video clips and 2 audio clips.
    assert len(spec["tracks"]["video"]) == 2
    assert len(spec["tracks"]["audio"]) == 2
    assert spec["tracks"]["subtitles"] is not None
    assert len(spec["tracks"]["subtitles"]) == 2

    first_vid = spec["tracks"]["video"][0]
    # Handles widen source range: 10..20 with 5s handle -> 5..25 (600 frames).
    assert first_vid["source_start_frame"] == 150
    assert first_vid["source_duration_frames"] == 600
    assert first_vid["available_duration_frames"] == 3600
    assert first_vid["target_url"].endswith("source.mp4")
    assert first_vid["effects"][0]["effect_name"] == "ClipGrid.Reframe"
    assert len(first_vid["markers"]) == 3  # hook + title + punchline

    cg = spec["metadata"]["clipgrid"]
    assert cg["camera"]["plan"]["confidence"] == 0.9
    assert cg["brand"]["brand_kit"] == "creator-brand"
    assert cg["publish"]["hashtags"] == ["#shorts", "#clipgrid"]
    for key in ("file", "layout", "facecam", "src_offset", "src_end"):
        assert key in cg["meta"]


def test_caption_cues_match_render_groups_and_ignore_handles() -> None:
    words = _sample_words()
    cues_no_handle = otio_doc.caption_cues(words, 10.0, 40.0, per=3)
    assert len(cues_no_handle) == 2
    assert cues_no_handle[0]["text"] == "Hello world"
    assert cues_no_handle[1]["text"] == "Second line"
    # Verify CAPTION_LEAD applied identically to render.build_ass.
    expected_start = max(0.0, (10.5 - render.CAPTION_LEAD) - 10.0)
    assert abs(cues_no_handle[0]["start"] - expected_start) < 1e-6


def test_otio_round_trip_when_installed(tmp_path: Path) -> None:
    otio = pytest.importorskip("opentimelineio")
    src = tmp_path / "source.mp4"
    src.write_bytes(b"mp4")
    tl = _sample_timeline()
    job = {
        "id": "job-1",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
        "fps": 30,
    }
    clip = {"id": "clip-1", "title": "My Best Clip"}

    doc = otio_doc.build(job, clip, timeline=tl, handle_s=30.0, words=_sample_words())
    out_file = otio_doc.write_otio(doc, tmp_path / "out.otio")
    loaded = otio_doc.read_otio(out_file)

    assert len(loaded.tracks) == len(doc.tracks)
    assert len(loaded.tracks[0]) == len(tl.layers.cut.keep)
    assert isinstance(
        loaded.tracks[0][0].media_reference, otio.schema.ExternalReference
    )
    assert loaded.tracks[0][0].media_reference.available_range.duration.value == 3600
    assert "camera" in loaded.metadata["clipgrid"]
    assert "brand" in loaded.metadata["clipgrid"]
    assert "publish" in loaded.metadata["clipgrid"]


def test_auto_loads_camera_plan_from_clip_dir(tmp_path: Path) -> None:
    import json

    src = tmp_path / "source.mp4"
    src.write_bytes(b"mp4")
    plan_dir = tmp_path / "clips" / "clip-1"
    plan_dir.mkdir(parents=True)
    (plan_dir / "camera_plan.json").write_text(
        json.dumps({"version": 2, "fps": 24, "n_frames": 720, "confidence": 0.85}),
        encoding="utf-8",
    )
    tl = _sample_timeline()
    job = {
        "id": "job-1",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
    }
    clip = {"id": "clip-1", "title": "Auto Plan Clip"}
    spec = otio_doc.build_spec(job, clip, timeline=tl, words=_sample_words())
    assert spec["rate"] == 24
    assert spec["metadata"]["clipgrid"]["camera"]["plan"]["confidence"] == 0.85


def test_build_constructs_otio_schema_with_integer_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify build() invokes OTIO schema constructors with strictly int RationalTime values."""

    class _RT:
        def __init__(self, value: Any, rate: Any) -> None:
            assert type(value) is int, f"float leaked into RationalTime: {value!r}"
            self.value = value
            self.rate = rate

    class _TR:
        def __init__(self, start_time: _RT, duration: _RT) -> None:
            self.start_time = start_time
            self.duration = duration

    class _TrackKind:
        Video = "Video"
        Audio = "Audio"

    class _Marker:
        def __init__(
            self, name: str, marked_range: _TR, metadata: dict[str, Any]
        ) -> None:
            self.name = name
            self.marked_range = marked_range
            self.metadata = metadata

    class _Effect:
        def __init__(
            self, name: str, effect_name: str, metadata: dict[str, Any]
        ) -> None:
            self.name = name
            self.effect_name = effect_name
            self.metadata = metadata

    class _ExtRef:
        def __init__(self, target_url: str, available_range: _TR) -> None:
            self.target_url = target_url
            self.available_range = available_range

    class _Clip:
        def __init__(
            self,
            name: str,
            source_range: _TR,
            media_reference: _ExtRef | None = None,
            metadata: dict[str, Any] | None = None,
        ) -> None:
            self.name = name
            self.source_range = source_range
            self.media_reference = media_reference
            self.metadata = metadata or {}
            self.effects: list[_Effect] = []
            self.markers: list[_Marker] = []

    class _Track(list):
        def __init__(self, name: str, kind: str) -> None:
            super().__init__()
            self.name = name
            self.kind = kind

    class _Timeline:
        def __init__(
            self, name: str, global_start_time: _RT, metadata: dict[str, Any]
        ) -> None:
            self.name = name
            self.global_start_time = global_start_time
            self.metadata = metadata
            self.tracks: list[_Track] = []

    class _FakeOtio:
        class opentime:
            RationalTime = _RT
            TimeRange = _TR

        class schema:
            TrackKind = _TrackKind
            Timeline = _Timeline
            Track = _Track
            Clip = _Clip
            ExternalReference = _ExtRef
            Effect = _Effect
            Marker = _Marker

    monkeypatch.setattr(otio_doc, "require_otio", lambda: _FakeOtio)
    src = tmp_path / "source.mp4"
    src.write_bytes(b"mp4")
    tl = _sample_timeline()
    job = {
        "id": "job-1",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
        "fps": 30,
    }
    clip = {"id": "clip-1", "title": "Schema Check"}
    doc = otio_doc.build(job, clip, timeline=tl, handle_s=5.0, words=_sample_words())

    assert [t.kind for t in doc.tracks] == ["Video", "Audio", "Subtitles"]
    assert len(doc.tracks[0]) == 2
    assert len(doc.tracks[1]) == 2
    assert len(doc.tracks[2]) == 2
    assert doc.tracks[0][0].effects[0].effect_name == "ClipGrid.Reframe"
    assert doc.tracks[0][0].media_reference.available_range.duration.value == 3600
    assert doc.tracks[2][0].markers  # word timing markers attached
