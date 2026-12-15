"""Follow a password reset link through the API.

Capture the outgoing message and extract its token to exercise the reset flow.
"""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app import auth, mailer


def test_reset_link(page_client, public_page):
    public_page("/reset")
    user, _ = auth.signup("reset@example.test", "Example-password-72")
    with patch.object(mailer, "send") as send:
        assert page_client.post(
            "/api/auth/forgot", json={"email": user.email}
        ).json() == {"ok": True}
        token = parse_qs(urlsplit(send.call_args.args[5]).query)["t"][0]
    result = page_client.post(
        "/api/auth/reset", json={"token": token, "password": "Another-password-91"}
    )
    assert result.json()["user"]["id"] == user.id
