"""Unit and integration tests for app/api/quotas.py and app/api/deps.py .

Covers:
- Sliding-window rate counter over two fixed windows (boundary limit-1 / limit / limit+1)
- Concurrency cap boundary (limit-1 / limit / limit+1)
- Monthly credit cap boundary (limit-1 / limit / limit+1)
- Fixed check order in deps: auth -> scope -> rate -> concurrency -> monthly
- Error semantics: rate -> 429 with retry_after; caps -> 403 with code + reset_at
- Independence of counters across different users / keys
- quotas.snapshot(user_id) single source of truth (non-mutating)
"""

from __future__ import annotations

import datetime
import pathlib
import sys
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.types import ExceptionHandler

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, ctx, db, jobs
from app.api import deps, errors, keys, quotas


@pytest.fixture(autouse=True)
def _clean_quotas():
    quotas.reset_all()
    yield
    quotas.reset_all()


@pytest.fixture
def isolated_api_db(tmp_path, monkeypatch):
    """Temporary SQLite DB and pepper for API key auth tests."""
    db_path = tmp_path / "test_api_quotas.db"
    monkeypatch.setattr(config, "DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("CLIPGRID_API_KEY_PEPPER", "test-pepper-value-32-chars-long!!!")
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 30)
    monkeypatch.setattr(config, "API_CONCURRENCY", 2)
    monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 10)
    monkeypatch.setattr(config, "ACCOUNTS", False)

    engine = sa.create_engine(f"sqlite:///{db_path}", future=True)
    monkeypatch.setattr(db, "engine", engine)
    db.meta.create_all(engine)
    db.init()
    yield engine
    engine.dispose()


def _make_key(user_id: str, scopes: list[str] | None = None) -> dict[str, Any]:
    return keys.create(
        user_id=user_id, name="quota-test-key", scopes=scopes or ["read"]
    )


def _build_app(scope: str = "read", *, mutating: bool = False) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(
        errors.ApiError, cast(ExceptionHandler, errors.api_error_handler)
    )

    guard = deps.quota_guard(scope, mutating=mutating)

    @app.get("/test/resource")
    async def resource(
        p: deps.KeyPrincipal = Depends(guard),
    ) -> dict[str, str]:
        return {"user_id": p.user_id, "key_id": p.key_id}

    return app


class TestSlidingWindowRate:
    """Sliding-window counter over two fixed windows."""

    def test_boundary_limit_minus_one_limit_limit_plus_one(self, monkeypatch):
        now = 1_700_000_040.0  # start of a fixed 60s window (1700000040 % 60 == 0)
        monkeypatch.setattr(quotas, "_now", lambda: now)

        limit = 3
        # 1..limit-1 allowed
        used, retry = quotas.sliding_rate("k1", limit)
        assert used == 1 and retry is None
        used, retry = quotas.sliding_rate("k1", limit)
        assert used == 2 and retry is None
        # limit allowed
        used, retry = quotas.sliding_rate("k1", limit)
        assert used == 3 and retry is None
        # limit + 1 rejected
        used, retry = quotas.sliding_rate("k1", limit)
        assert used == 3
        assert retry is not None and retry >= 1

    def test_two_fixed_windows_weighting(self, monkeypatch):
        # Start at beginning of window W (exact multiple of 60)
        t0 = 1_700_000_040.0
        now = t0
        monkeypatch.setattr(quotas, "_now", lambda: now)

        limit = 10
        # Use all 10 requests in window W
        for _ in range(limit):
            _u, retry = quotas.sliding_rate("k_win", limit)
            assert retry is None

        # Halfway through window W+1: previous weight = 10 * 0.5 = 5
        now = t0 + 90.0
        # Should allow 5 more requests (5 + 0..4 < 10)
        for _ in range(5):
            _u, retry = quotas.sliding_rate("k_win", limit)
            assert retry is None
        # 6th request in W+1 hits weighted count = 5 + 5 = 10 -> rejected
        _u, retry = quotas.sliding_rate("k_win", limit)
        assert retry is not None and retry >= 1

        # After window W+2 starts, previous window (W+1) had 5 requests, W had expired
        now = t0 + 120.0
        # At exact start of W+2, weighted = 5 * 1.0 = 5, so 5 more allowed
        for _ in range(5):
            _u, retry = quotas.sliding_rate("k_win", limit)
            assert retry is None
        _u, retry = quotas.sliding_rate("k_win", limit)
        assert retry is not None

    def test_unlimited_when_zero(self):
        for _ in range(20):
            used, retry = quotas.sliding_rate("k_unlim", 0)
            assert used == 0 and retry is None

    def test_keys_are_independent(self, monkeypatch):
        now = 1_700_000_040.0
        monkeypatch.setattr(quotas, "_now", lambda: now)

        limit = 2
        for _ in range(limit):
            _, retry = quotas.sliding_rate("key_a", limit)
            assert retry is None
        # key_a exhausted
        _, retry_a = quotas.sliding_rate("key_a", limit)
        assert retry_a is not None
        # key_b unaffected
        used_b, retry_b = quotas.sliding_rate("key_b", limit)
        assert used_b == 1 and retry_b is None

    def test_peek_does_not_consume(self, monkeypatch):
        now = 1_700_000_040.0
        monkeypatch.setattr(quotas, "_now", lambda: now)

        quotas.sliding_rate("k_peek", 5)
        used, retry = quotas.sliding_rate("k_peek", 5, consume=False)
        assert used == 1 and retry is None
        used2, retry2 = quotas.sliding_rate("k_peek", 5, consume=False)
        assert used2 == 1 and retry2 is None


