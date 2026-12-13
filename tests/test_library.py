from contextlib import closing

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app import ctx, jobs, server


def test_library_is_scoped_to_current_user(monkeypatch: MonkeyPatch) -> None:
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
    monkeypatch.setattr(jobs, "_by_user", {"owner-one": {"job-one": job}})

    with closing(TestClient(server.fastapi_app)) as client:
        with ctx.as_user("owner-two"):
            assert client.get("/api/library").json() == {
                "clips": [],
                "unaddressableCount": 0,
            }
        with ctx.as_user("owner-one"):
            response = client.get("/api/library")
            assert response.status_code == 200
            result = response.json()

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
    assert "src" not in item["clip"]
    assert "user" not in item
