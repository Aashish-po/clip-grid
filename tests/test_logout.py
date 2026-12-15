"""Exercise sign-out through the browser routes.

Check the logout page and the request that ends the session.
"""

from app import auth


def test_sign_out(page_client, public_page):
    public_page("/logout", shared=False)
    user, _ = auth.signup("logout@example.test", "Example-password-72")
    page_client.cookies.set(
        auth.COOKIE, auth.start_session(user.id, "127.0.0.1", "fixture")
    )
    assert page_client.post("/api/auth/logout").json() == {"ok": True}
    assert page_client.get("/api/jobs").status_code == 401
