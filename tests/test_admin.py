"""Check access to the admin overview.

Compare responses for different roles so the overview stays limited to
administrators.
"""

from app import auth, config


def test_overview_roles(page_client, monkeypatch):
    assert page_client.get("/api/admin/overview").status_code == 200
    monkeypatch.setattr(config, "ACCOUNTS", True)
    member, _ = auth.signup("member@example.test", "Example-password-72")
    page_client.cookies.set(
        auth.COOKIE, auth.start_session(member.id, "127.0.0.1", "fixture")
    )
    assert page_client.get("/admin").status_code == 404
    assert page_client.get("/api/admin/overview").status_code == 404
