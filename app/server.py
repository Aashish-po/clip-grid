"""Assemble the FastAPI application.

Shared middleware runs before requests reach the page routers, keeping request
limits and user context consistent across features.
Gate checks sign-in, request rates and payload sizes for the frontend and API.
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# The desktop icon launches pythonw, whose std streams are None; logging and
# uvicorn setup assume real streams and the server died before serving.
# Give them a discard target before any app module configures logging.
if sys.stdout is None:
    # Intentionally not a context manager: this handle replaces sys.stdout for the
    # lifetime of the process and must remain open.
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
if sys.stderr is None:
    # Intentionally not a context manager: this handle replaces sys.stderr for the
    # lifetime of the process and must remain open.
    sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115

import anyio.to_thread
import sqlalchemy as sa
import uvicorn
from fastapi import (
    FastAPI,
    HTTPException,
    Request,
)
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)


def _apply_launch_arguments() -> None:
    parser = argparse.ArgumentParser(
        description="Run the ClipGrid server.", allow_abbrev=False
    )
    parser.add_argument("--port", type=int)
    parser.add_argument("--data")
    parser.add_argument("--models")
    parser.add_argument("--open-browser", action="store_true")
    args, _ = parser.parse_known_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    for name in ("port", "data", "models"):
        value = getattr(args, name)
        if value is not None:
            os.environ[f"CLIPGRID_{name.upper()}"] = str(value)
    if args.open_browser:
        os.environ["CLIPGRID_OPEN_BROWSER"] = "1"


# Config resolves storage and the database URL on the first app import.
if __name__ == "__main__":
    _apply_launch_arguments()


from . import (
    accounts,
    auth,
    config,
    creators,
    ctx,
    db,
    jobs,
    launch,
    live,
    load,
    logging_redaction,
    posting,
    profiles,
    render,
    shortcut,
    skip_ad,
    transcribe,
    updates,
    usage,
)
from . import tools as _tools
from .api_contracts import ContractHTTPError, _job_or_404
from .http_helpers import (
    _PROXY_CIDRS,
    _admin,
    _creator_rows,
    _ip,
    _me,
    _on_this_computer,
    _trust_proxy,
)
from .routers import admin as admin_router
from .routers import campaigns as campaigns_router
from .routers import creators as creators_router
from .routers import dashboard as dashboard_router
from .routers import discover as discover_router
from .routers import inbox as inbox_router
from .routers import interop as interop_router
from .routers import landing as landing_router
from .routers import legal as legal_router
from .routers import library, scheduler
from .routers import live_console as live_router
from .routers import login as login_router
from .routers import logout as logout_router
from .routers import not_found as not_found_router
from .routers import reset as reset_router
from .routers import settings as settings_router
from .routers import signup as signup_router
from .routers import studio as studio_router
from .spa import _check_etag, _etag_for, ui

logger = logging.getLogger(__name__)


def _quiet(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print(f"  {e}", flush=True)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize thread pool limits, database schema, background workers, and models on startup."""
    jobs_path = Path(__file__).resolve().parent / "jobs.py"
    logger.info("jobs.py loaded: %s mtime=%s", jobs_path, os.path.getmtime(jobs_path))

    request_threads = max(1, int(config.env("CLIPGRID_REQUEST_THREADS") or "64"))
    anyio.to_thread.current_default_thread_limiter().total_tokens = request_threads

    db.init()
    uploads_dir = config.TMP_DIR / "uploads"
    if uploads_dir.is_dir():
        for f in uploads_dir.iterdir():
            if f.is_file():
                with contextlib.suppress(OSError):
                    f.unlink()

    render.install_fonts()
    if _tools.missing():
        print("\n  " + _tools.HELP + "\n", flush=True)

    if not transcribe.REMOTE and config.env("CLIPGRID_FETCH_MODEL", "1") != "0":
        from . import fetch_model

        threading.Thread(
            target=lambda: _quiet(fetch_model.ensure),
            name="fetch-model",
            daemon=True,
        ).start()

    jobs.start()
    live.start()
    posting.start()

    threading.Thread(
        target=lambda: _quiet(skip_ad.ensure),
        name="skip-ad-ensure",
        daemon=True,
    ).start()
    updates.start()

    if config.API_WEBHOOKS:

        def _webhook_worker() -> None:
            from .api import webhooks as _webhooks

            while True:
                try:
                    _webhooks.run_due()
                except Exception:
                    logger.debug("webhook worker tick raised", exc_info=True)
                time.sleep(2)

        threading.Thread(
            target=_webhook_worker,
            name="webhook-worker",
            daemon=True,
        ).start()

    if config.API or config.MCP:

        def _api_sweeps() -> None:
            from .api import idempotency
            from .mcp import credits

            while True:
                try:
                    idempotency.sweep()
                    credits.reap_expired()
                except Exception:
                    logger.debug("api sweep tick raised", exc_info=True)
                time.sleep(60)

        threading.Thread(
            target=_api_sweeps,
            name="api-sweeps",
            daemon=True,
        ).start()

    yield

    jobs.shutdown()
    live.shutdown()
    posting.shutdown()

    proxy_client = getattr(live_router, "_proxy_client", None)
    if proxy_client is not None:
        with contextlib.suppress(Exception):
            await proxy_client.aclose()


