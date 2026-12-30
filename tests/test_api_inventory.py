"""Parity and classification tests for api/route-inventory.json ."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "api" / "route-inventory.json"
VALID_KINDS = {"public_api", "internal_api", "auth", "admin", "html", "media"}
PUBLIC_PREFIXES = (
    "/api/jobs",
    "/api/clips",
    "/api/creators",
    "/api/schedule",
    "/api/templates",
    "/api/usage",
    "/api/sources",
)


def _walk_routes(routes: Iterable[Any]) -> list[Any]:
    """Recursively collect route objects with a `path` attr, descending into `_IncludedRouter`."""
    found: list[Any] = []
    for route in routes:
        original_router = getattr(route, "original_router", None)
        if type(route).__name__ == "_IncludedRouter" or original_router is not None:
            if original_router is not None:
                found.extend(_walk_routes(original_router.routes))
        elif hasattr(route, "path"):
            found.append(route)
    return found


def _load_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def test_manifest_matches_runtime_route_count():
    from app import server

    manifest = _load_manifest()
    runtime_routes = _walk_routes(server.fastapi_app.routes)

    assert manifest["count"] == len(manifest["routes"])
    assert manifest["count"] == len(runtime_routes)


def test_every_route_has_exactly_one_valid_kind():
    manifest = _load_manifest()
    routes = manifest["routes"]
    assert routes, "route inventory should not be empty"

    for route in routes:
        kind = route.get("kind")
        assert isinstance(kind, str) and kind in VALID_KINDS, (
            f"invalid or missing kind {kind!r} for {route.get('method')} {route.get('path')}"
        )


def test_public_api_classification_rules():
    manifest = _load_manifest()
    routes = manifest["routes"]
    by_key = {(r["method"], r["path"]): r["kind"] for r in routes}

    # Every public_api route must sit under one of the spec §4.3.1 prefixes.
    for route in routes:
        if route["kind"] == "public_api":
            path = route["path"]
            assert any(
                path == prefix or path.startswith(prefix + "/")
                for prefix in PUBLIC_PREFIXES
            ), f"unexpected public_api route: {route['method']} {path}"

    # Specific boundary / override rules.
    assert by_key[("GET", "/api/creator-profiles")] == "internal_api"
    assert by_key[("POST", "/api/creator-profiles")] == "internal_api"
    assert by_key[("PUT", "/api/creator-profiles/{cid}")] == "internal_api"
    assert by_key[("DELETE", "/api/creator-profiles/{cid}")] == "internal_api"

    assert by_key[("GET", "/api/creators/{cid}/avatar")] == "media"

    assert by_key[("GET", "/api/jobs/{jid}/stages")] == "internal_api"
    assert by_key[("DELETE", "/api/jobs/{jid}/stages")] == "internal_api"

    assert by_key[("POST", "/api/jobs/{jid}/clips/{cid}/post")] == "public_api"
