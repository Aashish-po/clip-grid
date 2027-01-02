"""Tests for interop OTIO (OTIO intermediate document builder)."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from app import config, render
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
    assert otio_doc.resolve_fps({"fps": 29.97}) == Fraction(30000, 1001)
    assert otio_doc.resolve_fps({"source_fps": 60}) == 60
    assert otio_doc.resolve_fps({}, camera_plan={"fps": 24}) == 24
    assert otio_doc.resolve_fps({}) == render._resolve_out_fps()

    assert isinstance(otio_doc.to_frames(1.5, 30), int)
    assert otio_doc.to_frames(1.5, 30) == 45
    assert otio_doc.to_frames(100100.0, 29.97) == 3_000_000


@pytest.mark.parametrize(
    ("reported_fps", "expected_rate"),
    [
        (23.976, Fraction(24000, 1001)),
        (29.97, Fraction(30000, 1001)),
        (59.94, Fraction(60000, 1001)),
    ],
)
def test_resolve_fps_normalizes_ntsc_rates(
    reported_fps: float, expected_rate: Fraction
) -> None:
    assert otio_doc.resolve_fps({"fps": reported_fps}) == expected_rate


def test_build_spec_mapping_counts_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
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
    # Active edit range uses the cut (10..20 = frames 300..600); handles live in available_range.
    assert first_vid["source_start_frame"] == 300
    assert first_vid["source_duration_frames"] == 300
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


def test_otio_round_trip_when_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    otio = pytest.importorskip("opentimelineio")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    src = tmp_path / "source.mp4"
    src.write_bytes(b"mp4")
    tl = _sample_timeline()
    job = {
        "id": "job-1",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
        "fps": 29.97,
    }
    clip = {"id": "clip-1", "title": "My Best Clip"}

    doc = otio_doc.build(job, clip, timeline=tl, handle_s=30.0, words=_sample_words())
    out_file = otio_doc.write_otio(doc, tmp_path / "out.otio", allowed_root=tmp_path)
    loaded = otio_doc.read_otio(out_file)

    assert len(loaded.tracks) == len(doc.tracks)
    assert len(loaded.tracks[0]) == len(tl.layers.cut.keep)
    assert isinstance(
        loaded.tracks[0][0].media_reference, otio.schema.ExternalReference
    )
    rate = otio_doc.resolve_fps(job)
    assert loaded.tracks[0][0].source_range.start_time.value == 300
    assert loaded.tracks[0][
        0
    ].media_reference.available_range.duration.value == otio_doc.to_frames(120.0, rate)
    assert loaded.tracks[0][0].source_range.start_time.rate == pytest.approx(
        float(Fraction(30000, 1001))
    )
    frame_time = otio.opentime.RationalTime(30000, float(rate))
    assert frame_time.to_seconds() == 1001.0
    assert frame_time.to_timecode(float(rate), True) == "00:16:41;00"
    assert "camera" in loaded.metadata["clipgrid"]
    assert "brand" in loaded.metadata["clipgrid"]
    assert "publish" in loaded.metadata["clipgrid"]


def test_auto_loads_camera_plan_from_clip_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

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

    class _Gap:
        def __init__(self, source_range: _TR) -> None:
            self.source_range = source_range

    class _FakeOtio:
        class opentime:
            RationalTime = _RT
            TimeRange = _TR

        class schema:
            TrackKind = _TrackKind
            Timeline = _Timeline
            Track = _Track
            Clip = _Clip
            Gap = _Gap
            ExternalReference = _ExtRef
            Effect = _Effect
            Marker = _Marker

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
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
    sub_clips = [item for item in doc.tracks[2] if isinstance(item, _Clip)]
    assert len(sub_clips) == 2
    assert doc.tracks[0][0].effects[0].effect_name == "ClipGrid.Reframe"
    assert doc.tracks[0][0].media_reference.available_range.duration.value == 3600
    assert sub_clips[0].markers  # word timing markers attached


def test_relative_media_url_root_boundaries(tmp_path: Path) -> None:
    root = tmp_path / "data"
    export_dir = root / "exports"
    sibling = root / "exports_evil"
    export_dir.mkdir(parents=True)
    sibling.mkdir(parents=True)

    # Inside export_dir returns POSIX relative path (with and without allowed_root).
    inside = export_dir / "sub" / "ext.mp4"
    assert otio_doc.relative_media_url(inside, export_dir) == "sub/ext.mp4"
    assert (
        otio_doc.relative_media_url(inside, export_dir, allowed_root=root)
        == "sub/ext.mp4"
    )
    assert otio_doc.relative_media_url("sub/ext.mp4", export_dir) == "sub/ext.mp4"

    # Inside allowed_root but outside export_dir returns validated resolved path
    # (and fails closed when allowed_root is omitted).
    src_in_root = root / "source.mp4"
    assert otio_doc.relative_media_url(
        src_in_root, export_dir, allowed_root=root
    ) == str(src_in_root.resolve())
    with pytest.raises(ValueError):
        otio_doc.relative_media_url(src_in_root, export_dir)

    # Non-URI target with neither export_dir nor allowed_root fails closed.
    with pytest.raises(ValueError):
        otio_doc.relative_media_url("sub/ext.mp4", None)

    # export_dir=None with allowed_root resolves strictly inside allowed_root.
    assert otio_doc.relative_media_url(src_in_root, None, allowed_root=root) == str(
        src_in_root.resolve()
    )
    with pytest.raises(ValueError):
        otio_doc.relative_media_url(tmp_path / "outside.mp4", None, allowed_root=root)

    # Traversal, sibling-prefix, and absolute outside paths fail closed.
    root_sibling = tmp_path / "data_evil"
    root_sibling.mkdir()
    for raw in (
        "../secret.mp4",
        "../exports_evil/x.mp4",
        str(sibling / "x.mp4"),
        str(tmp_path / "outside.mp4"),
    ):
        with pytest.raises(ValueError):
            otio_doc.relative_media_url(raw, export_dir)
    for raw in (
        "../secret.mp4",
        "../data_evil/x.mp4",
        str(root_sibling / "x.mp4"),
        str(tmp_path / "outside.mp4"),
    ):
        with pytest.raises(ValueError):
            otio_doc.relative_media_url(raw, export_dir, allowed_root=root)

    # URI passthrough remains intact.
    assert (
        otio_doc.relative_media_url("https://example.com/a.mp4", export_dir)
        == "https://example.com/a.mp4"
    )

    # Symlink escape inside export_dir fails closed.
    link_dir = export_dir / "link"
    try:
        link_dir.symlink_to(root_sibling, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks not permitted in this environment")
    with pytest.raises(ValueError):
        otio_doc.relative_media_url(link_dir / "x.mp4", export_dir)
    with pytest.raises(ValueError):
        otio_doc.relative_media_url(link_dir / "x.mp4", export_dir, allowed_root=root)


def test_write_otio_requires_root_and_blocks_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[str] = []

    class _FakeAdapters:
        @staticmethod
        def write_to_file(_doc: object, path: str, adapter_name: str) -> None:
            assert adapter_name == "otio_json"
            written.append(path)
            Path(path).write_text("{}", encoding="utf-8")

    class _FakeOtio:
        adapters = _FakeAdapters

    monkeypatch.setattr(otio_doc, "require_otio", lambda: _FakeOtio)
    root = tmp_path / "root"
    sibling = tmp_path / "root_evil"
    root.mkdir()
    sibling.mkdir()

    # allowed_root is mandatory.
    with pytest.raises(ValueError, match="allowed_root is required"):
        otio_doc.write_otio(object(), root / "out.otio")

    # Escapes fail closed before creating directories or invoking adapter.
    for bad in (
        root / ".." / "escape.otio",
        sibling / "sub" / "out.otio",
        tmp_path / "abs.otio",
    ):
        with pytest.raises(ValueError):
            otio_doc.write_otio(object(), bad, allowed_root=root)
    assert not (sibling / "sub").exists()
    assert written == []

    # Valid destination inside allowed_root succeeds and returns resolved Path.
    dest = otio_doc.write_otio(object(), "nested/out.otio", allowed_root=root)
    assert dest == (root / "nested" / "out.otio").resolve()
    assert dest.is_file()
    assert written == [str(dest)]

    # Symlink escape fails closed.
    link_dir = root / "link_out"
    try:
        link_dir.symlink_to(sibling, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks not permitted in this environment")
    with pytest.raises(ValueError):
        otio_doc.write_otio(object(), link_dir / "x.otio", allowed_root=root)
    assert not (sibling / "x.otio").exists()