_API_DOCS_URL = f"{config.API_V1_PREFIX}/docs" if config.API_DOCS else None
_API_REDOC_URL = f"{config.API_V1_PREFIX}/redoc" if config.API_DOCS else None
_API_OPENAPI_URL = f"{config.API_V1_PREFIX}/openapi.json" if config.API_DOCS else None

fastapi_app = FastAPI(
    title="ClipGrid",
    docs_url=_API_DOCS_URL,
    redoc_url=_API_REDOC_URL,
    openapi_url=_API_OPENAPI_URL,
    lifespan=_lifespan,
)

# Wire secret-redacting logging and FastAPI audit middleware before routes
# are registered so Uvicorn, FastAPI, httpx, and httpcore all inherit redaction.
logging_redaction.install_logging_security(fastapi_app)

if config.API:
    from .api import api_router as _api_router
    from .api import errors as _api_errors
    from .api.v1 import DeprecationMiddleware as _V1DeprecationMiddleware

    fastapi_app.add_exception_handler(
        _api_errors.ApiError,
        _api_errors.api_error_handler,
    )
    fastapi_app.include_router(_api_router)
    fastapi_app.add_middleware(_V1DeprecationMiddleware)

if config.MCP:
    from .mcp.server import router as _mcp_router

    fastapi_app.include_router(_mcp_router)


@fastapi_app.exception_handler(ContractHTTPError)
async def _contract_error_response(
    _request: Request, error: ContractHTTPError
) -> JSONResponse:
    content: dict[str, Any] = {"code": error.code, "detail": error.detail}
    if error.meta is not None:
        content["meta"] = error.meta
    return JSONResponse(status_code=error.status, content=content)


OPEN = (
    "/api/auth/",
    "/logout",
    "/pub/",
    "/api/public",
    "/api/legal/",
    "/auth/google/",
    "/auth/github/",
    "/auth/apple/",
    "/auth/verify",
    "/brand/",
    "/assets/",
    "/healthz",
    "/favicon.ico",
    "/robots.txt",
    "/sitemap.xml",
)
# Local GET polls exempt from the per-user rate limit in Gate.
_POLLING_PREFIXES = (
    "/api/jobs",
    "/api/library",
    "/api/inbox",
    "/api/sync",
    "/api/status",
    "/api/live/streams",
    "/api/creators",
    "/api/schedule",
    "/api/ai",
)
PAGES = {
    "/": "landing.html",
    "/login": "auth.html",
    "/signup": "auth.html",
    "/reset": "reset.html",
    "/privacy": "legal.html",
    "/terms": "legal.html",
    "/acceptable-use": "legal.html",
}
ASSET_MEDIA_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".json": "application/json",
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
    "frame-src https://player.twitch.tv https://www.youtube-nocookie.com https://player.kick.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com https://github.com https://appleid.apple.com"
)

BOOT = f"{int(time.time()) % 100000:x}"

_SAFE_FILENAME_RE = re.compile(r"^[\w.\-]{1,200}$")


# ================================================================ the gate: who is asking


