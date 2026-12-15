"""Exercise creator profiles and clipping actions.

Mock media and live services so the routes can run without an external stream.
"""

from unittest.mock import patch

from app import jobs, live, media
from app.live_manifest import _detect_platform


def test_live_platform_domains():
    assert _detect_platform("https://www.youtube.com/watch") == "youtube"
    assert _detect_platform("https://youtu.be/example") == "youtube"
    assert _detect_platform("https://Twitch.tv/example") == "twitch"
    assert _detect_platform("https://kick.com/example") == "kick"
    assert _detect_platform("https://kick.com.example.org/live") == "hls"
    assert _detect_platform("https://otheryoutube.com/live") == "hls"


def test_creator_families_and_live_actions(page_client):
    client = page_client
    channel = "https://twitch.tv/example"
    response = client.post(
        "/api/creators",
        json={"name": "Fixture", "platform": "twitch", "channel_url": channel},
    )
    assert response.status_code == 201
    creator = response.json()
    assert client.get("/api/creators").json() == [creator]
    (profile,) = client.get("/api/creator-profiles").json()
    assert profile["name"] == creator["name"]
    with (
        patch.object(jobs, "create", return_value={"id": "queued"}) as queue,
        patch.object(live, "start_session", return_value={"id": "started"}) as start,
        patch.object(media, "info", return_value={"url": "fixture.m3u8"}),
    ):
        assert client.post("/api/creators/text/clip-live", json={}).status_code == 422
        queue.assert_not_called()
        result = client.post(f"/api/creators/{creator['id']}/clip-live", json={})
        assert result.json()["job_id"] == "queued"
        start.assert_not_called()
        result = client.post(f"/api/creators/{profile['id']}/live/start", json={})
        assert result.json() == {"jobId": "started", "streamId": "started"}
        queue.assert_called_once()
        start.assert_called_once()
