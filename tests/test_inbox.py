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