class Gate:
    """Runs before every request: finds the signed-in user, blocks cross-site form posts, caps upload size."""

    def __init__(self, inner_app: Any) -> None:
        self.inner = inner_app

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Any],
        send: Callable[[Any], Any],
    ) -> None:

        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return

        req = Request(scope)
        path, method = req.url.path, scope["method"]

        _bearer = (req.headers.get("authorization") or "").strip()
        _is_bearer = (
            _bearer[:7].lower() == "bearer " and bool(_bearer[7:].strip())
        ) or bool((req.headers.get("x-api-key") or "").strip())
        _has_cookie = bool(req.cookies.get(auth.COOKIE, ""))
        if _is_bearer and path.startswith(config.API_V1_PREFIX):
            if _has_cookie:
                resp = JSONResponse(
                    {
                        "error": {
                            "code": "invalid_key",
                            "message": "Use either a session cookie or an API key, not both.",
                        }
                    },
                    status_code=401,
                    headers={
                        "Cache-Control": "private, no-store",
                        "X-ClipGrid-Api-Version": "1",
                    },
                )
                await resp(scope, receive, send)
                return

            async def v1_send(message: Any) -> None:
                if message["type"] == "http.response.start":
                    h = message.setdefault("headers", [])
                    if not any(
                        name.lower() == b"x-clipgrid-api-version" for name, _ in h
                    ):
                        h.append((b"x-clipgrid-api-version", b"1"))
                await send(message)

            token = ctx._uid.set(None)
            try:
                await self.inner(scope, receive, v1_send)
            finally:
                ctx._uid.reset(token)
            return

        if not config.ACCOUNTS and path == "/":
            root_redirect: Response = RedirectResponse("/app", status_code=303)
            await root_redirect(scope, receive, send)
            return

        async def deny(status: int, msg: str, redirect: str | None = None) -> None:
            no_keep = {"Cache-Control": "private, no-store"}
            denied_resp: Response = (
                RedirectResponse(redirect, 303, headers=no_keep)
                if redirect
                else JSONResponse({"detail": msg}, status, headers=no_keep)
            )
            await denied_resp(scope, receive, send)

        if method not in ("GET", "HEAD", "OPTIONS"):
            if not _from_here(req):
                await deny(403, "Cross-site requests are not allowed.")
                return
            piece = method == "PUT" and path.startswith("/api/upload/")
            if path == "/api/upload" or piece:
                limit_mb = (
                    min(config.MAX_UPLOAD_MB, config.UPLOAD_PART_MB)
                    if piece
                    else config.MAX_UPLOAD_MB
                )
                cap = (limit_mb + 8) * 1024 * 1024
            elif (
                path.startswith("/api/campaigns/")
                and path.endswith("/logo")
                and method == "POST"
            ):
                cap = (config.MAX_LOGO_MB + 8) * 1024 * 1024
            elif (
                path.startswith("/api/campaigns/")
                and path.endswith("/submissions")
                and method == "POST"
            ):
                cap = (config.MAX_CLIP_MB + 8) * 1024 * 1024
            else:
                cap = 256 * 1024
            try:
                if int(req.headers.get("content-length") or 0) > cap:
                    await deny(
                        413,
                        f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB."
                        if path == "/api/upload"
                        else "That request is too large.",
                    )
                    return
            except ValueError:
                await deny(400, "Bad request.")
                return
            seen, inner_receive = 0, receive

            async def http_receive() -> Any:
                nonlocal seen
                m = await inner_receive()
                if m["type"] == "http.request":
                    seen += len(m.get("body", b""))
                    if seen > cap:
                        raise HTTPException(413, "That request is too large.")
                return m

            receive = http_receive

        is_open = (
            path in PAGES
            or any(path.startswith(p) for p in OPEN)
            or (config.API and path.startswith(config.API_V1_PREFIX))
            or (config.MCP and path.startswith(config.API_V1_PREFIX + "/mcp"))
        )
        admin_area = path == "/admin" or path.startswith(("/admin/", "/api/admin/"))
        host = (req.headers.get("host") or "").lower()
        if host and not _host_ok(host):
            await deny(403, "That address is not ours.")
            return
        if config.ACCOUNTS:
            cookie = req.cookies.get(auth.COOKIE, "")
            user = auth.user_for(cookie, fresh=admin_area) if cookie else None
        else:
            user = auth.local_user()

        if admin_area:
            if not user or not user.is_admin:
                await deny(404, "Not Found")
                return
            if method not in ("GET", "HEAD", "OPTIONS") and not _from_here(
                req, must_say=True
            ):
                await deny(403, "Cross-site requests are not allowed.")
                return

        scope.setdefault("state", {})["user"] = user
        ctx.set_uid(user.id if user else None)

        local_hosts = {"127.0.0.1", "::1", "localhost"}
        is_local_poll = (
            (_ip(req) in local_hosts)
            and method in ("GET", "HEAD")
            and path.startswith(_POLLING_PREFIXES)
        )

        if user and not admin_area and not is_local_poll:
            if not path.startswith("/api/auth/") and path != "/api/discover/img":
                try:
                    ui_read = method in ("GET", "HEAD") and (
                        path in PAGES
                        or path in ("/app", "/favicon.ico")
                        or path.startswith(("/app/", "/assets/", "/brand/"))
                    )
                    if ui_read:
                        auth.throttle(f"gate:ui:user:{user.id}", 600, 60)
                        auth.throttle(f"gate:ui:ip:{_ip(req)}", 6000, 60)
                    else:
                        auth.throttle(f"gate:user:{user.id}", 60, 60)
                        auth.throttle(f"gate:ip:{_ip(req)}", 600, 60)
                except auth.AuthError:
                    await deny(429, "Too many requests. Wait a moment.")
                    return
        elif not user and not is_open:
            if path == "/app" or path.startswith("/app/"):
                await deny(401, "", redirect="/login")
                return
            await deny(401, "Please sign in.")
            return
        elif user and path in ("/login", "/signup"):
            await deny(303, "", redirect="/app")
            return

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                if not any(name.lower() == b"referrer-policy" for name, _ in h):
                    h.append((b"referrer-policy", b"strict-origin-when-cross-origin"))
                if path.startswith(config.API_V1_PREFIX) and not any(
                    name.lower() == b"x-clipgrid-api-version" for name, _ in h
                ):
                    h.append((b"x-clipgrid-api-version", b"1"))
                h += [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"content-security-policy", CSP.encode()),
                    (
                        b"permissions-policy",
                        b"camera=(), microphone=(), geolocation=()",
                    ),
                ]
                if config.HTTPS:
                    h.append(
                        (
                            b"strict-transport-security",
                            b"max-age=31536000; includeSubDomains",
                        )
                    )
            await send(message)

        token = ctx._uid.set(user.id if user else None)
        try:
            await self.inner(scope, receive, send_with_headers)
        except Exception:  # noqa: BLE001
            try:
                err_resp = JSONResponse(
                    {"detail": "Internal server error"},
                    500,
                    headers={"Cache-Control": "private, no-store"},
                )
                await err_resp(scope, receive, send)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception in Gate error response: %s", exc)
        finally:
            ctx._uid.reset(token)


