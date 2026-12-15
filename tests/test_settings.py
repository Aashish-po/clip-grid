"""Check saved preferences and publishing callbacks.

Read back the pause setting and follow the YouTube redirect to the connected
account page.
"""

from unittest.mock import patch

from app import accounts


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
