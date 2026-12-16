"""Check which clips appear in the review inbox.

Supply jobs with different clip states and verify the eligible entries returned
by the API.
"""

from unittest.mock import patch

from app import jobs


def test_eligible_clips(page_client):
    clips = [
        {"id": "ready", "status": "done", "transcript": "Hi"},
        {"status": "done", "rejected": True},
        {"status": "rendering"},
    ]
    with patch.object(
        jobs,
        "list_jobs",
        return_value=[{"id": "job", "creator": "Alice", "clips": clips}],
    ):
        data = page_client.get("/api/inbox").json()
        assert data["failures"] == []
        assert [item["clipId"] for item in data["clips"]] == ["ready"]


def test_saved_failure_messages_are_explained_without_mutating_jobs(page_client):
    failures = [
        {"id": "missing", "error": "[Errno 2] No such file or directory: '[file]'"},
        {"id": "offline", "error": "The channel is not currently live"},
    ]
    stored = [
        {**job, "status": "error", "source": {"name": "Video"}, "clips": []}
        for job in failures
    ]
    with patch.object(jobs, "list_jobs", return_value=stored):
        data = page_client.get("/api/inbox").json()
    assert "upload the original video again" in data["failures"][0]["error"]
    assert "This channel is offline" in data["failures"][1]["error"]
    assert [job["error"] for job in stored] == [job["error"] for job in failures]
