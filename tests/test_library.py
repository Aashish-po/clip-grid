"""Verify that the library belongs to the current user.

Check the clips returned by the API against the jobs available in that user
context.
"""

from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app import auth, config, jobs


def test_library_is_scoped_to_current_user(
    page_client: TestClient, monkeypatch: MonkeyPatch
) -> None:
    job = {
        "id": "job-one",
        "created": 1,
        "user": "owner-one",
        "creator": "Creator",
        "title": "Source video",
        "duration": 90,
        "status": "done",
        "source": {
            "type": "url",
            "url": "https://example.com/video",
            "path": "private/source.mp4",
        },
        "ai": {},
        "clips": [
            {
                "id": "clip-one",
                "start": 5,
                "end": 25,
                "version": None,
                "score": None,
                "hook": "Big moment",
                "src": "private/render.mp4",
                "status": "done",
            },
            {"start": 30, "end": 45},
        ],
    }
    owner = auth.local_user()
    job["user"] = owner.id
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-one": job}})
    response = page_client.get("/api/library")
    assert response.status_code == 200
    result = response.json()
    monkeypatch.setattr(config, "ACCOUNTS", True)
    other, _ = auth.signup("viewer@example.test", "Example-password-72")
    page_client.cookies.set(auth.COOKIE, auth.start_session(other.id))
    assert page_client.get("/api/library").json() == {
        "clips": [],
        "unaddressableCount": 0,
    }

    assert result["unaddressableCount"] == 1
    assert len(result["clips"]) == 1
    item = result["clips"][0]
    assert item["jobId"] == "job-one"
    assert item["clipId"] == "clip-one"
    assert item["clipVersion"] == 0
    assert item["score"] == 0
    assert item["title"] == "Big moment"
    assert item["creator"] == "Creator"
    assert item["duration"] == 20
    assert item["sourceUrl"] == "https://example.com/video"
    assert item["sourceKind"] == "other"
    assert "src" not in item["clip"]
    assert "user" not in item


def test_library_hides_rejected_clips_and_disables_caching(
    page_client: TestClient, monkeypatch: MonkeyPatch
) -> None:
    owner = auth.local_user()
    job = {
        "id": "job-one",
        "created": 1,
        "user": owner.id,
        "status": "done",
        "source": {},
        "clips": [
            {"id": "kept", "start": 0, "end": 10, "status": "done"},
            {
                "id": "rejected",
                "start": 0,
                "end": 10,
                "status": "done",
                "rejected": True,
            },
            {"start": 0, "end": 10, "status": "done", "rejected": True},
        ],
    }
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-one": job}})
    response = page_client.get("/api/library")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    assert [item["clipId"] for item in result["clips"]] == ["kept"]
    assert result["unaddressableCount"] == 0


def test_deleting_from_library_removes_clip_and_its_files(
    page_client: TestClient, monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    job_dir = tmp_path / "job-0001"
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True)
    files = {
        "clip-one.mp4": b"video",
        "clip-one.jpg": b"cover",
        "clip-one.ass": b"captions",
        "clip-one.json": b"{}",
        "clip-one.src.mp4": b"source",
    }
    for name, data in files.items():
        (clips_dir / name).write_bytes(data)
    (clips_dir / "clip-two.mp4").write_bytes(b"keep")
    (job_dir / "source.mp4").write_bytes(b"source video")
    clip = {
        "id": "clip-one",
        "start": 0,
        "end": 10,
        "status": "done",
        "file": "clip-one.mp4",
        "cover": "clip-one.jpg",
        "src": str(clips_dir / "clip-one.src.mp4"),
    }
    kept = {
        "id": "clip-two",
        "start": 10,
        "end": 20,
        "status": "done",
        "file": "clip-two.mp4",
    }
    job = {
        "id": "job-0001",
        "created": 1,
        "user": auth.local_user().id,
        "dir": str(job_dir),
        "status": "done",
        "source": {},
        "clips": [clip, kept],
    }
    owner = auth.local_user()
    monkeypatch.setattr(jobs, "_jobs", {"job-0001": job})
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-0001": job}})

    response = page_client.delete("/api/library/job-0001/clip-one")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "jobId": "job-0001",
        "clipId": "clip-one",
        "deleted": True,
    }
    assert [item["id"] for item in jobs._jobs["job-0001"]["clips"]] == ["clip-two"]
    for name in files:
        assert not (clips_dir / name).exists()
    assert (clips_dir / "clip-two.mp4").exists()
    assert (job_dir / "source.mp4").exists()
    assert [
        item["clipId"] for item in page_client.get("/api/library").json()["clips"]
    ] == ["clip-two"]


