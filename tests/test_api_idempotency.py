"""Tests for idempotent job submission + v1 writes.

Covers:
- fingerprint determinism (canonical JSON, method/path sensitivity)
- replay returns stored 202 response + Idempotency-Replayed: true (job created once)
- same key + different body -> 409 idempotency_conflict
- TTL expiry + sweep() drops expired rows and allows reuse of key
- missing Idempotency-Key header on job-creating POST -> 422
- POST /api/v1/jobs returns 202 {job_id, status, poll, estimated_credits}
- cross-user isolation for idempotency keys
- v1/schedule.py imports and operates on db.posts
"""

from __future__ import annotations

import pathlib
import sys
import time
from collections.abc import Iterator
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, db, jobs, posting
from app.api import errors, idempotency, keys, quotas
from app.api.v1 import router as v1_router


@pytest.fixture
def isolated_api(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, Any]]:
    """Spin up an isolated SQLite DB and minimal FastAPI app mounting /api/v1."""
    db_path = tmp_path / "test_idem.db"
    engine = sa.create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db, "engine", engine)
    if hasattr(db, "_ready"):
        monkeypatch.setattr(db, "_ready", False)
    if hasattr(db, "init"):
        db.init()
    db.meta.create_all(engine)

    # Seed two test users for FK constraints (api_keys.user_id, posts.user_id).
    now = time.time()
    with engine.begin() as conn:
        for uid, email, name in (
            ("u_idem_a", "a@example.com", "User A"),
            ("u_idem_b", "b@example.com", "User B"),
        ):
            conn.execute(
                db.users.insert().values(
                    id=uid,
                    email=email,
                    name=name,
                    password_hash="",
                    is_admin=False,
                    created_at=now,
                )
            )

    monkeypatch.setenv("CLIPGRID_API_KEY_PEPPER", "test-pepper-value-32-chars-long!!!")
    monkeypatch.setattr(config, "API_KEY_MAX_PER_USER", 25)
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 60)
    monkeypatch.setattr(config, "API_CONCURRENCY", 0)
    monkeypatch.setattr(config, "API_IDEMPOTENCY_TTL_H", 24)
    monkeypatch.setattr(config, "API_V1_PREFIX", "/api/v1")

    # Reset in-memory rate-limit and key-touch caches between tests.
    quotas.reset_all()
    keys._last_used_written.clear()

    created_calls: list[dict[str, Any]] = []

    def fake_create(
        source: dict[str, Any],
        options: dict[str, Any],
        enqueue: bool = True,
        creator: Any = None,
        kind: str = "video",
    ) -> dict[str, Any]:
        _ = (enqueue, kind)
        jid = f"job-{len(created_calls) + 1}"
        created_calls.append(
            {"id": jid, "source": source, "options": options, "creator": creator}
        )
        return {"id": jid, "status": "queued", "created": time.time(), "clips": []}

    monkeypatch.setattr(jobs, "create", fake_create)

    app = FastAPI()
    app.add_exception_handler(errors.ApiError, cast(Any, errors.api_error_handler))
    app.include_router(v1_router)

    client = TestClient(app)

    key_a = keys.create("u_idem_a", "key-a", ["read", "write:clips", "publish"])
    key_b = keys.create("u_idem_b", "key-b", ["read", "write:clips", "publish"])

    yield {
        "client": client,
        "engine": engine,
        "key_a": key_a["secret"],
        "key_a_id": key_a["id"],
        "key_b": key_b["secret"],
        "created_calls": created_calls,
    }

    engine.dispose()


