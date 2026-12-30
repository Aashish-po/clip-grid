#!/usr/bin/env python3
"""AST scan to collect every FastAPI route from app/server.py and app/routers/*.py.

This script parses the source statically (it never imports app.server), so a manifest
generator needs no database, model directory or network access.

It emits ``api/route-inventory.json``:

    {
      "generated_from": "app/server.py, app/routers/*.py",
      "count": 125,
      "routes": [ { method, path, endpoint, kind, source, auth, router_target } ]
    }

Usage:
    python scripts/api_inventory.py
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
METHODS = {"get", "post", "put", "delete", "patch"}

# Route-shape rules used to pick a single `kind` for each route (spec §4.3.1).
VALID_KINDS = frozenset(
    {"public_api", "internal_api", "auth", "admin", "html", "media"}
)
_PUBLIC_PREFIXES = (
    "/api/jobs",
    "/api/clips",
    "/api/creators",
    "/api/schedule",
    "/api/templates",
    "/api/usage",
    "/api/sources",
)
_AUTH_PREFIXES = (
    "/api/auth/",
    "/api/account",
    "/oauth/",
    "/auth/",
)
_ADMIN_PREFIXES = ("/api/admin", "/admin")
_HTML_PATHS = {
    "/",
    "/login",
    "/signup",
    "/reset",
    "/privacy",
    "/terms",
    "/acceptable-use",
    "/robots.txt",
    "/sitemap.xml",
    "/healthz",
    "/favicon.ico",
}
_HTML_PREFIXES = ("/app", "/assets/", "/fonts/", "/brand/", "/admin")
_MEDIA_PREFIXES = ("/media/", "/pub/")


def _path_from_call(call: ast.Call) -> str | None:
    """Return the literal first path argument of a decorator call, if any."""
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
    return None


def _router_prefix(tree: ast.AST) -> str:
    """Return the `prefix=` of a module-level APIRouter assignment, if any."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            value = node.value
            if isinstance(value, ast.Call):
                fn = value.func
                name = (
                    fn.id
                    if isinstance(fn, ast.Name)
                    else (fn.attr if isinstance(fn, ast.Attribute) else "")
                )
                if name == "APIRouter":
                    for kw in value.keywords:
                        if (
                            kw.arg == "prefix"
                            and isinstance(kw.value, ast.Constant)
                            and isinstance(kw.value.value, str)
                        ):
                            return kw.value.value
    return ""


def _decorator_records(filepath: Path, rel_name: str) -> list[dict[str, Any]]:
    """Return raw records for every route decorator in one source file."""
    try:
        source = filepath.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []

    prefix = _router_prefix(tree)
    records: list[dict[str, Any]] = []

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            fn = dec.func
            if not isinstance(fn, ast.Attribute) or fn.attr not in METHODS:
                continue
            if not isinstance(fn.value, ast.Name):
                continue
            target = fn.value.id
            if target not in ("fastapi_app", "router"):
                continue
            raw_path = _path_from_call(dec)
            if raw_path is None:
                continue
            full_path = prefix + raw_path if target == "router" else raw_path
            records.append(
                {
                    "method": fn.attr.upper(),
                    "path": full_path,
                    "endpoint": node.name,
                    "source": f"{rel_name}:{node.lineno}",
                    "lineno": node.lineno,
                }
            )
    return records


def _matches_prefix(path: str, prefix: str) -> bool:
    """True when `path` equals `prefix` or sits under `prefix/`."""
    return path == prefix or path.startswith(prefix + "/")


def classify_route_kind(path: str, method: str) -> str:
    """Pick exactly one kind for a route per spec §4.3.1."""
    for prefix in _AUTH_PREFIXES:
        if path.startswith(prefix):
            return "auth"
    for prefix in _ADMIN_PREFIXES:
        if _matches_prefix(path, prefix):
            return "admin"
    if path in _HTML_PATHS:
        return "html"
    for prefix in _HTML_PREFIXES:
        if path.startswith(prefix) or path == prefix:
            return "html"
    for prefix in _MEDIA_PREFIXES:
        if path.startswith(prefix):
            return "media"
    # Byte-serving avatar endpoint is media, not public_api.
    if path.startswith("/api/creators/") and path.endswith("/avatar"):
        return "media"
    # UI pipeline-debug surface is internal_api, not public_api.
    if path.startswith("/api/jobs/") and path.endswith("/stages"):
        return "internal_api"
    # Legacy file-based creator store is internal_api, not public_api.
    if _matches_prefix(path, "/api/creator-profiles"):
        return "internal_api"
    for prefix in _PUBLIC_PREFIXES:
        if _matches_prefix(path, prefix):
            return "public_api"
    return "internal_api"


def _auth_for(kind: str, path: str) -> str:
    """A coarse auth category used by the manifest."""
    if kind in ("html", "media") and path in _HTML_PATHS:
        return "none"
    if path.startswith(("/api/auth/", "/auth/")):
        return "none"
    if path == "/healthz" or path in ("/robots.txt", "/sitemap.xml"):
        return "none"
    return "session"


def main() -> None:
    server_file = ROOT / "app" / "server.py"
    records = _decorator_records(server_file, "app/server.py")

    router_dir = ROOT / "app" / "routers"
    router_files = sorted(p for p in router_dir.glob("*.py") if p.name != "__init__.py")
    for rf in router_files:
        rel = f"app/routers/{rf.name}"
        records.extend(_decorator_records(rf, rel))

    # Deduplicate on (method, path) while preserving order.
    seen: set[tuple[str, str]] = set()
    out_routes: list[dict[str, Any]] = []
    for rec in records:
        key = (rec["method"], rec["path"])
        if key in seen:
            continue
        seen.add(key)
        kind = classify_route_kind(rec["path"], rec["method"])
        assert kind in VALID_KINDS, (
            f"invalid kind {kind!r} for {rec['method']} {rec['path']}"
        )
        out_routes.append(
            {
                "method": rec["method"],
                "path": rec["path"],
                "endpoint": rec["endpoint"],
                "kind": kind,
                "source": rec["source"],
                "auth": _auth_for(kind, rec["path"]),
                "router_target": None,
                "public_scopes": [],
            }
        )

    manifest = {
        "generated_from": "app/server.py, app/routers/*.py",
        "count": len(out_routes),
        "routes": out_routes,
    }

    out_path = ROOT / "api" / "route-inventory.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    by_kind: dict[str, int] = {}
    for r in out_routes:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
    print(f"routes: {len(out_routes)}")
    for k in sorted(by_kind):
        print(f"  {k}: {by_kind[k]}")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