def _from_here(req: Request, must_say: bool = False) -> bool:
    if (req.headers.get("sec-fetch-site") or "").lower() == "same-origin":
        return True
    origin = (req.headers.get("origin") or "").rstrip("/").lower()
    if not origin:
        return not must_say
    return (
        urlparse(origin).netloc == (req.headers.get("host") or "").lower()
        or origin == config.PUBLIC_URL.lower()
    )


def _host_ok(host: str) -> bool:
    """Check if the Host header is acceptable."""
    if host.startswith("["):
        end = host.find("]")
        name = host[1:end] if end > 0 else host.lstrip("[")
    else:
        name = host.split(":")[0]
    pub_host = (urlparse(config.PUBLIC_URL).hostname or "").lower()
    if pub_host and name == pub_host:
        return True
    if name in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(name)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return name in ("localhost", "127.0.0.1", "::1")


# ---------------------------------------------------------------- Clipgrid as an app: an icon to open it, and closing it
def _nothing_running() -> bool:
    return jobs.running_now() == 0 and len(live.active()) == 0


def _own_computer(request: Request) -> None:
    _admin(request)
    if (
        config.ACCOUNTS
        or not _on_this_computer(request)
        or Path("/.dockerenv").exists()
    ):
        raise HTTPException(409, "This only works on the computer Clipgrid runs on.")


_server: uvicorn.Server | None = None
_instance_id = uuid.uuid4().hex
_restart_requested = False
_update_lock = threading.Lock()


def _quit_reason() -> str:
    if not _nothing_running() or updates.installing():
        return "Wait for active jobs, recordings and updates to finish before quitting."
    if _server is None or _server.should_exit:
        return "Close ClipGrid from the process that started it."
    return ""


