"""Check saved preferences and publishing callbacks.

Read back the pause setting and follow the YouTube redirect to the connected
account page.
"""

from unittest.mock import patch

import httpx

from app import accounts


def test_telegram_test_notification(page_client):
    body = {"telegram_chat": "123"}
    with patch.object(
        httpx.AsyncClient, "post", return_value=httpx.Response(200)
    ) as post:
        for token in ("invalid", "0" * 10000, ":abc", "123:", "123:a:b", "123:\u00e9"):
            body["telegram_token"] = token
            invalid = page_client.post("/api/webhooks/test", json=body)
            assert invalid.status_code == 400
        post.assert_not_awaited()
        body["telegram_token"] = "123:fixture_A-B"
        result = page_client.post("/api/webhooks/test", json=body)
        assert result.status_code == 200
        post.assert_awaited_once()
        assert str(post.call_args.args[0]) == (
            "https://api.telegram.org/bot123:fixture_A-B/sendMessage"
        )


def test_saved_preferences_and_callback(page_client):
    assert page_client.put("/api/settings", json={"paused": True}).status_code == 200
    assert page_client.get("/api/settings").json()["paused"] is True
    with patch.object(
        accounts, "connect_finish", return_value={"name": "Studio"}
    ) as finish:
        response = page_client.get("/oauth/youtube/callback?code=test&state=fixture")
        finish.assert_called_once_with("youtube", "test", "fixture")
        assert (
            response.headers["location"]
            == "/app/settings/apps?connected=youtube&name=Studio"
        )
        assert page_client.get(response.headers["location"]).status_code == 200
