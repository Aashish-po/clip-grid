"""Editing the master transcript marks overlapping clips and previews captions without a render."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app import auth, jobs


def test_edit_marks_overlapping_clips_and_previews_without_render(
    page_client: TestClient, monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    d = tmp_path / "job-0001"
    d.mkdir()
    (d / "words.json").write_text(
        json.dumps(
            [
                {"w": "hello", "s": 0.0, "e": 0.5},
                {"w": "clipgrid", "s": 1.0, "e": 1.5},
                {"w": "world", "s": 30.0, "e": 30.5},
            ]
        ),
        encoding="utf-8",
    )
    near = {"id": "clip-near", "start": 0, "end": 10, "status": "done"}
    far = {"id": "clip-far", "start": 25, "end": 40, "status": "done"}
    job = {
        "id": "job-0001",
        "created": 1,
        "user": auth.local_user().id,
        "creator": "Creator",
        "title": "Source",
        "duration": 60,
        "status": "done",
        "dir": str(d),
        "source": {},
        "clips": [near, far],
    }
    owner = auth.local_user()
    monkeypatch.setattr(jobs, "_jobs", {"job-0001": job})
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-0001": job}})

    r = page_client.patch(
        "/api/jobs/job-0001/transcript",
        json={"edits": [{"s": 1.0, "w": "ClipGrid"}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["clips"] == ["clip-near"]
    assert near["captions_dirty"] is True
    assert "captions_dirty" not in far
    assert (
        json.loads((d / "words.json").read_text(encoding="utf-8"))[1]["w"] == "ClipGrid"
    )

    cap = page_client.get("/api/jobs/job-0001/clips/clip-near/captions").json()
    assert cap["words"][1] == {"w": "ClipGrid", "s": 1.0, "e": 1.5}
    assert cap["dirty"] is True

    r = page_client.patch(
        "/api/jobs/job-0001/transcript", json={"find": "world", "replace": "earth"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["clips"] == ["clip-far"]
