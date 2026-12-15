"""Serve the built frontend from FastAPI.

Locate the UI bundle, select the page for a route and check whether the
browser already has the current version using its ETag.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import (
    HTTPException,
    Request,
)
from fastapi.responses import (
    FileResponse,
    Response,
)


def _resolve_ui_dir() -> Path:
    """Resolve the built frontend directory (ui/dist), falling back to ui if unbuilt."""
    project_root = Path(__file__).resolve().parent.parent
    dist_dir = project_root / "ui" / "dist"
    if dist_dir.is_dir():
        return dist_dir
    return project_root / "ui"


ui = _resolve_ui_dir()


def _etag_for(path: Path) -> str:
    """Generate an ETag based on file mtime and size."""
    try:
        st = path.stat()
        return f'"{int(st.st_mtime)}-{st.st_size}"'
    except OSError:
        return ""


def _check_etag(request: Request, etag: str) -> Response | None:
    """Check If-None-Match header and return 304 response if it matches."""
    if etag and request.headers.get("if-none-match") == etag:
        return Response(
            status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"}
        )
    return None


def _page(name: str, shared: bool = False) -> FileResponse:
    ui_root = ui.resolve()
    path = (ui_root / name).resolve()
    if not path.is_relative_to(ui_root) or not path.is_file():
        raise HTTPException(
            404, "Frontend bundle not found. Run `npm run build` in ui/."
        )
    etag = _etag_for(path)
    headers = {"Cache-Control": ("public" if shared else "private") + ", no-cache"}
    if etag:
        headers["ETag"] = etag
    return FileResponse(path, headers=headers)


def _spa_fallback(request: Request, shared: bool = False) -> Response:
    """Serve index.html for client-side SPA routes with ETag caching support."""
    ui_root = ui.resolve()
    path = (ui_root / "index.html").resolve()
    if not path.is_relative_to(ui_root) or not path.is_file():
        raise HTTPException(
            404, "index.html not found in ui/dist. Run `npm run build` in ui/."
        )
    etag = _etag_for(path)
    if (resp := _check_etag(request, etag)) is not None:
        return resp
    return _page("index.html", shared=shared)