class TestMonthlyCreditCap:
    """Monthly credit counter boundary and UTC rollover."""

    def test_boundary_limit_minus_one_limit_limit_plus_one(self, monkeypatch):
        # 2026-03-15 12:00:00 UTC
        now = 1_773_576_000.0
        monkeypatch.setattr(quotas, "_now", lambda: now)

        cap = 5
        quotas.charge_credit("u1", cap - 1)
        used, reset_at = quotas.monthly_counter("u1", cap)
        assert used == 4
        assert reset_at is not None and reset_at > now

        quotas.charge_credit("u1", 1)
        used, reset_at = quotas.monthly_counter("u1", cap)
        assert used == 5
        assert reset_at is not None

        quotas.charge_credit("u1", 1)
        used, reset_at = quotas.monthly_counter("u1", cap)
        assert used == 6
        assert used >= cap

    def test_users_independent(self, monkeypatch):
        now = 1_773_576_000.0
        monkeypatch.setattr(quotas, "_now", lambda: now)

        quotas.charge_credit("user_a", 10)
        used_a, _ = quotas.monthly_counter("user_a", 10)
        used_b, _ = quotas.monthly_counter("user_b", 10)
        assert used_a == 10
        assert used_b == 0

    def test_december_rollover_is_utc_jan_first(self, monkeypatch):
        # 2026-12-20 00:00:00 UTC
        dt = datetime.datetime(2026, 12, 20, 0, 0, 0, tzinfo=datetime.UTC)
        monkeypatch.setattr(quotas, "_now", lambda: dt.timestamp())

        _used, reset_at = quotas.monthly_counter("u_dec", 100)
        assert reset_at is not None
        reset_dt = datetime.datetime.fromtimestamp(reset_at, tz=datetime.UTC)
        assert (reset_dt.year, reset_dt.month, reset_dt.day, reset_dt.hour) == (
            2027,
            1,
            1,
            0,
        )

    def test_unlimited_when_zero(self):
        used, reset_at = quotas.monthly_counter("u1", 0)
        assert used == 0 and reset_at is None


class TestConcurrencyCap:
    """Concurrency cap is per-user via ctx.as_user."""

    def test_concurrency_scoped_to_user(self, monkeypatch):
        seen: list[str | None] = []

        def fake_busy() -> int:
            u = ctx.uid()
            seen.append(u)
            return 2 if u == "user_busy" else 0

        monkeypatch.setattr(jobs, "busy_count", fake_busy)
        assert quotas.concurrency_used("user_busy") == 2
        assert quotas.concurrency_used("user_free") == 0
        assert seen == ["user_busy", "user_free"]


class TestSnapshot:
    """quotas.snapshot(user_id) -> UsageSnapshot (single source of truth)."""

    def test_snapshot_returns_expected_fields_without_mutating(self, monkeypatch):
        now = 1_700_000_040.0
        monkeypatch.setattr(quotas, "_now", lambda: now)
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 10)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 50)
        monkeypatch.setattr(config, "API_CONCURRENCY", 3)
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 1)

        quotas.sliding_rate("k_snap", 10)
        quotas.sliding_rate("k_snap", 10)
        quotas.charge_credit("u_snap", 12)

        snap1 = quotas.snapshot("u_snap", key_id="k_snap")
        snap2 = quotas.snapshot("u_snap", key_id="k_snap")

        assert isinstance(snap1, quotas.UsageSnapshot)
        assert snap1.requests_used == 2
        assert snap1.requests_remaining == 8
        assert snap1.requests_reset_at is not None
        assert snap1.credits_used == 12
        assert snap1.credits_remaining == 38
        assert snap1.credits_reset_at is not None
        assert snap1.in_flight_jobs == 1
        assert snap1.concurrency_cap == 3
        # Calling snapshot twice must not consume anything
        assert snap2.requests_used == snap1.requests_used
        assert snap2.credits_used == snap1.credits_used

    def test_snapshot_unlimited_returns_none_remaining(self, monkeypatch):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 0)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)
        monkeypatch.setattr(config, "API_CONCURRENCY", 0)
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 0)

        snap = quotas.snapshot("u_unlim")
        assert snap.requests_remaining is None
        assert snap.credits_remaining is None
        assert snap.concurrency_cap is None


