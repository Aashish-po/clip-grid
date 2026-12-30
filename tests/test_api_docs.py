"""Tests for OpenAPI docs gating and /api/v1 deprecation headers ."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import DEFAULT_SUNSET, DeprecationMiddleware, deprecation_headers

ROOT = Path(__file__).resolve().parent.parent


def _probe_server_docs(
    api_docs: str,
    api_enabled: str,
) -> dict[str, Any]:
    """Import app.server in a clean subprocess with the given flags and probe doc routes."""
    script = """
import json
from fastapi.testclient import TestClient
from app import db, server

db.init()

client = TestClient(server.app, base_url="http://127.0.0.1")
out = {}
for path in ("/api/v1/openapi.json", "/api/v1/docs", "/api/v1/redoc"):
    resp = client.get(path)
    entry = {"status": resp.status_code, "content_type": resp.headers.get("content-type", "")}
    if path.endswith("openapi.json") and resp.status_code == 200:
        entry["body"] = resp.json()
    out[path] = entry
print(json.dumps(out))
"""
    with tempfile.TemporaryDirectory(prefix="clipgrid-docs-test-") as tmpdir:
        env = {
            **os.environ,
            "CLIPGRID_DATA": tmpdir,
            "CLIPGRID_ACCOUNTS": "0",
            "CLIPGRID_API": api_enabled,
            "CLIPGRID_API_DOCS": api_docs,
            "CLIPGRID_FETCH_MODEL": "0",
            "PYTHONPATH": str(ROOT),
        }
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
    assert proc.returncode == 0, f"subprocess failed:\n{proc.stdout}\n{proc.stderr}"
    return dict(json.loads(proc.stdout.strip().splitlines()[-1]))


def test_api_docs_disabled_returns_404() -> None:
    result = _probe_server_docs(api_docs="0", api_enabled="0")
    assert result["/api/v1/openapi.json"]["status"] == 404
    assert result["/api/v1/docs"]["status"] == 404
    assert result["/api/v1/redoc"]["status"] == 404


def test_api_docs_enabled_serves_valid_openapi() -> None:
    result = _probe_server_docs(api_docs="1", api_enabled="1")

    openapi = result["/api/v1/openapi.json"]
    assert openapi["status"] == 200
    assert "application/json" in openapi["content_type"]

    spec = openapi["body"]
    assert isinstance(spec, dict)
    assert str(spec.get("openapi", "")).startswith("3.")
    assert spec.get("info", {}).get("title") == "ClipGrid"
    paths = spec.get("paths", {})
    assert isinstance(paths, dict)
    assert any(p.startswith("/api/v1/") for p in paths)

    assert result["/api/v1/docs"]["status"] == 200
    assert result["/api/v1/redoc"]["status"] == 200


def test_deprecation_headers_helper() -> None:
    headers = dict(deprecation_headers("Wed, 30 Jun 2027 00:00:00 GMT"))
    assert headers[b"deprecation"] == b"true"
    assert headers[b"sunset"] == b"Wed, 30 Jun 2027 00:00:00 GMT"


def test_deprecation_middleware_emits_headers_for_deprecated_routes() -> None:
    sunset_exact = "Wed, 30 Jun 2027 00:00:00 GMT"
    sunset_prefix = "Fri, 31 Dec 2027 00:00:00 GMT"

    app = FastAPI()
    app.add_middleware(
        DeprecationMiddleware,
        prefix="/api/v1",
        routes={
            "/api/v1/old": sunset_exact,
            "/api/v1/legacy/": sunset_prefix,
        },
    )

    @app.get("/api/v1/old")
    def old_route() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/legacy/items")
    def legacy_items() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/current")
    def current_route() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/other/old")
    def other_route() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)

    r_old = client.get("/api/v1/old")
    assert r_old.status_code == 200
    assert r_old.headers.get("deprecation") == "true"
    assert r_old.headers.get("sunset") == sunset_exact

    r_legacy = client.get("/api/v1/legacy/items")
    assert r_legacy.status_code == 200
    assert r_legacy.headers.get("deprecation") == "true"
    assert r_legacy.headers.get("sunset") == sunset_prefix

    r_current = client.get("/api/v1/current")
    assert r_current.status_code == 200
    assert "deprecation" not in r_current.headers
    assert "sunset" not in r_current.headers

    r_other = client.get("/other/old")
    assert r_other.status_code == 200
    assert "deprecation" not in r_other.headers
    assert "sunset" not in r_other.headers


def test_default_sunset_is_http_date() -> None:
    assert DEFAULT_SUNSET.endswith(" GMT")
    assert "," in DEFAULT_SUNSET
