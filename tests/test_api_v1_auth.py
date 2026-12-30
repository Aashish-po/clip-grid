"""Tests for /api/v1 auth, Gate origin-check rule, scope matrix, and read routes.

Covers:
- No key -> 401 invalid_key
- Wrong scope -> 403 insufficient_scope with required_scope
- Cookie + bearer -> rejected (401 invalid_key)
- Bearer skips Gate origin check; cookie requires origin check on mutations
- Key -> user binding via ctx.as_user (per-user isolation)
- Every v1 response carries X-ClipGrid-Api-Version: 1
- CLIPGRID_API=0 -> every /api/v1/* returns 404
- Scope matrix generated from api/route-inventory.json over mounted v1 routes
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import auth, config, creators, db, jobs, server
from app.api import deps, errors, keys
from app.api import v1 as api_v1
from app.api.v1 import schemas as v1_schemas

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "api" / "route-inventory.json"


def _error_code(resp: Any) -> str:
    body = resp.json()
    if isinstance(body, dict) and "error" in body and isinstance(body["error"], dict):
        return str(body["error"].get("code", ""))
    raise AssertionError(f"Expected error envelope, got {resp.status_code}: {body!r}")


def _make_v1_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    api_enabled: bool = True,
    accounts: bool = True,
) -> TestClient:
    """Build an isolated Gate-wrapped FastAPI app with a fresh SQLite DB."""
    monkeypatch.setenv("CLIPGRID_API_KEY_PEPPER", "test-pepper-value-32-chars-long!!!")
    monkeypatch.setattr(config, "API", api_enabled)
    monkeypatch.setattr(config, "API_V1_PREFIX", "/api/v1")
    monkeypatch.setattr(config, "ACCOUNTS", accounts)
    monkeypatch.setattr(config, "PUBLIC_URL", "http://testserver")

    test_db = tmp_path / "v1_test.db"
    engine = sa.create_engine(f"sqlite:///{test_db}", future=True)
    monkeypatch.setattr(db, "engine", engine)
    db.init()

    app = FastAPI()
    app.add_exception_handler(errors.ApiError, cast(Any, errors.api_error_handler))
    if api_enabled:
        app.include_router(api_v1.router)

        # Synthetic scoped probe routes to verify Gate origin check on mutations
        @app.post(f"{config.API_V1_PREFIX}/_probe_write")
        async def _probe_write(
            p: deps.KeyPrincipal = Depends(deps.require_scope("write:clips")),
        ) -> dict[str, Any]:
            return {"uid": p.user_id, "ok": True}

    wrapped = server.Gate(app)
    return TestClient(wrapped, base_url="http://testserver")


def _seed_user(uid: str = "u_alice", email: str = "alice@example.com") -> str:
    """Insert a user row if needed and return a session cookie token."""
    now = time.time()
    with db.engine.begin() as conn:
        existing = conn.execute(db.users.select().where(db.users.c.id == uid)).first()
        if existing is None:
            conn.execute(
                db.users.insert().values(
                    id=uid,
                    email=email,
                    name=uid,
                    password_hash="not-a-real-hash",
                    pw_hash="not-a-real-hash",
                    created_at=now,
                    created=now,
                    verified=1,
                    is_admin=0,
                    disabled=0,
                )
            )
    return auth.start_session(uid, "127.0.0.1", "pytest")


def _iter_routes(router: Any) -> Any:
    """Yield APIRoute objects, unwrapping FastAPI 0.162 _IncludedRouter nesting."""
    for r in router.routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from _iter_routes(inner)
        elif hasattr(r, "methods") and hasattr(r, "path"):
            yield r


def _manifest_v1_get_routes() -> list[tuple[str, str, str]]:
    """Generate (method, v1_path, expected_scope) matrix from route-inventory.json."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    implemented = set()
    for route in _iter_routes(api_v1.router):
        for http_method in route.methods:
            if http_method in ("HEAD", "OPTIONS"):
                continue
            implemented.add((http_method, route.path))

    matrix: list[tuple[str, str, str]] = []
    for entry in manifest["routes"]:
        if entry.get("kind") != "public_api":
            continue
        internal_path: str = entry["path"]
        method: str = entry["method"]
        if not internal_path.startswith("/api/"):
            continue
        sub_path = internal_path[len("/api") :]  # e.g. /jobs, /creators/{cid}
        if (method, sub_path) not in implemented:
            continue
        scopes = entry.get("public_scopes") or []
        if scopes:
            required = scopes[0]
        elif internal_path.startswith("/api/schedule"):
            required = "read" if method == "GET" else "publish"
        else:
            required = "read" if method == "GET" else "write:clips"
        v1_path = f"{config.API_V1_PREFIX}{sub_path}"
        matrix.append((method, v1_path, required))
    return matrix


