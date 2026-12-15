"""Test saving a campaign.

Exercise the campaign API through the page client and check the saved values.
"""


def test_save_campaign(page_client):
    response = page_client.post("/api/campaigns", json={"name": "Fixture"})
    assert response.status_code == 200, response.text
    url = "/api/campaigns/" + response.json()["key"]
    assert page_client.put(url, json={"name": "Changed"}).status_code == 200
    assert page_client.get(url).json()["title"] == "Changed"
