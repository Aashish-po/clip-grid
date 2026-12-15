"""Test channel search through the Discover API.

Substitute search results locally so the test can check the response without
contacting a provider.
"""

from unittest.mock import patch

from app import discover


def test_search(page_client):
    data = {"streams": [{"name": "Fixture"}], "q": "test"}
    with patch.object(
        discover, "search", side_effect=[data, discover.Unavailable("Offline")]
    ) as lookup:
        assert page_client.get("/api/discover/search?q=test").json() == data
        lookup.assert_called_once_with("test")
        assert page_client.get("/api/discover/search?q=test").status_code == 503
