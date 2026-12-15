"""Exercise signup and email verification.

Use the public page fixture and mocked account operations to check the
verification flow.
"""

from unittest.mock import patch

from app import auth


def test_verification(page_client, public_page):
    public_page("/signup")
    with (
        patch.object(auth, "is_verified", return_value=False),
        patch.object(auth, "send_verify") as send,
    ):
        response = page_client.post(
            "/api/auth/signup",
            json={"email": "signup@example.test", "password": "Example-password-72"},
        )
        assert response.json()["user"]["verified"] is False
        send.assert_called_once()