def test_shared_reject_keeps_soft_rejection_for_inbox_and_scheduler(
    page_client: TestClient, monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    job_dir = tmp_path / "job-0002"
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True)
    (clips_dir / "clip-one.mp4").write_bytes(b"video")
    clip = {
        "id": "clip-one",
        "start": 0,
        "end": 10,
        "status": "done",
        "file": "clip-one.mp4",
    }
    job = {
        "id": "job-0002",
        "created": 1,
        "user": auth.local_user().id,
        "dir": str(job_dir),
        "status": "done",
        "source": {},
        "clips": [clip],
    }
    owner = auth.local_user()
    monkeypatch.setattr(jobs, "_jobs", {"job-0002": job})
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-0002": job}})

    response = page_client.post("/api/jobs/job-0002/clips/clip-one/reject")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "jobId": "job-0002",
        "clipId": "clip-one",
        "rejected": True,
    }
    kept = jobs._jobs["job-0002"]["clips"][0]
    assert kept["rejected"] is True
    assert (clips_dir / "clip-one.mp4").exists()
    assert page_client.get("/api/library").json()["clips"] == []
    assert page_client.get("/api/inbox").json()["clips"] == []


def test_library_delete_respects_active_delivery_guard(
    page_client: TestClient, monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    job_dir = tmp_path / "job-0003"
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True)
    (clips_dir / "clip-one.mp4").write_bytes(b"video")
    clip = {
        "id": "clip-one",
        "start": 0,
        "end": 10,
        "status": "done",
        "file": "clip-one.mp4",
    }
    job = {
        "id": "job-0003",
        "created": 1,
        "user": auth.local_user().id,
        "dir": str(job_dir),
        "status": "done",
        "source": {},
        "clips": [clip],
    }
    owner = auth.local_user()
    monkeypatch.setattr(jobs, "_jobs", {"job-0003": job})
    monkeypatch.setattr(jobs, "_by_user", {owner.id: {"job-0003": job}})
    from app.routers import library as library_router

    monkeypatch.setattr(
        library_router.posting, "cancel_clip_deliveries", lambda *_: False
    )

    response = page_client.delete("/api/library/job-0003/clip-one")
    assert response.status_code == 409
    assert response.json()["code"] == "DELIVERY_ALREADY_QUEUED"
    assert jobs._jobs["job-0003"]["clips"] == [clip]
    assert (clips_dir / "clip-one.mp4").exists()


def test_source_kind_groups_every_platform() -> None:
    def kind(url: str, live: bool = False) -> str:
        return jobs.source_kind(
            {
                "source": {"type": "live" if live else "url", "url": url},
                "kind": "live" if live else "video",
            }
        )

    assert kind("https://youtu.be/abc") == "youtube_video"
    assert kind("https://www.youtube.com/live/abc") == "youtube_live"
    assert kind("https://www.twitch.tv/channel", live=True) == "twitch_live"
    assert kind("https://www.tiktok.com/@user/live", live=True) == "tiktok_live"
    assert kind("https://www.tiktok.com/@user/video/123") == "tiktok_video"
    assert kind("https://www.instagram.com/reel/abc") == "instagram_video"
    assert kind("https://x.com/user/status/1") == "x_video"
    assert kind("https://rumble.com/vabc") == "rumble_video"
    assert jobs.source_kind({"source": {"type": "file", "path": "x"}}) == "upload"
