"""Test channel search through the Discover API.

Substitute search results locally so the test can check the response without
contacting a provider.
"""

from unittest.mock import patch

from app import cache, discover


def test_search(page_client):
    data = {"streams": [{"name": "Fixture"}], "q": "test"}
    with patch.object(
        discover, "search", side_effect=[data, discover.Unavailable("Offline")]
    ) as lookup:
        assert page_client.get("/api/discover/search?q=test").json() == data
        lookup.assert_called_once_with("test")
        assert page_client.get("/api/discover/search?q=test").status_code == 503


def test_top_live_includes_tiktok_rows():
    """TikTok rows join the live page; Twitch and YouTube being quiet does not drop them."""
    row = {
        "key": "tiktok:1",
        "name": "TT",
        "platform": "tiktok",
        "game": "Just Chatting",
    }
    down = discover.Unavailable("down")
    cache.forget()
    with (
        patch.object(discover, "_twitch_rows", side_effect=down),
        patch.object(discover, "_youtube_rows", side_effect=down),
        patch.object(discover, "_tiktok_rows", return_value=[row]) as tiktok,
        patch.object(discover, "_kick_rows", return_value=[]),
    ):
        page = discover.top_live("en", "all")
    tiktok.assert_called_once_with("en", False)
    assert row in page["streams"]
    assert discover.TWITCH_DOWN in page["notes"]
    assert discover.YOUTUBE_DOWN in page["notes"]
    assert discover.TIKTOK_DOWN not in page["notes"]


def test_top_live_all_platforms_down():
    down = discover.Unavailable("down")
    cache.forget()
    with (
        patch.object(discover, "_twitch_rows", side_effect=down),
        patch.object(discover, "_youtube_rows", side_effect=down),
        patch.object(discover, "_tiktok_rows", side_effect=down),
        patch.object(discover, "_kick_rows", return_value=[]),
    ):
        try:
            discover.top_live()
        except discover.Unavailable as error:
            assert str(error) == discover.ALL_DOWN
        else:
            raise AssertionError("expected Unavailable")
