"""Tests for interop export (handle clamping, cache isolation, manifest, XML fixups, route)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import config, ctx, render
from app.interop import fcpxml, handles, manifest, otio_doc, path_guard, premiere_xml
from app.publish import handles as publish_handles
from app.routers import interop as interop_router


def test_handle_clamping_boundaries() -> None:
    # Clip at t=0 -> head clamped to 0, tail gets full 30s.
    hw0 = handles.window(0.0, 15.0, source_duration=120.0, handle_s=30.0, max_s=120.0)
    assert (hw0.head, hw0.tail, hw0.ext_start, hw0.ext_end) == (0.0, 30.0, 0.0, 45.0)

    # Clip ending at source end -> tail clamped to 0, head gets full 30s.
    hwe = handles.window(90.0, 120.0, source_duration=120.0, handle_s=30.0, max_s=120.0)
    assert (hwe.head, hwe.tail, hwe.ext_start, hwe.ext_end) == (30.0, 0.0, 60.0, 120.0)

    # 5s clip inside a 20s source with 30s handle -> clamped on both sides.
    hws = handles.window(7.5, 12.5, source_duration=20.0, handle_s=30.0, max_s=120.0)
    assert (hws.head, hws.tail, hws.ext_start, hws.ext_end) == (7.5, 7.5, 0.0, 20.0)

    # Respects hard ceiling max_s.
    hwc = handles.window(
        200.0, 210.0, source_duration=500.0, handle_s=300.0, max_s=120.0
    )
    assert hwc.head == 120.0 and hwc.tail == 120.0

    # Spec-path re-export matches.
    assert publish_handles.window is handles.window


def test_extended_key_distinct_and_base_artifacts_untouched(tmp_path: Path) -> None:
    k1 = handles.extended_key("sha1", 10.0, 20.0, 1, 30.0)
    k2 = handles.extended_key("sha1", 10.0, 20.0, 1, 15.0)
    assert k1.startswith("extended:")
    assert k1 != k2

    # Base clip artifact must remain untouched during extended render.
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    base_file = clips_dir / "c1.mp4"
    base_file.write_bytes(b"BASE_CLIP_BYTES")
    base_hash_before = manifest.sha256_file(base_file)

    src = tmp_path / "source.mp4"
    src.write_bytes(b"SOURCE_BYTES")

    def fake_render(_src_p: Path, out_dir: Path, name: str, **_kwargs: Any) -> Path:
        out = Path(out_dir) / f"{name}.mp4"
        out.write_bytes(b"EXTENDED_BYTES")
        return out

    with patch.object(
        render, "render_extended_clip", side_effect=fake_render
    ) as mock_r:
        first = handles.render_extended(
            src,
            tmp_path,
            "c1",
            {"start": 10.0, "end": 20.0, "source_sha": "sha1"},
            source_duration=100.0,
            handle_s=30.0,
        )
        second = handles.render_extended(
            src,
            tmp_path,
            "c1",
            {"start": 10.0, "end": 20.0, "source_sha": "sha1"},
            source_duration=100.0,
            handle_s=30.0,
        )

    assert not first["reused"]
    assert second["reused"]
    assert mock_r.call_count == 1
    assert manifest.sha256_file(base_file) == base_hash_before
    assert "exports" in str(first["path"])


def test_manifest_and_unshifted_srt(tmp_path: Path) -> None:
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    media = tmp_path / "source.mp4"
    media.write_bytes(b"video-bytes")

    words = [
        {"w": "One", "s": 10.5, "e": 11.0},
        {"w": "two.", "s": 11.1, "e": 11.6},
    ]
    srt = manifest.cut_window_srt(words, 10.0, 40.0, per=3)
    assert "One two" in srt
    assert "00:00:00," in srt  # cut-window relative, NOT shifted by 30s handle

    srt_path = export_dir / "c1.srt"
    srt_path.write_text(srt, encoding="utf-8")

    items = [
        manifest.manifest_item(media, export_dir=export_dir, kind="source"),
        manifest.manifest_item(srt_path, export_dir=export_dir, kind="sidecar"),
    ]
    mpath = manifest.write_manifest(export_dir, timeline_digest="deadbeef", items=items)
    data = json.loads(mpath.read_text(encoding="utf-8"))
    assert data["timeline_digest"] == "deadbeef"
    assert len(data["items"]) == 2
    assert data["items"][0]["sha256"] == manifest.sha256_file(media)
    assert data["items"][0]["relative_path"] == "../source.mp4"
    assert data["items"][1]["kind"] == "sidecar"


def test_clip_fallback_rejects_paths_outside_its_clips_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    job_dir = tmp_path / "users" / "owner" / "jobs" / "job-1"
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True)
    escaped_file = job_dir / "source.mp4"
    escaped_file.write_bytes(b"not the clip")
    valid_file = clips_dir / "c1.mp4"
    valid_file.write_bytes(b"the clip")
    clip_files = ["../source.mp4"]

    symlink = clips_dir / "linked.mp4"
    try:
        symlink.symlink_to(escaped_file)
    except OSError:
        pass
    else:
        clip_files.append(symlink.name)

    job = {"dir": str(job_dir), "duration": 10.0}
    resolved = interop_router._resolve_media_item(
        job,
        {"id": "c1", "file": valid_file.name, "start": 1.0, "end": 2.0},
        clips_dir / "c1" / "exports",
        0.0,
        120.0,
    )
    assert resolved[0] == valid_file.resolve()
    assert resolved[2] == "clip"

    for clip_file in clip_files:
        with pytest.raises(HTTPException) as exc_info:
            interop_router._resolve_media_item(
                job,
                {"id": "c1", "file": clip_file, "start": 1.0, "end": 2.0},
                clips_dir / "c1" / "exports",
                0.0,
                120.0,
            )
        assert exc_info.value.status_code == 404


def test_xml_fixups_well_formed() -> None:
    fcp7 = "<xmeml version='4'><sequence><media><video><track><clipitem><file><pathurl>old.mp4</pathurl></file></clipitem></track></video></media></sequence></xmeml>"
    fixed7 = premiere_xml.apply_premiere_fixups(
        fcp7, media_url="../source.mp4", handles=[{"head": 30.0, "tail": 15.0}]
    )
    assert "../source.mp4" in fixed7
    assert "head=30.000s" in fixed7

    fcpx = '<fcpxml version="1.9"><resources><asset id="r1" src="old.mp4"/></resources></fcpxml>'
    fixedx = fcpxml.apply_fcpxml_fixups(
        fcpx, media_url="../source.mp4", handles=[{"head": 10.0, "tail": 20.0}]
    )
    assert "../source.mp4" in fixedx
    assert "tail=20.000s" in fixedx


def test_export_route_flags_and_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = FastAPI()
    app.include_router(interop_router.router)
    client = TestClient(app)

    job: dict[str, Any] = {
        "id": "job-1",
        "dir": str(tmp_path),
        "clips": [
            {"id": "c1", "file": "c1.mp4", "status": "done", "start": 0.0, "end": 10.0}
        ],
    }

    # FCPXML disabled by default -> 404.
    monkeypatch.setattr(config, "INTEROP_FCPXML", False)
    with (
        ctx.as_user("owner"),
        patch.object(interop_router, "_job_or_404", return_value=job),
    ):
        r_off = client.post(
            "/api/jobs/job-1/clips/c1/export", json={"format": "fcpxml"}
        )
    assert r_off.status_code == 404

    # When OTIO isn't installed in the environment, return 501 cleanly.
    monkeypatch.setattr(config, "INTEROP_OTIO", True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    with (
        ctx.as_user("owner"),
        patch.object(interop_router, "_job_or_404", return_value=job),
        patch.object(
            otio_doc,
            "require_otio",
            side_effect=otio_doc.OtioUnavailableError("missing"),
        ),
    ):
        r_missing = client.post(
            "/api/jobs/job-1/clips/c1/export", json={"format": "otio"}
        )
        assert r_missing.status_code == 501

    # Path traversal rejected on download route.
    with (
        ctx.as_user("owner"),
        patch.object(interop_router, "_job_or_404", return_value=job),
    ):
        r_bad = client.get("/api/jobs/job-1/clips/c1/exports/..%2Fsecret.txt")
        assert r_bad.status_code in (400, 404)


def test_export_premiere_xml_and_fcpxml_adapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeAdapters:
        names: ClassVar[list[str]] = ["otio_json", "fcp_xml", "fcpx_xml"]

        @classmethod
        def available_adapter_names(cls) -> list[str]:
            return list(cls.names)

        @staticmethod
        def write_to_string(_doc: object, adapter_name: str) -> str:
            if adapter_name == "fcp_xml":
                return "<xmeml version='4'><sequence><media><video><track><clipitem><file><pathurl>old.mp4</pathurl></file></clipitem></track></video></media></sequence></xmeml>"
            return '<fcpxml version="1.9"><resources><asset id="r1" src="old.mp4"/></resources></fcpxml>'

    class _FakeOtio:
        adapters = _FakeAdapters

    monkeypatch.setattr(otio_doc, "require_otio", lambda: _FakeOtio)
    p7 = premiere_xml.export_premiere_xml(
        object(),
        tmp_path / "p.xml",
        media_url="../src.mp4",
        handles=[{"head": 30.0, "tail": 10.0}],
    )
    assert "../src.mp4" in p7.read_text(encoding="utf-8")

    px = fcpxml.export_fcpxml(
        object(),
        tmp_path / "p.fcpxml",
        media_url="../src.mp4",
        handles=[{"head": 30.0, "tail": 10.0}],
    )
    assert "../src.mp4" in px.read_text(encoding="utf-8")

    _FakeAdapters.names = ["otio_json"]
    with pytest.raises(premiere_xml.AdapterUnavailableError):
        premiere_xml.export_premiere_xml(object(), tmp_path / "fail.xml")
    with pytest.raises(fcpxml.AdapterUnavailableError):
        fcpxml.export_fcpxml(object(), tmp_path / "fail.fcpxml")


def test_export_route_extended_render_manifest_and_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("opentimelineio")
    app = FastAPI()
    app.include_router(interop_router.router)
    client = TestClient(app)

    src = tmp_path / "source.mp4"
    src.write_bytes(b"SOURCE_VIDEO_DATA")
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    base_clip = clips_dir / "c1.mp4"
    base_clip.write_bytes(b"BASE_CLIP_DATA")
    base_hash = manifest.sha256_file(base_clip)

    (tmp_path / "words.json").write_text(
        json.dumps(
            [
                {"w": "Hello", "s": 10.5, "e": 11.0},
                {"w": "world.", "s": 11.1, "e": 11.5},
            ]
        ),
        encoding="utf-8",
    )
    job: dict[str, Any] = {
        "id": "job-ext",
        "dir": str(tmp_path),
        "source_path": str(src),
        "duration": 120.0,
        "width": 1920,
        "height": 1080,
        "clips": [
            {
                "id": "c1",
                "file": "c1.mp4",
                "status": "done",
                "start": 10.0,
                "end": 20.0,
                "captions": True,
            }
        ],
    }

    def fake_ext_render(_src: Path, out_dir: Path, name: str, **_kwargs: Any) -> Path:
        out = Path(out_dir) / f"{name}.mp4"
        out.write_bytes(b"EXTENDED_RENDER_DATA")
        return out

    job["clips"][0]["start"] = 60.0
    job["clips"][0]["end"] = 70.0
    (tmp_path / "words.json").write_text(
        json.dumps(
            [
                {"w": "Hello", "s": 60.5, "e": 61.0},
                {"w": "world.", "s": 61.1, "e": 61.5},
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(config, "INTEROP_OTIO", True)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    with (
        ctx.as_user("owner"),
        patch.object(interop_router, "_job_or_404", return_value=job),
        patch.object(
            render, "render_extended_clip", side_effect=fake_ext_render
        ) as mock_ext,
    ):
        resp = client.post(
            "/api/jobs/job-ext/clips/c1/export",
            json={"format": "otio", "handle_s": 30.0, "use_extended_render": True},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["mediaKind"] == "extended"
        assert data["subtitle"] == "c1.srt"
        assert mock_ext.call_count == 1
        # Verify base clip untouched.
        assert manifest.sha256_file(base_clip) == base_hash

        # Verify manifest contains extended video + sidecar SRT with valid hashes.
        m_resp = client.get(data["manifestUrl"])
        assert m_resp.status_code == 200
        m_json = m_resp.json()
        assert isinstance(m_json, dict)
        raw_items = m_json.get("items")
        assert isinstance(raw_items, list)
        items: list[dict[str, Any]] = [
            item for item in raw_items if isinstance(item, dict)
        ]
        assert len(items) == len(raw_items)
        assert {item["kind"] for item in items} == {"extended", "sidecar"}
        for item in items:
            assert item["sha256"] == manifest.sha256_file(Path(str(item["path"])))

        # Verify real OTIO document selects rebased cut (30-40s) inside 70s extended file.
        otio_resp = client.get(data["url"])
        assert otio_resp.status_code == 200
        otio_data = otio_resp.json()
        vclip = otio_data["tracks"]["children"][0]["children"][0]
        src_range = vclip["source_range"]
        avail_range = vclip["media_references"]["DEFAULT_MEDIA"]["available_range"]
        rate = float(src_range["start_time"]["rate"])
        assert src_range["start_time"]["value"] / rate == pytest.approx(30.0, abs=0.1)
        assert src_range["duration"]["value"] / rate == pytest.approx(10.0, abs=0.1)
        assert avail_range["duration"]["value"] / rate == pytest.approx(70.0, abs=0.1)

        srt_resp = client.get(data["subtitleUrl"])
        assert srt_resp.status_code == 200
        assert "00:00:00," in srt_resp.text


def test_render_extended_clip_uses_layout_filter_when_src_dims_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[list[str]] = []

    class _Proc:
        returncode = 0
        stderr = ""

    def fake_run(cmd: list[str], **_kwargs: Any) -> _Proc:
        captured.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"MP4")
        return _Proc()

    src = tmp_path / "src.mp4"
    src.write_bytes(b"SRC")
    monkeypatch.setattr(subprocess, "run", fake_run)
    out = render.render_extended_clip(
        src,
        tmp_path / "exports",
        "ext_test",
        start=5.0,
        end=25.0,
        layout="crop",
        src_w=1920,
        src_h=1080,
    )
    assert out.is_file()
    assert "-filter_complex" in captured[0]
    assert "-map" in captured[0]


def test_resolve_within_blocks_escapes(tmp_path: Path) -> None:
    root = tmp_path / "app"
    sibling = tmp_path / "app_evil"
    root.mkdir()
    sibling.mkdir()

    ok = path_guard.resolve_within(root, Path("exports/media_manifest.json"))
    assert ok == (root / "exports" / "media_manifest.json").resolve()

    # Traversal via ../
    with pytest.raises(ValueError):
        path_guard.resolve_within(root, Path("../outside.json"))

    # Sibling-prefix bypass (/app vs /app_evil)
    with pytest.raises(ValueError):
        path_guard.resolve_within(root, Path("../app_evil/manifest.json"))
    with pytest.raises(ValueError):
        path_guard.resolve_within(root, sibling / "manifest.json")

    # Absolute path outside root
    with pytest.raises(ValueError):
        path_guard.resolve_within(root, tmp_path / "abs.json")

    # Symlinked directory escaping root (skip if OS disallows symlinks)
    escape_link = root / "link_out"
    try:
        escape_link.symlink_to(sibling, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks not permitted in this environment")
    with pytest.raises(ValueError):
        path_guard.resolve_within(root, Path("link_out/manifest.json"))


def test_write_manifest_containment_and_cleanup(tmp_path: Path) -> None:
    root = tmp_path / "root"
    export_dir = root / "exports"
    sibling = tmp_path / "root_evil"
    root.mkdir()
    sibling.mkdir()

    # Rejects escapes before creating export_dir
    for bad_name in ("../escape.json", "../other/escape.json", str(sibling / "x.json")):
        with pytest.raises(ValueError):
            manifest.write_manifest(
                export_dir,
                timeline_digest="abc",
                items=[],
                filename=bad_name,
                allowed_root=root,
            )
    assert not export_dir.exists()

    # Also enforces export_dir containment when allowed_root is None
    with pytest.raises(ValueError):
        manifest.write_manifest(
            export_dir,
            timeline_digest="abc",
            items=[],
            filename="../escape.json",
        )
    assert not export_dir.exists()

    # Rejects export_dir outside allowed_root without creating it
    with pytest.raises(ValueError):
        manifest.write_manifest(
            sibling / "exports",
            timeline_digest="abc",
            items=[],
            allowed_root=root,
        )
    assert not (sibling / "exports").exists()

    # Successful atomic write leaves no leftover .tmp files
    dest = manifest.write_manifest(
        export_dir,
        timeline_digest="abc123",
        items=[],
        allowed_root=root,
    )
    assert dest == (export_dir / "media_manifest.json").resolve()
    assert json.loads(dest.read_text(encoding="utf-8"))["timeline_digest"] == "abc123"
    assert list(export_dir.glob("*.tmp")) == []

    # Failed replace cleans up temp file
    with (
        patch("app.interop.manifest.os.replace", side_effect=OSError("boom")),
        pytest.raises(OSError, match="boom"),
    ):
        manifest.write_manifest(
            export_dir,
            timeline_digest="fail",
            items=[],
            allowed_root=root,
        )
    assert list(export_dir.glob("*.tmp")) == []
    assert json.loads(dest.read_text(encoding="utf-8"))["timeline_digest"] == "abc123"


def test_write_manifest_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    export_dir = root / "exports"
    outside = tmp_path / "outside"
    export_dir.mkdir(parents=True)
    outside.mkdir()

    link_dir = export_dir / "sub"
    try:
        link_dir.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks not permitted in this environment")

    with pytest.raises(ValueError):
        manifest.write_manifest(
            export_dir,
            timeline_digest="abc",
            items=[],
            filename="sub/manifest.json",
            allowed_root=root,
        )
    assert not (outside / "manifest.json").exists()
