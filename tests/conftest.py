"""Provide isolated clients for page tests.

Use a temporary database and storage paths to exercise the registered routes
through Gate without starting workers.
"""

from contextlib import closing

import pytest


@pytest.fixture
def page_client(tmp_path, monkeypatch):
    """Exercise Gate and the registered routes without starting external workers."""
    import sqlalchemy as sa
    from fastapi.testclient import TestClient

    from app import auth, config, db, jobs, server
    from app import creators as creator_store
    from app.routers import creators

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(creators, "engine", engine)
    monkeypatch.setattr(auth, "_local", None)
    monkeypatch.setattr(jobs, "_by_user", {})
    monkeypatch.setattr(creator_store, "_mem", {})
    for key, path in [
        ("DATA_DIR", tmp_path),
        ("USERS_DIR", tmp_path / "users"),
        ("TMP_DIR", tmp_path / "tmp"),
    ]:
        path.mkdir(exist_ok=True)
        monkeypatch.setattr(config, key, path)
    monkeypatch.setattr(config, "ACCOUNTS", False)
    db.init()
    origin = "http://127.0.0.1"
    try:
        with closing(
            TestClient(
                server.app,
                base_url=origin,
                headers={"Origin": origin},
                follow_redirects=False,
            )
        ) as client:
            yield client
    finally:
        engine.dispose()


@pytest.fixture
def public_page(page_client, monkeypatch):
    from app import config

    def check(path, shared=True):
        local = page_client.get(path)
        assert local.status_code == 303 and local.headers["location"] == "/app"
        monkeypatch.setattr(config, "ACCOUNTS", True)
        response = page_client.get(path)
        assert (
            response.status_code == 200
            and "text/html" in response.headers["content-type"]
        )
        assert (
            response.headers["cache-control"]
            == ("public" if shared else "private") + ", no-cache"
        )
        cached = page_client.get(
            path, headers={"If-None-Match": response.headers["etag"]}
        )
        assert cached.status_code == 304

    return check