def test_no_key_returns_401_invalid_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    resp = client.get("/api/v1/jobs")
    assert resp.status_code == 401
    assert _error_code(resp) == "invalid_key"
    assert resp.headers.get("X-ClipGrid-Api-Version") == "1"


def test_unknown_key_returns_401_invalid_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    resp = client.get(
        "/api/v1/jobs",
        headers={"Authorization": "Bearer cgk_" + "a" * 64},
    )
    assert resp.status_code == 401
    assert _error_code(resp) == "invalid_key"
    assert resp.headers.get("X-ClipGrid-Api-Version") == "1"


def test_wrong_scope_returns_403_insufficient_scope_with_required_scope(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    _seed_user("u_alice")
    key = keys.create("u_alice", "read-only", ["read"])

    resp = client.post(
        "/api/v1/_probe_write",
        headers={"Authorization": f"Bearer {key['secret']}"},
    )
    assert resp.status_code == 403
    body = resp.json()
    assert body["error"]["code"] == "insufficient_scope"
    assert body["error"]["required_scope"] == "write:clips"
    assert resp.headers.get("X-ClipGrid-Api-Version") == "1"


def test_cookie_and_bearer_together_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    cookie = _seed_user("u_alice")
    key = keys.create("u_alice", "reader", ["read"])

    resp = client.get(
        "/api/v1/jobs",
        headers={"Authorization": f"Bearer {key['secret']}"},
        cookies={auth.COOKIE: cookie},
    )
    assert resp.status_code == 401
    assert _error_code(resp) == "invalid_key"
    assert resp.headers.get("X-ClipGrid-Api-Version") == "1"


def test_gate_origin_check_bearer_skips_cookie_requires(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    cookie = _seed_user("u_alice")
    key = keys.create("u_alice", "writer", ["write:clips"])

    bearer_resp = client.post(
        "/api/v1/_probe_write",
        headers={
            "Authorization": f"Bearer {key['secret']}",
            "Origin": "https://evil.example",
        },
    )
    assert bearer_resp.status_code == 200
    assert bearer_resp.json()["uid"] == "u_alice"
    assert bearer_resp.headers.get("X-ClipGrid-Api-Version") == "1"

    cookie_resp = client.post(
        "/api/v1/_probe_write",
        headers={"Origin": "https://evil.example"},
        cookies={auth.COOKIE: cookie},
    )
    assert cookie_resp.status_code == 403

    both_resp = client.post(
        "/api/v1/_probe_write",
        headers={
            "Authorization": f"Bearer {key['secret']}",
            "Origin": "http://testserver",
        },
        cookies={auth.COOKIE: cookie},
    )
    assert both_resp.status_code == 401
    assert _error_code(both_resp) == "invalid_key"


def test_api_disabled_returns_404_for_all_v1_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=False, accounts=False)
    for path in (
        "/api/v1/jobs",
        "/api/v1/jobs/abc",
        "/api/v1/creators",
        "/api/v1/creators/xyz",
    ):
        resp = client.get(path)
        assert resp.status_code == 404, (
            f"expected 404 for {path}, got {resp.status_code}"
        )


def test_v1_jobs_and_creators_read_endpoints_bind_user_and_use_pydantic(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    _seed_user("u_alice", "alice@example.com")
    _seed_user("u_bob", "bob@example.com")
    alice_key = keys.create("u_alice", "alice-read", ["read"])

    alice_jobs = [
        {
            "id": "j_alice",
            "status": "done",
            "created": 100.0,
            "clips": [],
            "error": None,
            "stage": None,
        }
    ]
    alice_creators = [
        {
            "id": "c_alice",
            "name": "Alice",
            "platform": "youtube",
            "channel_url": "https://youtube.com/@alice",
        }
    ]

    seen_uids: list[str] = []

    def fake_list_jobs() -> list[dict[str, Any]]:
        from app import ctx

        seen_uids.append(ctx.uid())
        return alice_jobs if ctx.uid() == "u_alice" else []

    def fake_get_job(jid: str) -> dict[str, Any] | None:
        from app import ctx

        seen_uids.append(ctx.uid())
        if ctx.uid() == "u_alice" and jid == "j_alice":
            return alice_jobs[0]
        return None

    def fake_all_creators() -> list[dict[str, Any]]:
        from app import ctx

        seen_uids.append(ctx.uid())
        return alice_creators if ctx.uid() == "u_alice" else []

    def fake_get_creator(cid: str) -> dict[str, Any] | None:
        from app import ctx

        seen_uids.append(ctx.uid())
        if ctx.uid() == "u_alice" and cid == "c_alice":
            return alice_creators[0]
        return None

    monkeypatch.setattr(jobs, "list_jobs", fake_list_jobs)
    monkeypatch.setattr(jobs, "get", fake_get_job)
    monkeypatch.setattr(creators, "all_creators", fake_all_creators)
    monkeypatch.setattr(creators, "get", fake_get_creator)

    headers = {"Authorization": f"Bearer {alice_key['secret']}"}

    r_jobs = client.get("/api/v1/jobs", headers=headers)
    assert r_jobs.status_code == 200
    assert r_jobs.headers.get("X-ClipGrid-Api-Version") == "1"
    parsed_jobs = [v1_schemas.JobStatus.model_validate(item) for item in r_jobs.json()]
    assert [j.job_id for j in parsed_jobs] == ["j_alice"]

    r_job = client.get("/api/v1/jobs/j_alice", headers=headers)
    assert r_job.status_code == 200
    assert r_job.headers.get("X-ClipGrid-Api-Version") == "1"
    assert v1_schemas.JobStatus.model_validate(r_job.json()).job_id == "j_alice"

    r_job_404 = client.get("/api/v1/jobs/j_bob", headers=headers)
    assert r_job_404.status_code == 404
    assert r_job_404.json()["error"]["code"] == "not_found"

    r_creators = client.get("/api/v1/creators", headers=headers)
    assert r_creators.status_code == 200
    assert r_creators.headers.get("X-ClipGrid-Api-Version") == "1"
    parsed_creators = [
        v1_schemas.CreatorOut.model_validate(item) for item in r_creators.json()
    ]
    assert [c.id for c in parsed_creators] == ["c_alice"]

    r_creator = client.get("/api/v1/creators/c_alice", headers=headers)
    assert r_creator.status_code == 200
    assert r_creator.headers.get("X-ClipGrid-Api-Version") == "1"
    assert v1_schemas.CreatorOut.model_validate(r_creator.json()).name == "Alice"

    r_creator_404 = client.get("/api/v1/creators/c_bob", headers=headers)
    assert r_creator_404.status_code == 404
    assert r_creator_404.json()["error"]["code"] == "not_found"

    assert seen_uids and all(uid == "u_alice" for uid in seen_uids)


def test_v1_router_is_get_only_for_jobs_and_creators() -> None:
    """Jobs and creators routes on v1 remain GET-only."""
    routes = []
    for r in _iter_routes(api_v1.router):
        path = str(r.path)
        if not (path.startswith(("/jobs", "/creators"))):
            continue
        for m in r.methods:
            if m not in ("HEAD", "OPTIONS"):
                routes.append((m, path))
    assert set(routes) == {
        ("GET", "/jobs"),
        ("GET", "/jobs/{jid}"),
        ("POST", "/jobs"),
        ("POST", "/jobs/{jid}/cancel"),
        ("GET", "/creators"),
        ("GET", "/creators/{cid}"),
    }


def test_scope_matrix_from_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every v1 route listed in api/route-inventory.json enforces auth and required scope."""
    client = _make_v1_app(monkeypatch, tmp_path, api_enabled=True, accounts=True)
    _seed_user("u_alice")
    wrong_scope_key = keys.create("u_alice", "scopeless", [])

    matrix = _manifest_v1_get_routes()
    assert matrix, "expected v1 routes in manifest matrix"
    assert all(method in ("GET", "POST") for method, _p, _s in matrix), (
        f"unexpected methods in v1 matrix: {matrix}"
    )

    for method, path, required_scope in matrix:
        url = (
            path.replace("{jid}", "nonexistent")
            .replace("{cid}", "nonexistent")
            .replace("{pid}", "1")
        )

        no_key = client.request(method, url)
        assert no_key.status_code == 401, (
            f"{method} {url} without key returned {no_key.status_code}"
        )
        assert _error_code(no_key) == "invalid_key"
        assert no_key.headers.get("X-ClipGrid-Api-Version") == "1"

        wrong = client.request(
            method,
            url,
            headers={"Authorization": f"Bearer {wrong_scope_key['secret']}"},
        )
        assert wrong.status_code == 403, (
            f"{method} {url} with wrong scope returned {wrong.status_code}"
        )
        body = wrong.json()
        assert body["error"]["code"] == "insufficient_scope"
        assert body["error"]["required_scope"] == required_scope
        assert wrong.headers.get("X-ClipGrid-Api-Version") == "1"