def _headers(secret: str, idem_key: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {secret}"}
    if idem_key is not None:
        h["Idempotency-Key"] = idem_key
    return h


def _job_body(
    url: str = "https://example.com/video/1", count: int = 3
) -> dict[str, Any]:
    return {"source": {"url": url}, "count": count}


class TestFingerprint:
    def test_canonical_json_key_order_is_stable(self) -> None:
        fp1 = idempotency.fingerprint("POST", "/api/v1/jobs", {"b": 2, "a": 1})
        fp2 = idempotency.fingerprint("post", "/api/v1/jobs", {"a": 1, "b": 2})
        assert fp1 == fp2
        assert len(fp1) == 64

    def test_different_method_path_or_body_changes_fingerprint(self) -> None:
        base = idempotency.fingerprint("POST", "/api/v1/jobs", {"a": 1})
        assert base != idempotency.fingerprint("PUT", "/api/v1/jobs", {"a": 1})
        assert base != idempotency.fingerprint("POST", "/api/v1/other", {"a": 1})
        assert base != idempotency.fingerprint("POST", "/api/v1/jobs", {"a": 2})


class TestJobSubmissionIdempotency:
    def test_missing_idempotency_key_returns_422(
        self, isolated_api: dict[str, Any]
    ) -> None:
        client = isolated_api["client"]
        resp = client.post(
            "/api/v1/jobs",
            headers=_headers(isolated_api["key_a"]),
            json=_job_body(),
        )
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"]["code"] == "invalid_request"
        assert body["error"]["field"] == "Idempotency-Key"
        assert isolated_api["created_calls"] == []

    def test_wait_long_poll_returns_same_shape(
        self, isolated_api: dict[str, Any]
    ) -> None:
        client = isolated_api["client"]
        headers = _headers(isolated_api["key_a"], "idem-wait-1")
        resp = client.post(
            "/api/v1/jobs?wait=1",
            headers=headers,
            json=_job_body(),
        )
        assert resp.status_code == 202
        body = resp.json()
        assert "job_id" in body and "status" in body and "poll" in body

    def test_replay_returns_stored_202_and_header_without_second_job(
        self, isolated_api: dict[str, Any]
    ) -> None:
        client = isolated_api["client"]
        headers = _headers(isolated_api["key_a"], "idem-replay-1")
        payload = _job_body()

        first = client.post("/api/v1/jobs", headers=headers, json=payload)
        assert first.status_code == 202
        assert first.headers.get("Idempotency-Replayed") is None
        data = first.json()
        assert data == {
            "job_id": "job-1",
            "status": "queued",
            "poll": "/api/v1/jobs/job-1",
            "estimated_credits": 0,
        }

        second = client.post("/api/v1/jobs", headers=headers, json=payload)
        assert second.status_code == 202
        assert second.headers.get("Idempotency-Replayed") == "true"
        assert second.json() == data
        assert len(isolated_api["created_calls"]) == 1

    def test_same_key_different_body_returns_409_conflict(
        self, isolated_api: dict[str, Any]
    ) -> None:
        client = isolated_api["client"]
        headers = _headers(isolated_api["key_a"], "idem-conflict-1")

        first = client.post(
            "/api/v1/jobs",
            headers=headers,
            json=_job_body("https://example.com/video/1"),
        )
        assert first.status_code == 202

        conflict = client.post(
            "/api/v1/jobs",
            headers=headers,
            json=_job_body("https://example.com/video/2"),
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "idempotency_conflict"
        assert len(isolated_api["created_calls"]) == 1

    def test_expired_key_is_treated_as_new_and_sweep_removes_it(
        self, isolated_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = isolated_api["client"]
        engine = isolated_api["engine"]
        monkeypatch.setattr(config, "API_IDEMPOTENCY_TTL_H", 1)

        headers = _headers(isolated_api["key_a"], "idem-expire-1")
        payload = _job_body()

        first = client.post("/api/v1/jobs", headers=headers, json=payload)
        assert first.status_code == 202
        assert first.json()["job_id"] == "job-1"

        # Backdate the stored record past the 1-hour TTL.
        with engine.begin() as conn:
            conn.execute(
                db.api_idempotency.update()
                .where(db.api_idempotency.c.idem_key == "idem-expire-1")
                .values(created_at=time.time() - 7200)
            )

        # Replay after expiry should create a fresh job with no replay header.
        second = client.post("/api/v1/jobs", headers=headers, json=payload)
        assert second.status_code == 202
        assert second.headers.get("Idempotency-Replayed") is None
        assert second.json()["job_id"] == "job-2"
        assert len(isolated_api["created_calls"]) == 2

        # sweep() removes only expired rows.
        with engine.begin() as conn:
            conn.execute(
                db.api_idempotency.insert().values(
                    user_id="u_idem_a",
                    idem_key="idem-old-sweep",
                    fingerprint="0" * 64,
                    status_code=202,
                    response_json="{}",
                    created_at=time.time() - 7200,
                )
            )
        removed = idempotency.sweep()
        assert removed == 1
        with engine.connect() as conn:
            remaining = (
                conn.execute(sa.select(db.api_idempotency.c.idem_key)).scalars().all()
            )
        assert "idem-old-sweep" not in remaining
        assert "idem-expire-1" in remaining

    def test_idempotency_keys_are_isolated_per_user(
        self, isolated_api: dict[str, Any]
    ) -> None:
        client = isolated_api["client"]
        r1 = client.post(
            "/api/v1/jobs",
            headers=_headers(isolated_api["key_a"], "shared-key"),
            json=_job_body("https://example.com/a"),
        )
        r2 = client.post(
            "/api/v1/jobs",
            headers=_headers(isolated_api["key_b"], "shared-key"),
            json=_job_body("https://example.com/b"),
        )
        assert r1.status_code == 202
        assert r2.status_code == 202
        assert r1.json()["job_id"] != r2.json()["job_id"]
        assert r2.headers.get("Idempotency-Replayed") is None

    def test_submit_consumes_only_one_rate_slot(
        self, isolated_api: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 2)
        client = isolated_api["client"]
        r1 = client.post(
            "/api/v1/jobs",
            headers=_headers(isolated_api["key_a"], "rate-1"),
            json=_job_body(),
        )
        r2 = client.post(
            "/api/v1/jobs",
            headers=_headers(isolated_api["key_a"], "rate-2"),
            json=_job_body(),
        )
        assert r1.status_code == 202
        assert r2.status_code == 202


class TestV1ScheduleEndpoints:
    def test_list_approve_and_cancel_schedule(
        self, isolated_api: dict[str, Any]
    ) -> None:
        engine = isolated_api["engine"]
        client = isolated_api["client"]
        now = time.time()
        with engine.begin() as conn:
            res = conn.execute(
                db.posts.insert().values(
                    user_id="u_idem_a",
                    job_id="job-1",
                    clip_id="clip-1",
                    clip_version=1,
                    creator_id="",
                    account_id="acc-1",
                    account_name="Test",
                    platform="youtube",
                    state=posting.PENDING_REVIEW,
                    idempotency_key="post-idem-1",
                    scheduled_at=now + 60,
                    created_at=now,
                    updated_at=now,
                )
            )
            pid = res.inserted_primary_key[0]

        headers = _headers(isolated_api["key_a"])
        listed = client.get("/api/v1/schedule", headers=headers)
        assert listed.status_code == 200
        assert listed.json()["total"] == 1

        approved = client.post(f"/api/v1/schedule/{pid}/approve", headers=headers)
        assert approved.status_code == 200
        assert approved.json()["status"] == posting.SCHEDULED

        cancelled = client.post(f"/api/v1/schedule/{pid}/cancel", headers=headers)
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == posting.CANCELLED
