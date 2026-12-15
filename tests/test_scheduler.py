"""Check retries after a partially successful scheduling batch.

Preserve the order of results and resubmit only the clip that failed.
"""

from unittest.mock import patch

from fastapi import HTTPException

from app.routers import scheduler


def test_partial_batch_retry(page_client):
    clips = [
        {"jobId": "job", "clipId": str(i), "expectedClipVersion": i} for i in range(3)
    ]
    body = {"clips": clips, "accountIds": ["yt_1"], "scheduledFor": None}
    with patch.object(
        scheduler,
        "_queue_clip",
        side_effect=[([1], None), HTTPException(409, "busy"), ([3], None), ([2], None)],
    ) as queue:
        response = page_client.post("/api/schedule/batch", json=body)
        assert response.json() == {
            "outcomes": [{"items": [1]}, {"error": "busy"}, {"items": [3]}]
        }
        body["clips"] = [clips[1]]
        assert page_client.post("/api/schedule/batch", json=body).json() == {
            "outcomes": [{"items": [2]}]
        }
        assert [call.args[0] for call in queue.call_args_list] == clips + [clips[1]]
    for path in ("/app/scheduler", "/app/autopilot"):
        assert page_client.get(path).status_code == 200
