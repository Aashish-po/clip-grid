"""Run the clipping pipeline on a local video fixture.

Use predictable transcript and clip selections to exercise processing offline.

Run with `python tests/test_pipeline_smoke.py`.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import httpx

# Ensure project root is in path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Isolate data dir BEFORE importing app (config reads CLIPGRID_DATA at import time)
_TMP = tempfile.mkdtemp(prefix="smoke-")
os.environ["CLIPGRID_DATA"] = _TMP
_DB_PATH = (Path(_TMP) / "clipgrid.db").as_posix()
os.environ["DATABASE_URL"] = f"sqlite:///{_DB_PATH}"
atexit.register(lambda: shutil.rmtree(_TMP, ignore_errors=True))

import importlib

# Import app modules after path setup
from app import config as _cfg

importlib.reload(_cfg)
from app import db, jobs, templates

assert str(_cfg.DATA_DIR).startswith(_TMP), (
    f"smoke test leaking into real data dir: {_cfg.DATA_DIR}"
)

FIXTURE = Path(
    os.environ.get("SMOKE_FIXTURE_PATH", ROOT / "tests" / "fixtures" / "10s.mp4")
)
BASE_URL = os.environ.get("SMOKE_BASE_URL", "http://127.0.0.1:8090")


def probe_dimensions(path: Path) -> tuple[int, int]:
    """Get video width and height using ffprobe."""
    import subprocess

    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr}")
    w, h = map(int, result.stdout.strip().split(","))
    return w, h


def upload_video(base_url: str, video_path: Path, options: dict[str, Any]) -> str:
    """Upload a video and return job ID."""
    with open(video_path, "rb") as f:
        files = {"file": (video_path.name, f, "video/mp4")}
        data = {"options": json.dumps(options)}
        r = httpx.post(f"{base_url}/api/upload", files=files, data=data, timeout=60)
        r.raise_for_status()
        return str(r.json()["id"])


def wait_for_job(base_url: str, job_id: str, timeout: int = 300) -> dict[str, Any]:
    """Poll job until done or error."""
    start = time.time()
    while time.time() - start < timeout:
        r = httpx.get(f"{base_url}/api/jobs/{job_id}", timeout=30)
        r.raise_for_status()
        job = r.json()
        status = job.get("status")
        if status in ("done", "error"):
            return cast("dict[str, Any]", job)
        time.sleep(2)
    raise TimeoutError(f"Job {job_id} did not complete within {timeout}s")


def run_pipeline_with_stubs(job_dir: Path) -> dict[str, Any]:
    """Run the pipeline directly with transcribe and brain stubbed."""
    # Copy fixture to job dir as source
    source_path = job_dir / "source.mp4"
    shutil.copy2(FIXTURE, source_path)

    # Create job dict
    job: dict[str, Any] = {
        "id": "smoke-test",
        "dir": str(job_dir),
        "title": "Smoke test video",
        "uploader": "",
        "options": {
            "max_clips": 3,
            "min_len": 3,
            "max_len": 8,
            "style": "bounce",
            "layout": "vertical",
            "quality": 720,
            "range_start": None,
            "range_end": None,
            "captions": True,
            "template": "bounce",
            "look": templates.DEFAULT_LOOK,
            "hook_text": "",
            "description_text": "",
            "lang": "en",
        },
        "source": {"type": "file", "path": str(source_path), "name": "10s.mp4"},
        "creator": None,
        "user": "u_local",
        "status": "running",
        "stage": "Getting the audio",
        "progress": 0.0,
        "clips": [],
        "error": None,
        "ai": {"tokens": 0, "note": "", "used": False},
        "done_blocks": 0,
    }

    # Stub transcribe to return simple words
    def mock_transcribe(
        audio: Any, progress_cb: Any = None, lang: str = "en"
    ) -> list[dict[str, Any]]:
        return [
            {"w": "hello", "s": 0.0, "e": 0.5},
            {"w": "world", "s": 0.5, "e": 1.0},
            {"w": "test", "s": 1.0, "e": 1.5},
            {"w": "clip", "s": 1.5, "e": 2.0},
            {"w": "smoke", "s": 2.0, "e": 2.5},
            {"w": "pipeline", "s": 2.5, "e": 3.0},
            {"w": "works", "s": 3.0, "e": 3.5},
            {"w": "now", "s": 3.5, "e": 4.0},
        ]

    # Stub brain.find_clips to return multiple clips based on quota
    def mock_find_clips(
        words: list[dict[str, Any]],
        loudness: float,
        duration: float,
        title: str,
        uploader: str,
        quota: int,
        min_len: int,
        max_len: int,
        add_note: str,
        game: str = "",
        audio_events: Any = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        clips = []
        for i in range(min(quota, 3)):
            start = 0.5 + i * 1.0
            end = start + 2.0
            clips.append(
                {
                    "start": start,
                    "end": end,
                    "title": f"Test clip {i + 1}",
                    "hook": f"hook text {i + 1}",
                    "description": f"desc {i + 1}",
                }
            )
        return clips, {"tokens": 0, "model": "test", "note": ""}

    with (
        patch("app.transcribe.transcribe", side_effect=mock_transcribe),
        patch("app.brain.find_clips", side_effect=mock_find_clips),
        patch("app.fetch_model.ensure", return_value=None),
    ):
        jobs._run_job(job)

    return job


def main() -> int:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("SKIP: ffmpeg/ffprobe not installed")
        return 0
    if not FIXTURE.exists():
        print(f"Fixture not found: {FIXTURE}")
        return 2

    print(f"Using fixture: {FIXTURE}")

    with tempfile.TemporaryDirectory(prefix="smoke-") as tmpdir:
        job_dir = Path(tmpdir)
        (job_dir / "clips").mkdir()

        url = db.engine.url
        if url.drivername != "sqlite" or url.database != _DB_PATH:
            raise RuntimeError("Smoke test database is outside the temporary directory")

        try:
            db.init()
            job = run_pipeline_with_stubs(job_dir)
            print(f"Job status: {job.get('status')}, stage: {job.get('stage')}")

            if job.get("status") == "error":
                print(f"Job failed: {job.get('error')}")
                return 1

            clips = job.get("clips", [])
            if not clips:
                print("FAIL: No clips produced")
                return 1

            print(f"Clips produced: {len(clips)}")
            for clip in clips:
                clip_id = clip["id"]
                clip_dir = job_dir / "clips"
                clip_files = list(clip_dir.glob(f"{clip_id}.mp4"))
                if not clip_files:
                    print(f"Clip file not found for {clip_id}")
                    return 1
                clip_path = clip_files[0]
                w, h = probe_dimensions(clip_path)
                print(f"  {clip_id}: {w}x{h}")
                if (w, h) != (1080, 1920):
                    print(f"  FAIL: Expected 1080x1920, got {w}x{h}")
                    return 1

            print("SUCCESS: All clips are vertical (1080x1920)")
            return 0

        except Exception as e:  # noqa: BLE001 - test runner cleanup
            import traceback

            traceback.print_exc()
            print(f"Test failed: {e}")
            return 1
        finally:
            db.engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