@fastapi_app.get("/api/app/capabilities")
def app_capabilities(request: Request) -> dict[str, Any]:
    try:
        _own_computer(request)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return {"launch": False, "quit": False, "reason": exc.detail}
    reason = _quit_reason()
    return {"launch": True, "quit": not reason, "reason": reason}


@fastapi_app.post("/api/app/launch")
def app_launch(request: Request) -> dict[str, Any]:
    _own_computer(request)
    try:
        made = launch.create(config.PORT)
        if not made:
            raise RuntimeError("No shortcut location was returned.")
        return {"made": made}
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        logger.exception("Could not create ClipGrid shortcut")
        raise HTTPException(500, "ClipGrid couldn't create the shortcut.") from e


@fastapi_app.post("/api/app/quit")
def app_quit(request: Request) -> dict[str, Any]:
    _own_computer(request)
    server = _server
    reason = _quit_reason()
    if reason or server is None:
        raise HTTPException(409, reason)
    server.should_exit = True
    return {"ok": True}


# ================================================================ pages


@fastapi_app.get("/robots.txt")
def robots() -> Response:
    return Response(
        "User-agent: *\nAllow: /\nDisallow: /app\nDisallow: /api/\nDisallow: /auth/\nDisallow: /reset\nDisallow: /media/\n"
        f"\nSitemap: {config.PUBLIC_URL}/sitemap.xml\n",
        media_type="text/plain",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@fastapi_app.get("/sitemap.xml")
def sitemap() -> Response:
    day = time.strftime("%Y-%m-%d")
    pages = [
        ("/", "1.0", "weekly"),
        ("/signup", "0.8", "monthly"),
        ("/login", "0.4", "monthly"),
        ("/terms", "0.3", "yearly"),
        ("/privacy", "0.3", "yearly"),
        ("/acceptable-use", "0.2", "yearly"),
        ("/cookie", "0.2", "yearly"),
        ("/dmca", "0.2", "yearly"),
        ("/data-deletion", "0.2", "yearly"),
    ]
    body = "".join(
        f"<url><loc>{config.PUBLIC_URL}{u}</loc><lastmod>{day}</lastmod><changefreq>{c}</changefreq>"
        f"<priority>{p}</priority></url>"
        for u, p, c in pages
    )
    return Response(
        '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + body
        + "</urlset>",
        media_type="application/xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@fastapi_app.get("/healthz")
def healthz(response: Response) -> dict[str, Any]:
    response.headers["X-ClipGrid"] = "1"
    with db.engine.connect() as c:
        c.execute(sa.text("select 1"))
    return {"ok": True}


def _direct_file(directory: Path, name: str) -> Path | None:
    """Select an existing file by exact name without following links."""
    try:
        if directory.resolve() != directory:
            return None
        for entry in directory.iterdir():
            if entry.name == name and not entry.is_symlink() and entry.is_file():
                return entry
    except OSError:
        return None
    return None


def _static_suffix(name: str) -> str:
    stem, _, extension = name.rpartition(".")
    if not stem or not all(c.isalnum() or c in "_.-" for c in stem):
        return ""
    return "." + extension


@fastapi_app.get("/brand/{name}")
def brand(request: Request, name: str) -> Response:
    candidate = _direct_file(ui.resolve() / "brand", name)
    allowed = {".svg", ".png", ".ico", ".webp", ".jpg", ".jpeg", ".mp4"}
    if candidate is None or _static_suffix(name) not in allowed:
        return Response(status_code=404, headers={"Cache-Control": "private, no-store"})
    etag = _etag_for(candidate)
    if (resp := _check_etag(request, etag)) is not None:
        return resp
    headers = {"Cache-Control": "public, max-age=604800, stale-while-revalidate=86400"}
    if etag:
        headers["ETag"] = etag
    return FileResponse(candidate, headers=headers)


@fastapi_app.get("/assets/{name}")
def asset(request: Request, name: str) -> Response:
    candidate = _direct_file(ui.resolve() / "assets", name)
    suffix = _static_suffix(name)
    if suffix not in ASSET_MEDIA_TYPES or candidate is None:
        return Response(status_code=404, headers={"Cache-Control": "private, no-store"})
    etag = _etag_for(candidate)
    if (resp := _check_etag(request, etag)) is not None:
        return resp
    media_type = ASSET_MEDIA_TYPES[suffix]
    headers = {"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"}
    if etag:
        headers["ETag"] = etag
    return FileResponse(candidate, media_type=media_type, headers=headers)


@fastapi_app.get("/favicon.ico")
def favicon() -> RedirectResponse:
    return RedirectResponse("/assets/favicon.svg", 308)


# ================================================================ sign up, sign in


@fastapi_app.get("/api/public")
def public_config() -> dict[str, Any]:
    from . import mailer

    return {
        "google": auth.google_ready(),
        "github": auth.github_ready(),
        "apple": auth.apple_ready(),
        "mail": mailer.ready(),
        "verify_email": config.VERIFY_EMAIL,
    }


@fastapi_app.get("/api/auth/me")
def me(request: Request) -> dict[str, Any]:
    user = _me(request)
    return {"user": auth.public(user) if user else None}


# ================================================================ app status


@fastapi_app.get("/api/status")
def status(request: Request) -> JSONResponse:
    from . import notices

    me_ = _me(request) or auth.local_user()
    settings_data = accounts.settings()
    result: dict[str, Any] = {
        "user": auth.public(me_),
        "update": updates.latest() if me_.is_admin else None,
        "accounts": config.ACCOUNTS,
        "disk_full": load.disk_full(),
        "no_ffmpeg": bool(_tools.missing()),
        "links": {"repo": config.REPO_URL, "follow": config.FOLLOW_URL},
        "ai": usage.brief(),
        "unread": notices.unread(),
        "tour": not bool(settings_data.get("tour_done")),
        "youtube": accounts.youtube_ready(),
        "connect": {p: accounts.can_connect(p) for p in accounts.PLATFORM_NAMES},
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "max_logo_mb": config.MAX_LOGO_MB,
        "max_clip_mb": config.MAX_CLIP_MB,
        "features": {
            "discover": config.DISCOVER,
            "campaigns": config.CAMPAIGNS,
            "campaigns_v2": config.CAMPAIGNS_V2,
        },
        "upload_part_mb": config.UPLOAD_PART_MB,
        "max_batch": config.MAX_ACTIVE_JOBS_PER_USER,
        "styles": {k: v["label"] for k, v in render.STYLES.items()},
        "layouts": render.LAYOUTS,
        "speech": _speech_brief(),
    }
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _speech_brief() -> dict[str, Any]:
    from . import fetch_model

    return {
        k: {"label": m[0], "size_mb": m[3], "state": fetch_model.status(k)}
        for k, m in fetch_model.MODELS.items()
    }


def _sync_token() -> str:
    if ctx.uid_or_none() is None:
        return f"{BOOT}.0.0"
    return f"{BOOT}.{ctx.version()}.{jobs.queue_epoch() if jobs.busy_count() else 0}"


def _sync_unchanged(v: str) -> dict[str, Any] | None:
    if not v or v != _sync_token():
        return None
    mem = getattr(creators, "_mem", None)
    if not isinstance(mem, dict):
        return None
    mine = mem.get(ctx.uid())
    if not isinstance(mine, dict):
        return None
    for c in list(mine.values()):
        if isinstance(c, dict) and profiles.needs_refresh(c):
            cid = c.get("id")
            if cid:
                profiles.refresh(cid)
    return {"v": v}


@fastapi_app.get("/api/sync")
def sync(v: str = "") -> dict[str, Any]:
    token = _sync_token()
    if v == token:
        return _sync_unchanged(v) or {"v": token}
    from . import notices

    return {
        "v": token,
        "jobs": [jobs.public(j) for j in jobs.list_jobs()],
        "creators": _creator_rows(),
        "accounts": accounts.list_accounts(),
        "ai": usage.brief(),
        "unread": notices.unread(),
    }


# ================================================================ media / clips


@fastapi_app.get("/media/{job_id}/{filename}")
def serve_media(job_id: str, filename: str, download: str = "") -> FileResponse:
    filename = os.path.basename(filename)
    if not _SAFE_FILENAME_RE.fullmatch(filename) or filename in (".", ".."):
        raise HTTPException(400, "Invalid filename")
    job = _job_or_404(job_id)
    clip = next(
        (
            c
            for c in job["clips"]
            if c.get("file") == filename
            or c.get("cover") == filename
            or filename in (c.get("variants") or {}).values()
        ),
        None,
    )
    if not clip:
        raise HTTPException(404, "No such clip")
    is_cover = clip.get("cover") == filename and clip.get("file") != filename
    base_dir = Path(job["dir"]).resolve()
    resolved = _direct_file(base_dir, filename) or _direct_file(
        base_dir / "clips", filename
    )
    if not resolved:
        raise HTTPException(404, "File not found")
    if is_cover:
        return FileResponse(resolved, media_type="image/jpeg")
    if download:
        title = clip.get("title") or clip.get("id") or filename
        ext = resolved.suffix or ".mp4"
        dl_name = f"{title}{ext}" if not title.endswith(ext) else title
        dl_name = re.sub(r"[^\w\s.\-]", "", dl_name[:200])[:200]
        return FileResponse(resolved, filename=dl_name, media_type="video/mp4")
    return FileResponse(resolved, media_type="video/mp4")


@fastapi_app.get("/api/jobs/{job_id}/clips/{clip_id}/subtitle")
def subtitle_sidecar(job_id: str, clip_id: str, format: str = "srt") -> Response:
    """Generate an SRT or VTT subtitle sidecar for a clip on demand."""
    from app.interop.subtitles import export_subtitles

    if format not in ("srt", "vtt"):
        raise HTTPException(400, "format must be srt or vtt")
    job = _job_or_404(job_id)
    clip = next((c for c in job.get("clips", []) if c.get("id") == clip_id), None)
    if clip is None:
        raise HTTPException(404, "No such clip")
    text = export_subtitles(job=job, clip=clip, fmt=format)
    media_type = (
        "text/vtt; charset=utf-8" if format == "vtt" else "text/plain; charset=utf-8"
    )
    name = re.sub(r"[^\w\s.\-]", "", f"{clip.get('title') or clip_id}.{format}"[:200])[
        :200
    ]
    from urllib.parse import quote

    ascii_name = (
        name.encode("ascii", "ignore").decode("ascii").strip() or f"{clip_id}.{format}"
    )
    ascii_name = ascii_name.replace('"', "")
    utf8_name = quote(name, safe="")
    disposition = (
        f'attachment; filename="{ascii_name}"'
        if ascii_name == name
        else f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"
    )
    from urllib.parse import quote

    ascii_name = (
        name.encode("ascii", "ignore").decode("ascii").strip() or f"{clip_id}.{format}"
    )
    ascii_name = ascii_name.replace('"', "")
    utf8_name = quote(name, safe="")
    disposition = (
        f'attachment; filename="{ascii_name}"'
        if ascii_name == name
        else f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"
    )
    return Response(
        content=text,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )


@fastapi_app.get("/pub/{token}.mp4")
def public_clip(token: str) -> FileResponse:
    """A clip for a platform to fetch while posting it: one clip, one hour, signed (see accounts.clip_link)."""
    got = accounts.read_clip_link(token)
    if not got:
        raise HTTPException(404)
    uid, job_id, name = got
    if not _SAFE_FILENAME_RE.fullmatch(name) or name in (".", ".."):
        raise HTTPException(400, "Invalid filename")
    with ctx.as_user(uid):
        job = jobs.get(job_id) if re.fullmatch(r"[\w\-]{8,60}", job_id) else None
        if not job:
            raise HTTPException(404)
        f = _direct_file(Path(job["dir"]).resolve() / "clips", name)
    if f is None:
        raise HTTPException(404)
    return FileResponse(
        f, media_type="video/mp4", headers={"Cache-Control": "private, no-store"}
    )


@fastapi_app.get("/api/notifications")
def notifications_list() -> dict[str, Any]:
    from . import notices

    res: dict[str, Any] = notices.mine()
    return res


@fastapi_app.post("/api/notifications/read")
def notifications_read() -> dict[str, bool]:
    from . import notices

    notices.read_all()
    return {"ok": True}


@fastapi_app.get("/api/system/version")
def system_version(request: Request) -> dict[str, Any]:
    _admin(request)
    return {
        **updates.version(),
        "instance_id": _instance_id,
        "can_restart": _server is not None,
    }


def _check_update_idle() -> None:
    if not _nothing_running() or jobs.waiting_total():
        raise HTTPException(
            409, "Wait for jobs and recordings to finish, then retry the update."
        )
    with db.engine.connect() as conn:
        if (
            conn.scalar(
                sa.select(db.posts.c.id)
                .where(db.posts.c.state.in_([posting.UPLOADING, posting.PROCESSING]))
                .limit(1)
            )
            is not None
        ):
            raise HTTPException(
                409, "Wait for publishing to finish, then retry the update."
            )


@fastapi_app.post("/api/system/update")
def system_update(request: Request, response: Response) -> dict[str, Any]:
    global _restart_requested
    _admin(request)
    if not _update_lock.acquire(blocking=False):
        raise HTTPException(409, "An update is already running.")
    try:
        server = _server
        if server and server.should_exit:
            raise HTTPException(409, "ClipGrid is shutting down.")
        _check_update_idle()
        result = updates.install()
        ctx.bump()
        _check_update_idle()
        updates.clear_bytecode()
        response.headers["Clear-Site-Data"] = '"cache"'
        if server is None:
            return {
                **result,
                "restart_required": True,
                "message": "Restart ClipGrid from the process that started it, then reload this page.",
            }
        _restart_requested = True
        server.should_exit = True
        return {
            **result,
            "restarting": True,
            "instance_id": _instance_id,
            "message": "Restarting ClipGrid...",
        }
    except updates.UpdateError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        _update_lock.release()


fastapi_app.include_router(live_router.router)
fastapi_app.include_router(creators_router.router)
fastapi_app.include_router(library.router)
fastapi_app.include_router(scheduler.router)
fastapi_app.include_router(dashboard_router.router)
fastapi_app.include_router(inbox_router.router)
fastapi_app.include_router(interop_router.router)
fastapi_app.include_router(studio_router.router)
fastapi_app.include_router(discover_router.router)
fastapi_app.include_router(campaigns_router.router)
fastapi_app.include_router(settings_router.router)
fastapi_app.include_router(admin_router.router)
fastapi_app.include_router(login_router.router)
fastapi_app.include_router(signup_router.router)
fastapi_app.include_router(reset_router.router)
fastapi_app.include_router(logout_router.router)
fastapi_app.include_router(landing_router.router)
fastapi_app.include_router(legal_router.router)
fastapi_app.include_router(not_found_router.router)

app: Any = Gate(fastapi_app)


# ================================================================ main


def main() -> None:
    global _server
    if config.env("CLIPGRID_OPEN_BROWSER") == "1" and shortcut.open_clipgrid_when_ready(
        config.PORT, f"http://{shortcut.loopback()}:{config.PORT}/app"
    ):
        return
    db.init()
    print(f"\n  ClipGrid is running:  {config.PUBLIC_URL}\n", flush=True)
    if not config.ACCOUNTS and (
        config.HTTPS or config.HOST not in ("127.0.0.1", "localhost", "::1")
    ):
        print(
            "  Sign-in is off, so anyone who can reach this address can use ClipGrid and its AI key.\n"
            "  On a server other people can reach, set CLIPGRID_ACCOUNTS=1 in .env.\n",
            flush=True,
        )
    if config.env("CLIPGRID_AUTO_RELOAD") == "1":
        uvicorn.run(
            "app.server:app",
            host=config.HOST,
            port=config.PORT,
            log_level="warning",
            backlog=4096,
            reload=True,
            reload_dirs=[str(config.ROOT / "app")],
            reload_includes=["*.py"],
            proxy_headers=_trust_proxy(),
            forwarded_allow_ips=list(_PROXY_CIDRS),
        )
        return
    settings = uvicorn.Config(
        app,
        host=config.HOST,
        port=config.PORT,
        log_level="warning",
        backlog=4096,
        proxy_headers=_trust_proxy(),
        forwarded_allow_ips=list(_PROXY_CIDRS),
    )
    _server = uvicorn.Server(settings)
    try:
        _server.run()
    finally:
        _server = None
    if _restart_requested:
        env = {**os.environ, "CLIPGRID_OPEN_BROWSER": "0"}
        args = [sys.executable, "-m", "app.server"]
        if os.name == "nt":
            subprocess.Popen(args, env=env)
        else:
            os.execve(sys.executable, args, env)


if __name__ == "__main__":
    main()
