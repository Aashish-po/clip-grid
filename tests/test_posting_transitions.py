"""Posting transitions tests against a throwaway ClipGrid server.

Usage: test_posting_transitions.py <base url>
"""

from __future__ import annotations

import sys
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import accounts, ctx, db, jobs, server


def test_post_without_creator() -> None:
    engine = sa.create_engine(
        "sqlite://",
        poolclass=sa.pool.StaticPool,
        connect_args={"check_same_thread": False},
    )
    db.posts.create(engine)
    account = {"id": "test", "name": "Test", "platform": "instagram", "token": "fake"}
    with (
        TemporaryDirectory() as folder,
        ctx.as_user("test_owner"),
        patch.object(db, "engine", engine),
        patch.object(accounts, "get", return_value=account),
        patch.object(accounts, "settings", return_value={}),
        patch.dict(jobs._jobs),
        closing(TestClient(server.fastapi_app)) as client,
    ):
        for score, state in [(41, "pending_review"), (99, "scheduled")]:
            clip = {
                "id": f"clip{score}",
                "status": "done",
                "version": 1,
                "score": score,
                "title": "Nepal's lake",
            }
            jobs._jobs["test-job"] = {
                "id": "test-job",
                "user": ctx.uid(),
                "creator": None,
                "dir": folder,
                "clips": [clip],
            }
            url = f"/api/jobs/test-job/clips/{clip['id']}/post"
            body = {"accountIds": ["test"], "expectedClipVersion": 1}
            first = client.post(url, json=body)
            assert first.status_code == 202
            assert first.json()["deliveries"][0]["state"] == state
            retry = client.post(url, json=body)
            assert retry.status_code == 200
            assert retry.json()["replayedCount"] == 1
            with engine.connect() as conn:
                row = conn.execute(
                    db.posts.select().where(db.posts.c.clip_id == clip["id"])
                ).one()
            assert row.user_id == ctx.uid() and row.creator_id == ""
            assert row.title == clip["title"]
            posts = clip["posts"]
            assert isinstance(posts, dict)
            assert posts[str(row.id)]["state"] == state


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_posting_transitions.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    test_post_without_creator()
    checks.append(("Standalone clips post once and keep their titles", True))

    with httpx.Client(base_url=base, timeout=60) as user:
        # Test schedule operations (posting transitions)
        response = user.get("/api/schedule")
        checks.append(("Schedule list returns 200", response.status_code == 200))

        # Test jobs listing (posting pipeline)
        response = user.get("/api/jobs")
        checks.append(("Jobs list returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
