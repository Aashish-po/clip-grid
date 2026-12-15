"""Exercise sign-in through the browser routes.

Use the public page fixture and mocked authentication to check the login flow.
"""

from unittest.mock import patch

from app import auth


def test_sign_in(page_client, public_page):
    public_page("/login")
    data = {"email": "login@example.test", "password": "Example-password-72"}
    user, _ = auth.signup(**data)
    assert (
        page_client.post("/api/auth/login", json=data).json()["user"]["id"] == user.id
    )
    with patch.object(
        auth, "github_finish", return_value=(user, False, "/app")
    ) as finish:
        response = page_client.get("/auth/github/callback?code=fixture&state=test")
        assert response.headers["location"] == "/app"
        finish.assert_called_once_with("fixture", "test")
