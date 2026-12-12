"""Regression tests for the ponytail audit fixes: ownership scoping on the DB
creators/live-streams routers, dead-worker lease reclaim, bounded live caches,
OAuth dead-grant detection, and the no-user sync token."""

from __future__ import annotations

import os
import socket
import time
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app import accounts, ctx, db, jobs
from app.db import creators_table, engine, live_streams_table
from app.routers import creators as creators_router
from app.routers import live as live_router

USER_A = "audit_user_a"
USER_B = "audit_user_b"


@pytest.fixture(autouse=True)
def _clean_audit_rows():
    db.init()
    yield
    with engine.begin() as conn:
        conn.execute(
            delete(creators_table).where(creators_table.c.user_id.in_([USER_A, USER_B]))
        )
        conn.execute(
            delete(live_streams_table).where(live_streams_table.c.id.like("audit_%"))
        )
        conn.execute(
            delete(db.job_leases).where(db.job_leases.c.id.like("audit-lease-%"))
        )
    ctx.set_uid(None)
    live_router._clip_request_cache.clear()
    live_router._manifest_cache.clear()


def _insert_stream(stream_id: str, user_id: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            live_streams_table.insert().values(
                id=stream_id,
                user_id=user_id,
                title="Audit stream",
                creator_name="Auditor",
                platform="youtube",
                source_url=f"https://example.com/{stream_id}.m3u8",
                hls_url=f"https://cdn.example.com/{stream_id}.m3u8",
                status="live",
                started_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )


# ------------------------------------------------------------------ creators


def test_db_creators_are_scoped_to_their_owner():
    payload = creators_router.CreatorCreate(
        name="Audit Creator",
        platform="youtube",
        channel_url="https://youtube.com/@audit-creator",
    )
    with ctx.as_user(USER_A):
        created = creators_router.create_creator(payload)
        creator_id = int(created["id"])
        assert created["user_id"] == USER_A
        assert [c["id"] for c in creators_router.list_creators()] == [creator_id]

    with ctx.as_user(USER_B):
        assert creators_router.list_creators() == []
        with pytest.raises(HTTPException) as exc:
            creators_router.update_creator(
                creator_id, creators_router.CreatorUpdate(name="Hijacked")
            )
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            creators_router.delete_creator(creator_id)
        assert exc.value.status_code == 404

    with ctx.as_user(USER_A):
        creators_router.delete_creator(creator_id)
        assert creators_router.list_creators() == []


def test_db_creators_require_a_signed_in_user():
    with ctx.as_user(None):
        with pytest.raises(HTTPException) as exc:
            creators_router.list_creators()
        assert exc.value.status_code == 401


# ------------------------------------------------------------------ live rows


def test_live_streams_are_scoped_to_their_owner():
    _insert_stream("audit_stream_1", USER_A)

    with ctx.as_user(USER_A):
        got = live_router.get_live_stream("audit_stream_1", refresh_manifest=False)
        assert got["user_id"] == USER_A
        assert [s["id"] for s in live_router.list_live_streams()] == ["audit_stream_1"]

    with ctx.as_user(USER_B):
        assert live_router.list_live_streams() == []
        with pytest.raises(HTTPException) as exc:
            live_router.get_live_stream("audit_stream_1", refresh_manifest=False)
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            live_router.get_live_stream_status("audit_stream_1")
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            live_router.disconnect_live_stream("audit_stream_1")
        assert exc.value.status_code == 404

    # The other user's delete attempt must not have removed the row.
    with engine.connect() as conn:
        row = conn.execute(
            select(live_streams_table).where(
                live_streams_table.c.id == "audit_stream_1"
            )
        ).first()
    assert row is not None


# ------------------------------------------------------------------ leases


def test_reclaim_removes_dead_worker_leases_but_keeps_live_ones():
    host = socket.gethostname()
    future = time.time() + 3600
    rows = [
        ("audit-lease-dead", f"{host}:999999999:deadbeef", future),
        ("audit-lease-alive", f"{host}:{os.getpid()}:alive123", future),
        ("audit-lease-expired", "otherhost:1234:oldbeef", time.time() - 10),
        ("audit-lease-foreign", "otherhost:999999999:faraway1", future),
    ]
    with engine.begin() as conn:
        for job_id, worker_id, expires_at in rows:
            conn.execute(
                db.job_leases.insert().values(
                    id=job_id,
                    user_id=USER_A,
                    worker_id=worker_id,
                    acquired_at=time.time() - 60,
                    expires_at=expires_at,
                )
            )

    reclaimed = jobs.reclaim_stale_leases()
    assert "audit-lease-dead" in reclaimed
    assert "audit-lease-expired" in reclaimed
    assert "audit-lease-alive" not in reclaimed
    assert "audit-lease-foreign" not in reclaimed


# ------------------------------------------------------------------ caches


def test_live_caches_are_bounded():
    for i in range(live_router._CLIP_REQUEST_CACHE_MAX + 5):
        live_router._cache_clip_request(
            (USER_A, "audit_stream_1", f"req-{i}"), {"i": i}
        )
    assert len(live_router._clip_request_cache) == live_router._CLIP_REQUEST_CACHE_MAX
    assert (USER_A, "audit_stream_1", "req-0") not in live_router._clip_request_cache

    now = time.time()
    for i in range(live_router._MANIFEST_CACHE_MAX + 5):
        live_router._cache_manifest(f"audit-{i}", "https://cdn.example.com/x.m3u8", now)
    assert len(live_router._manifest_cache) == live_router._MANIFEST_CACHE_MAX


# ------------------------------------------------------------------ oauth


def test_is_dead_grant_covers_provider_shapes():
    assert accounts._is_dead_grant("invalid_grant")
    assert accounts._is_dead_grant('{"error_description":"invalid_grant"}')
    assert accounts._is_dead_grant('{"error":{"code":190,"type":"OAuthException"}}')
    assert not accounts._is_dead_grant("request timed out")
    assert not accounts._is_dead_grant(500)


# ------------------------------------------------------------------ sync token


def test_sync_token_without_user_does_not_raise():
    from app.server import _sync_token

    ctx.set_uid(None)
    assert _sync_token().endswith(".0.0")

    with ctx.as_user(USER_A):
        token = _sync_token()
        assert token.count(".") == 2


if __name__ == "__main__":
    import sys

    sys.exit(pytest.main([__file__, "-q"]))
