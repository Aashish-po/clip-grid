"""Check the scope of frontend routing.

Compare workspace paths with requests that should fall outside the application
fallback.
"""


def test_spa_scope(page_client):
    assert page_client.get("/app/unknown").content == page_client.get("/app").content
    for path in ["/unknown", "/api/missing"]:
        response = page_client.get(path)
        assert response.status_code == 404
        assert response.json()["detail"] == "Not Found"