class TestDepsFixedOrderAndErrors:
    """deps enforces: auth -> scope -> rate -> concurrency -> monthly."""

    def test_check_order_auth_before_scope(self, isolated_api_db):
        client = TestClient(_build_app("admin"))
        r = client.get("/test/resource")
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "invalid_key"

    def test_check_order_scope_before_rate(self, isolated_api_db, monkeypatch):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 1)
        k = _make_key("u_scope", scopes=["read"])
        # Exhaust rate limit for this key
        quotas.sliding_rate(k["id"], 1)

        client = TestClient(_build_app("admin"))
        r = client.get(
            "/test/resource", headers={"Authorization": f"Bearer {k['secret']}"}
        )
        # Must fail on scope (403) before rate (429)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "insufficient_scope"

    def test_check_order_rate_before_concurrency_and_monthly(
        self, isolated_api_db, monkeypatch
    ):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 1)
        monkeypatch.setattr(config, "API_CONCURRENCY", 1)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 1)
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 5)
        quotas.charge_credit("u_order1", 5)

        k = _make_key("u_order1", scopes=["write:clips"])
        quotas.sliding_rate(k["id"], 1)

        client = TestClient(_build_app("write:clips", mutating=True))
        r = client.get(
            "/test/resource", headers={"Authorization": f"Bearer {k['secret']}"}
        )
        assert r.status_code == 429
        body = r.json()["error"]
        assert body["code"] == "rate_limited"
        assert isinstance(body["retry_after"], int) and body["retry_after"] >= 1
        assert body["reset_at"]

    def test_check_order_concurrency_before_monthly(self, isolated_api_db, monkeypatch):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 10)
        monkeypatch.setattr(config, "API_CONCURRENCY", 2)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 1)
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 2)
        quotas.charge_credit("u_order2", 5)

        k = _make_key("u_order2", scopes=["write:clips"])
        client = TestClient(_build_app("write:clips", mutating=True))
        r = client.get(
            "/test/resource", headers={"Authorization": f"Bearer {k['secret']}"}
        )
        assert r.status_code == 403
        body = r.json()["error"]
        assert body["code"] == "concurrency_cap"
        assert body["reset_at"]

    def test_monthly_cap_returns_403_with_code_and_reset_at(
        self, isolated_api_db, monkeypatch
    ):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 10)
        monkeypatch.setattr(config, "API_CONCURRENCY", 5)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 3)
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 0)

        k = _make_key("u_month", scopes=["write:clips"])
        client = TestClient(_build_app("write:clips", mutating=True))
        hdr = {"Authorization": f"Bearer {k['secret']}"}

        # limit - 1 -> allowed
        quotas.charge_credit("u_month", 2)
        assert client.get("/test/resource", headers=hdr).status_code == 200

        # limit -> rejected (403, not 429)
        quotas.charge_credit("u_month", 1)
        r = client.get("/test/resource", headers=hdr)
        assert r.status_code == 403
        body = r.json()["error"]
        assert body["code"] == "monthly_credit_cap"
        assert body["reset_at"]

    def test_rate_limit_boundary_http(self, isolated_api_db, monkeypatch):
        now = 1_700_000_040.0
        monkeypatch.setattr(quotas, "_now", lambda: now)
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 2)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)

        k1 = _make_key("u_http1", scopes=["read"])
        k2 = _make_key("u_http2", scopes=["read"])
        client = TestClient(_build_app("read"))
        h1 = {"Authorization": f"Bearer {k1['secret']}"}
        h2 = {"Authorization": f"Bearer {k2['secret']}"}

        # limit-1 and limit succeed
        assert client.get("/test/resource", headers=h1).status_code == 200
        assert client.get("/test/resource", headers=h1).status_code == 200
        # limit+1 returns 429 with retry_after
        r = client.get("/test/resource", headers=h1)
        assert r.status_code == 429
        assert r.json()["error"]["code"] == "rate_limited"
        assert r.json()["error"]["retry_after"] >= 1
        # different user's key is independent
        assert client.get("/test/resource", headers=h2).status_code == 200

    def test_concurrency_boundary_http(self, isolated_api_db, monkeypatch):
        monkeypatch.setattr(config, "API_RATE_PER_MIN", 10)
        monkeypatch.setattr(config, "API_CONCURRENCY", 2)
        monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)

        in_flight = 1
        monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: in_flight)

        k = _make_key("u_conc", scopes=["write:clips"])
        client = TestClient(_build_app("write:clips", mutating=True))
        hdr = {"Authorization": f"Bearer {k['secret']}"}

        # limit - 1 -> allowed
        assert client.get("/test/resource", headers=hdr).status_code == 200
        # limit -> rejected
        in_flight = 2
        r = client.get("/test/resource", headers=hdr)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "concurrency_cap"
        assert r.json()["error"]["reset_at"]
