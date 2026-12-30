"""Tests for GET /api/v1/usage .

Covers:
- The endpoint returns quotas.snapshot directly (same function as enforcement).
- Values agree with enforcement within one request after operations.
- The response contains no key material (secret, prefix, scopes, hash).
"""

from __future__ import annotations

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

from app import config, db
from app.api import deps, errors, keys, quotas
from app.api.v1.schemas import UsageOut


@pytest.fixture(autouse=True)
def _clean_quotas():
    quotas.reset_all()
    yield
    quotas.reset_all()


@pytest.fixture
def isolated_api_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test_api_usage.db"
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
        user_id=user_id, name="usage-test-key", scopes=scopes or ["read"]
    )


def _build_app(scope: str = "read", *, mutating: bool = False) -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(
        errors.ApiError, cast(ExceptionHandler, errors.api_error_handler)
    )

    guard = deps.quota_guard(scope, mutating=mutating)

    @app.get("/api/v1/usage", response_model=UsageOut)
    async def get_usage(p: deps.KeyPrincipal = Depends(guard)) -> UsageOut:
        return UsageOut(**quotas.snapshot(p.user_id, key_id=p.key_id).model_dump())

    return app


def test_usage_serves_snapshot_and_no_key_material(isolated_api_db, monkeypatch):
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 10)
    monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 100)
    monkeypatch.setattr(config, "API_CONCURRENCY", 3)
    monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 1)

    k = _make_key("u_usage", scopes=["read"])
    quotas.charge_credit("u_usage", 12)
    client = TestClient(_build_app("read"))
    hdr = {"Authorization": f"Bearer {k['secret']}"}

    r = client.get("/api/v1/usage", headers=hdr)
    assert r.status_code == 200
    body = r.json()

    # values match the enforcement snapshot directly
    snap = quotas.snapshot("u_usage", key_id=k["id"]).model_dump()
    for field in snap:
        assert body[field] == snap[field]

    assert body["credits_used"] == 12
    assert body["credits_remaining"] == 88
    assert body["requests_remaining"] is not None
    assert body["concurrency_cap"] == 3

    # no key material in the response
    raw = r.text
    assert k["secret"] not in raw
    assert k["prefix"] not in raw
    for field in ("secret", "prefix", "key_hash", "scopes", "name"):
        assert field not in body


def test_usage_agrees_with_enforcement_within_one_request(isolated_api_db, monkeypatch):
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 3)
    monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)
    monkeypatch.setattr(config, "API_CONCURRENCY", 0)
    monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 0)

    k = _make_key("u_agree", scopes=["read"])
    client = TestClient(_build_app("read"))
    hdr = {"Authorization": f"Bearer {k['secret']}"}

    # three requests reach the limit; 4th is 429
    assert client.get("/api/v1/usage", headers=hdr).status_code == 200
    assert client.get("/api/v1/usage", headers=hdr).status_code == 200
    body3 = client.get("/api/v1/usage", headers=hdr).json()
    assert body3["requests_used"] == 3
    assert body3["requests_remaining"] == 0

    r4 = client.get("/api/v1/usage", headers=hdr)
    assert r4.status_code == 429
    assert r4.json()["error"]["code"] == "rate_limited"

    # enforcement snapshot agrees with the last successful response
    snap = quotas.snapshot("u_agree", key_id=k["id"]).model_dump()
    assert snap["requests_used"] == 3
    assert snap["requests_remaining"] == 0


def test_usage_unlimited_returns_none_remaining(isolated_api_db, monkeypatch):
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 0)
    monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)
    monkeypatch.setattr(config, "API_CONCURRENCY", 0)
    monkeypatch.setattr(quotas, "concurrency_used", lambda _uid: 0)

    k = _make_key("u_unlim", scopes=["read"])
    client = TestClient(_build_app("read"))
    hdr = {"Authorization": f"Bearer {k['secret']}"}

    r = client.get("/api/v1/usage", headers=hdr)
    assert r.status_code == 200
    body = r.json()
    assert body["requests_remaining"] is None
    assert body["credits_remaining"] is None
    assert body["concurrency_cap"] is None


def test_usage_requires_auth(isolated_api_db):
    client = TestClient(_build_app("read"))
    r = client.get("/api/v1/usage")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_key"
