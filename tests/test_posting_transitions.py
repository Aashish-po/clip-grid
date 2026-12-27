"""Check how manual posts move through the queue.

Cover clips without creators, batch submissions, destination selection and
dispatch ordering per account.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from threading import Event, Thread
from typing import Any
from unittest import TestCase
from unittest.mock import patch

import httpx
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import accounts, creators, ctx, db, jobs, posting, server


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
            delivery = f"/api/schedule/{row.id}"
            if state == "pending_review":
                blocked = client.post(f"{delivery}/approve", json={})
                assert blocked.json()["code"] == "LOW_SCORE_CONFIRMATION_REQUIRED"
                approved = client.post(
                    f"{delivery}/approve", json={"allowBelowMinimum": True}
                )
                assert approved.json()["state"] == "scheduled"
            else:
                future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
                moved = client.patch(delivery, json={"scheduledFor": future})
                assert datetime.fromisoformat(
                    moved.json()["scheduledFor"]
                ) == datetime.fromisoformat(future)
                replay = client.post(
                    "/api/schedule",
                    json={
                        **body,
                        "jobId": "test-job",
                        "clipId": clip["id"],
                        "scheduledFor": future,
                    },
                )
                assert replay.json()["items"][0]["replayed"]
            deleted = client.delete(delivery)
            assert deleted.status_code == 204
            repeated = client.delete(delivery)
            assert repeated.status_code == 204


def test_manual_batch() -> None:
    engine = sa.create_engine("sqlite://")
    db.posts.create(engine)
    account = {
        "id": "test",
        "name": "Test",
        "platform": "youtube",
        "access_token": "fake",
        "refresh_token": "fake",
    }
    clips = [
        {"id": str(i), "status": "done", "score": 99, "file": "test.mp4"}
        for i in range(5)
    ]
    job = {"id": "batch", "dir": ".", "clips": clips}
    with (
        ctx.as_user("batch-owner"),
        patch.object(db, "engine", engine),
        patch.object(accounts, "get", return_value=account),
        patch.object(accounts, "settings", return_value={"paused": False}),
        patch.object(accounts, "youtube_upload", return_value=("fake", "")) as upload,
        patch.object(
            creators, "get", return_value=dict(creators.DEFAULTS, daily_cap=2)
        ),
        patch.object(creators, "log"),
        patch.object(jobs, "get", return_value=job),
        patch.object(jobs, "save"),
    ):
        for clip in clips[:2]:
            result = posting.enqueue_with_results(job, clip, ["test"], now=True)[0]
            assert result["state"] == posting.SCHEDULED
            posting._run_post(result["id"])
            posting._run_post(result["id"])
            if clip is clips[0]:
                auto = posting.enqueue_with_results(job, clips[2], ["test"])[0]
                assert auto["decisionReason"] == "posting too soon"
        assert upload.call_count == 2
        capped = posting.enqueue_with_results(job, clips[3], ["test"])[0]
        assert capped["decisionReason"] == "daily cap reached"
        manual = posting.enqueue_with_results(job, clips[4], ["test"], now=True)[0]
        assert manual["state"] == posting.SCHEDULED
        posting._run_post(manual["id"])
        assert upload.call_count == 3


def test_manual_destinations() -> None:
    engine = sa.create_engine(
        "sqlite://",
        poolclass=sa.pool.StaticPool,
        connect_args={"check_same_thread": False},
    )
    db.posts.create(engine)
    destinations = {
        f"{platform}-{i}": {
            "id": f"{platform}-{i}",
            "platform": platform,
            "name": "Shared label",
            "token": "fake",
            "access_token": "fake",
            "refresh_token": "fake",
        }
        for platform in ("instagram", "youtube", "tiktok")
        for i in range(5)
    }
    ids = list(destinations)
    destinations["extra"] = dict(destinations[ids[0]], id="extra")
    destinations["expired"] = dict(
        destinations[ids[0]], id="expired", status="needs_reauth"
    )
    clips: list[dict[str, Any]] = [
        {"id": cid, "version": 2, "score": 99, "status": "done", "file": "clip.mp4"}
        for cid in ("immediate", "later")
    ]
    with (
        TemporaryDirectory() as folder,
        ctx.as_user("batch-owner"),
        patch.object(db, "engine", engine),
        patch.object(accounts, "_all", return_value=list(destinations.values())),
        patch.object(accounts, "settings", return_value={}),
        patch.object(accounts, "youtube_upload", return_value=("yt", "")) as youtube,
        patch.object(
            accounts, "instagram_upload", return_value=("ig", "")
        ) as instagram,
        patch.object(accounts, "tiktok_upload", return_value=("tt", "")) as tiktok,
        patch.object(creators, "get", return_value=None),
        patch.object(creators, "log"),
        patch.dict(jobs._jobs),
        closing(TestClient(server.fastapi_app)) as client,
    ):
        job: dict[str, Any] = {
            "id": "many-accounts",
            "user": ctx.uid(),
            "dir": folder,
            "clips": clips,
        }
        jobs._jobs[job["id"]] = job
        future = datetime.now(UTC) + timedelta(days=1)
        for invalid in (
            [*ids, "extra"],
            [*ids[:5], "extra"],
            [ids[0], ids[0]],
            [ids[0], "missing"],
            [ids[0], "expired"],
        ):
            with TestCase().assertRaises(posting.InvalidSelection):
                posting.enqueue(job, clips[0], invalid, now=True)
            with TestCase().assertRaises(posting.InvalidSelection):
                posting.enqueue(
                    job, clips[1], invalid, scheduled_for=future.timestamp()
                )
        with engine.connect() as conn:
            assert conn.execute(db.posts.select()).first() is None

        for clip in clips:
            later = clip["id"] == "later"
            url = f"/api/jobs/{job['id']}/clips/{clip['id']}/post"
            body = {"accountIds": ids, "expectedClipVersion": 2}
            if later:
                url = "/api/schedule"
                body.update(
                    jobId=job["id"], clipId="later", scheduledFor=future.isoformat()
                )
            for invalid in ([*ids[:5], "extra"], [*ids, "extra"]):
                rejected = client.post(url, json={**body, "accountIds": invalid})
                assert rejected.status_code == 422, rejected.text
                assert rejected.json()["code"] == "INVALID_ACCOUNTS"
            first = client.post(url, json=body)
            assert first.status_code == (201 if later else 202), first.text
            assert first.json()["createdCount"] == 15
            key = "items" if later else "deliveries"
            deliveries = first.json()[key]
            assert [item["accountId"] for item in deliveries] == ids
            assert set(clip["posts"]) == {item["id"] for item in deliveries}
            retry = client.post(url, json={**body, "accountIds": ids[::-1]})
            assert retry.status_code == 200 and retry.json()["replayedCount"] == 15
            assert [d["id"] for d in retry.json()[key]] == [
                d["id"] for d in deliveries[::-1]
            ]
            with ctx.as_user("other-owner"):
                with TestCase().assertRaises(posting.InvalidSelection):
                    posting.enqueue(job, clip, ids, now=True)
                posting._run_post(int(deliveries[0]["id"]))
                assert sum(
                    mock.call_count for mock in (youtube, instagram, tiktok)
                ) == (15 if later else 0)
            for delivery in deliveries:
                posting._run_post(int(delivery["id"]))

        with engine.connect() as conn:
            rows = conn.execute(db.posts.select()).all()
        assert len(rows) == len({row.idempotency_key for row in rows}) == 30
        for row in rows:
            assert row.manual and row.user_id == ctx.uid()
            if row.clip_id == "later":
                assert (
                    row.state == posting.SCHEDULED
                    and row.scheduled_at == future.timestamp()
                )
            else:
                assert row.state == posting.PUBLISHED
        with patch.object(time, "time", return_value=future.timestamp() + 1):
            for row in rows:
                posting._run_post(row.id)
        for platform, adapter in [
            ("youtube", youtube),
            ("instagram", instagram),
            ("tiktok", tiktok),
        ]:
            expected = [f"{platform}-{i}" for i in range(5)]
            assert [
                call.args[0]["id"] for call in adapter.call_args_list
            ] == expected * 2


def test_dispatch_serializes_each_account() -> None:
    engine = sa.create_engine("sqlite://")
    db.posts.create(engine)
    started, release = Event(), Event()
    workers: list[Thread] = []
    uploads: list[int] = []

    def queue(post_id: int, account: str) -> None:
        with engine.begin() as conn:
            conn.execute(
                db.posts.insert().values(
                    id=post_id,
                    user_id="owner",
                    job_id="job",
                    clip_id=str(post_id),
                    creator_id="",
                    account_id=account,
                    account_name=account,
                    platform="youtube",
                    idempotency_key=str(post_id),
                    state=posting.SCHEDULED,
                    scheduled_at=1,
                    created_at=1,
                    updated_at=1,
                )
            )

    def upload(post_id: int) -> None:
        uploads.append(post_id)
        if post_id == 1:
            started.set()
            release.wait(10)

    def worker(**kwargs: Any) -> Thread:
        thread = Thread(**kwargs)
        workers.append(thread)
        return thread

    # Advance the real dispatcher one scan at a time. Only the dispatcher touches SQLite.
    def scans() -> Iterator[None]:
        queue(1, "A")
        yield
        assert started.wait(5)
        with engine.begin() as conn:
            conn.execute(db.posts.update().values(state=posting.UPLOADING))
        queue(2, "A")
        queue(3, "B")
        yield
        assert len(workers) == 2
        workers[1].join(5)
        assert uploads == [1, 3] and workers[0].is_alive()
        release.set()
        workers[0].join(5)
        with engine.begin() as conn:
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id != 2)
                .values(state=posting.PUBLISHED)
            )
        yield

    with (
        patch.object(db, "engine", engine),
        patch.object(accounts, "settings", return_value={"paused": False}),
        patch.object(posting, "_run_post", upload),
        patch.object(posting, "threading") as threads,
        patch.object(posting, "_wake") as wake,
    ):
        threads.Thread.side_effect = worker
        wake.wait.side_effect = scans()
        try:
            with TestCase().assertRaises(StopIteration):
                posting._run()
        finally:
            release.set()
            for thread in workers:
                thread.join(5)
            engine.dispose()
        assert uploads == [1, 3, 2]


def test_reconcile_unavailable_check_preserves_confirmed_posts() -> None:
    engine = sa.create_engine("sqlite://")
    db.posts.create(engine)
    account = {
        "id": "youtube-account",
        "platform": "youtube",
        "access_token": "fake",
        "expires": time.time() + 3600,
    }
    timestamp = time.time() - 60
    with engine.begin() as conn:
        for post_id, video_id, saved_id in (
            (1, "confirmed-video", "confirmed-video"),
            (2, "uncertain-video", None),
        ):
            conn.execute(
                db.posts.insert().values(
                    id=post_id,
                    user_id="owner",
                    job_id="job",
                    clip_id=str(post_id),
                    creator_id="",
                    account_id=account["id"],
                    account_name="YouTube",
                    platform="youtube",
                    idempotency_key=f"post-{post_id}",
                    state=posting.UPLOADING,
                    remote_handle=video_id,
                    platform_post_id=saved_id,
                    posted_at=timestamp if saved_id else None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )

    response = httpx.Response(
        503,
        request=httpx.Request("GET", "https://www.googleapis.com/youtube/v3/videos"),
    )
    with (
        ctx.as_user("owner"),
        patch.object(db, "engine", engine),
        patch.object(accounts, "get", return_value=account),
        patch("app.accounts.httpx.get", return_value=response),
    ):
        assert posting.reconcile() == 2

    with engine.connect() as conn:
        confirmed, uncertain = conn.execute(
            db.posts.select().order_by(db.posts.c.id)
        ).all()
    assert confirmed.state == posting.PUBLISHED
    assert confirmed.platform_post_id == "confirmed-video"
    assert confirmed.posted_at == timestamp
    assert uncertain.state == posting.PROCESSING
    assert uncertain.platform_post_id is None
    engine.dispose()


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_posting_transitions.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    test_post_without_creator()
    test_manual_batch()
    test_manual_destinations()
    test_dispatch_serializes_each_account()
    test_reconcile_unavailable_check_preserves_confirmed_posts()
    checks.append(("Manual batches keep 15 destinations independent", True))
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
