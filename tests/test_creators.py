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


def test_creator_avatar_served_from_profile(page_client):
    from app import auth, creators, ctx

    channel = "https://twitch.tv/example"
    created = page_client.post(
        "/api/creator-profiles", json={"name": "Picture", "channel": channel}
    )
    assert created.status_code == 200
    creator_id = created.json()["id"]

    with ctx.as_user(auth.LOCAL_ID):
        folder = creators.root(creator_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "avatar-twitch.img").write_bytes(b"\x89PNG\r\n\x1a\n")
        creators.set_profiles(
            creator_id,
            {"twitch": {"channel": channel, "name": "Picture", "pic": "image/png"}},
        )

    response = page_client.get(f"/api/creators/{creator_id}/avatar")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")

    assert page_client.get("/api/creators/missing/avatar").status_code == 404


def test_creator_avatar_fetched_on_first_visit(page_client, monkeypatch):
    from app import profiles

    channel = "https://twitch.tv/example"
    created = page_client.post(
        "/api/creator-profiles", json={"name": "Picture", "channel": channel}
    )
    assert created.status_code == 200
    creator_id = created.json()["id"]

    calls: list[str] = []

    def fetch(url: str) -> dict[str, object]:
        calls.append(url)
        return {
            "platform": "Twitch",
            "name": "Picture",
            "followers": "1K followers",
            "pic": (b"\x89PNG\r\n\x1a\n", "image/png"),
        }

    monkeypatch.setattr(profiles, "fetch", fetch)
    response = page_client.get(f"/api/creators/{creator_id}/avatar")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")
    assert calls == [channel]

    again = page_client.get(f"/api/creators/{creator_id}/avatar")
    assert again.status_code == 200
    assert calls == [channel]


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
