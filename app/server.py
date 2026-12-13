"""The web server: the front door of ClipGrid.

Serves the built frontend and answers page requests. Every request passes through the Gate middleware, which decides
who is asking, whether they are asking too fast, and how much they may send. That is where sign-in, rate limits and
the current user meet.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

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

import sqlalchemy as sa
import uvicorn
from fastapi import (
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)

from . import (
    account,
    accounts,
    ai,
    ai_telemetry,
    auth,
    brain,
    campaigns,
    config,
    creators,
    ctx,
    db,
    discover,
    hashtags,
    jobs,
    library,
    live,
    logging_redaction,
    media,
    posting,
    profiles,
    render,
    safe,
    schemas,
    skip_ad,
    stages,
    templates,
    transcribe,
    usage,
)
from . import tools as _tools
from .routers import creators as creators_router
from .routers import live as live_router


def _apply_launch_arguments() -> None:
    parser = argparse.ArgumentParser(description="Run the ClipGrid server.")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data", type=str)
    parser.add_argument("--models", type=str)
    parser.add_argument("--open-browser", action="store_true")
    args, _ = parser.parse_known_args()
    for argument, variable in (
        (args.port, "CLIPGRID_PORT"),
        (args.data, "CLIPGRID_DATA"),
        (args.models, "CLIPGRID_MODELS"),
    ):
        if argument is not None:
            os.environ[variable] = str(argument)
    if args.open_browser:
        os.environ["CLIPGRID_OPEN_BROWSER"] = "1"
    if args.port is not None:
        # config froze PORT/PUBLIC_URL at import, before argv was parsed --
        # apply the CLI port now or the shortcut would serve the default port.
        config.PORT = args.port
        if not config.env("CLIPGRID_PUBLIC_URL"):
            config.PUBLIC_URL = f"http://127.0.0.1:{args.port}"


if __name__ == "__main__":
    _apply_launch_arguments()


from . import admin as admins
from . import (
    launch,
    load,
    shortcut,
)

logger = logging.getLogger(__name__)


def _quiet(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print(f"  {e}", flush=True)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize thread pool limits, database schema, background workers, and models on startup."""
    import os

    import anyio.to_thread

    # Log code identity for stale-process detection
    jobs_path = Path(__file__).resolve().parent / "jobs.py"
    logger.info("jobs.py loaded: %s mtime=%s", jobs_path, os.path.getmtime(jobs_path))

    # Increase default worker threads so blocking endpoint calls do not starve requests.
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(
        config.env("CLIPGRID_REQUEST_THREADS", "64")
    )
    db.init()
    uploads_dir = config.TMP_DIR / "uploads"
    if uploads_dir.is_dir():
        for f in uploads_dir.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
    render.install_fonts()
    if _tools.missing():
        print("\n  " + _tools.HELP + "\n", flush=True)
    if not transcribe.REMOTE and config.env("CLIPGRID_FETCH_MODEL", "1") != "0":
        from . import fetch_model

        threading.Thread(target=lambda: _quiet(fetch_model.ensure), daemon=True).start()
    jobs.start()
    live.start()
    posting.start()
    threading.Thread(target=lambda: _quiet(skip_ad.ensure), daemon=True).start()
    from . import updates

    updates.start()
    yield
    # Graceful shutdown: signal modules to stop
    jobs.shutdown()
    try:
        await live_router._proxy_client.aclose()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Ignored exception closing live proxy client: %s", exc)


def _resolve_ui_dir() -> Path:
    """Resolve the built frontend directory (ui/dist), falling back to ui if unbuilt."""
    project_root = Path(__file__).resolve().parent.parent
    dist_dir = project_root / "ui" / "dist"
    if dist_dir.is_dir():
        return dist_dir
    fallback_dir = project_root / "ui"
    return (
        fallback_dir if fallback_dir.is_dir() else Path("D:/project/clipgrid/ui/dist")
    )


fastapi_app = FastAPI(
    title="ClipGrid",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)

# Wire secret-redacting logging and FastAPI audit middleware before routes
# are registered so Uvicorn, FastAPI, httpx, and httpcore all inherit redaction.
logging_redaction.install_logging_security(fastapi_app)

# Mount the live-stream router: /api/live/streams, /api/live/proxy.*, and the
# {stream_id}/status & {stream_id}/clip shortcuts. server.py keeps its own
# /api/live/{jid}/settings PATCH (no router equivalent) and its {jid}/status
# & {jid}/clip GET/POST, which the router's same-path shortcuts shadow only for
# callers that use the short formâ€”nothing in the UI or tests does.
fastapi_app.include_router(live_router.router)
fastapi_app.include_router(creators_router.router)
fastapi_app.include_router(library.router)


class ContractHTTPError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.detail = detail
        self.meta = meta


@fastapi_app.exception_handler(ContractHTTPError)
async def _contract_error_response(
    _request: Request, error: ContractHTTPError
) -> JSONResponse:
    content: dict[str, Any] = {"code": error.code, "detail": error.detail}
    if error.meta is not None:
        content["meta"] = error.meta
    return JSONResponse(status_code=error.status, content=content)


ui = _resolve_ui_dir()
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
VIDEO_TYPES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".ts", ".flv"}
VIDEO_EXT_MAP: dict[str, str] = {ext: ext for ext in VIDEO_TYPES}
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
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
    "frame-src https://player.twitch.tv https://www.youtube-nocookie.com https://player.kick.com; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com https://github.com https://appleid.apple.com"
)

BOOT = f"{int(time.time()) % 100000:x}"

_UPID_RE = re.compile(r"^[0-9a-f]{24}$")
_SAFE_FILENAME_RE = re.compile(r"^[\w.\-]{1,200}$")


def isHttpUrl(value: str) -> bool:
    """Return True if *value* is an http:// or https:// URL."""
    try:
        from urllib.parse import urlparse

        u = urlparse(value.strip())
        return u.scheme in ("http", "https")
    except (ValueError, TypeError, AttributeError):
        return False


def _safe_video_name_and_ext(raw_name: str | None) -> tuple[str, str]:
    # Force basename to prevent path traversal, then validate with strict regex
    bounded = os.path.basename(raw_name or "video.mp4")[:120]
    if not re.match(r"^[\w.\-]{1,120}$", bounded):
        raise HTTPException(400, "Invalid filename.")
    cleaned = bounded
    ext = VIDEO_EXT_MAP.get(Path(cleaned).suffix.lower())
    if not ext:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    return cleaned, ext


def _is_youtube_cookie_domain(raw_domain: str) -> bool:
    host = raw_domain.strip().lstrip(".").split(":", 1)[0].lower()
    return host == "youtube.com" or host.endswith(".youtube.com")


# ================================================================ the gate: who is asking


class Gate:
    """Runs before every request: finds the signed-in user, blocks cross-site form posts, caps upload size."""

    def __init__(self, inner_app: Any) -> None:
        self.inner = inner_app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Any],
        send: Callable[[Any], Any],
    ) -> None:
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return

        req = Request(scope)
        path, method = req.url.path, scope["method"]

        # Redirect / to /app when accounts are off (default mode)
        if not config.ACCOUNTS and path == "/":
            resp: Response = RedirectResponse("/app", status_code=303)
            await resp(scope, receive, send)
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

        is_open = path in PAGES or any(path.startswith(p) for p in OPEN)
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

        # Admin area: only admins allowed, same "not found" for everyone else
        if admin_area:
            if not user or not user.is_admin:
                await deny(404, "Not Found")
                return
            # Admin mutations must come from our own pages
            if method not in ("GET", "HEAD", "OPTIONS") and not _from_here(
                req, must_say=True
            ):
                await deny(403, "Cross-site requests are not allowed.")
                return

        # Attach user to request state for route access
        scope.setdefault("state", {})["user"] = user

        # Set current user in context
        ctx.set_uid(user.id if user else None)

        LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
        is_local_poll = (
            (_ip(req) in LOCAL_HOSTS)
            and method in ("GET", "HEAD")
            and path.startswith(_POLLING_PREFIXES)
        )

        if user and not admin_area and not is_local_poll:
            # Rate limit for signed-in users (but not for auth endpoints)
            if not path.startswith("/api/auth/") and path != "/api/discover/img":
                from . import auth as _auth

                try:
                    _auth.throttle(f"gate:user:{user.id}", 60, 60)
                    _auth.throttle(f"gate:ip:{_ip(req)}", 600, 60)
                except _auth.AuthError:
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

        # Security headers on every response
        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                h += [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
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
                logger.debug("Ignored exception at app/server.py:433: %s", exc)
        finally:
            ctx._uid.reset(token)


def _trust_proxy() -> bool:
    return (config.env("CLIPGRID_TRUST_PROXY") or "").strip().lower() not in (
        "",
        "0",
        "false",
        "no",
    )


def _ip(request: Request) -> str:
    """Get the visitor's IP address, respecting proxy headers."""
    direct = request.client.host if request.client else ""
    peer = direct
    fwd = ",".join(request.headers.getlist("x-forwarded-for"))
    if _trust_proxy() and fwd and _from_proxy(direct):
        for candidate in reversed(fwd.split(",")):
            ip_str = _valid_ip(candidate.strip())
            if ip_str and not _from_proxy(ip_str):
                peer = ip_str
                break
        else:
            peer = _valid_ip(fwd.rsplit(",", 1)[-1].strip()) or direct
    named = config.env("CLIPGRID_CLIENT_IP_HEADER")
    if named and request.headers.get(named) and _from_cdn(peer):
        return _valid_ip(request.headers[named].split(",")[0].strip()[:64]) or peer
    return peer


_CDN_RANGES: list[IPv4Network | IPv6Network] | None = None


def _from_cdn(addr: str) -> bool:
    global _CDN_RANGES
    if _CDN_RANGES is None:
        ranges = config.env("CLIPGRID_CDN_RANGES") or (
            "173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 "
            "190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 "
            "104.24.0.0/14 172.64.0.0/13 131.0.72.0/22"
        )
        _CDN_RANGES = [
            ipaddress.ip_network(r) for r in ranges.replace(",", " ").split()
        ]
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in n for n in _CDN_RANGES)


_PROXY_CIDRS = (
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
)
_PROXY_RANGES: list[IPv4Network | IPv6Network] = [
    ipaddress.ip_network(r) for r in _PROXY_CIDRS
]


def _valid_ip(text: str) -> str:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def _from_proxy(addr: str) -> bool:
    clean = _valid_ip(addr)
    if not clean:
        return False
    ip = ipaddress.ip_address(clean)
    return any(ip in n for n in _PROXY_RANGES)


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


def _on_this_computer(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost") and not config.env(
        "CLIPGRID_TRUST_PROXY"
    )


def _me(request: Request) -> Any:
    return getattr(request.state, "user", None)


def _admin(request: Request) -> Any:
    u = getattr(request.state, "user", None)
    if not u or not u.is_admin or getattr(u, "disabled", False):
        raise HTTPException(404)
    return u


def _need_verified() -> None:
    if not auth.is_verified(ctx.uid()):
        raise HTTPException(403, "Confirm your email first.")


def _back(**q: Any) -> RedirectResponse:
    return RedirectResponse("/app/settings/apps?" + urlencode(q), 303)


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
    if not _nothing_running():
        raise HTTPException(
            409,
            "Something is still recording or being made. Stop it, or wait for it to finish.",
        )
    threading.Timer(1.0, os._exit, args=(0,)).start()
    return {"ok": True}


# ================================================================ pages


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


@fastapi_app.get("/")
def landing(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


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


@fastapi_app.get("/login")
@fastapi_app.get("/signup")
def auth_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/reset")
def reset_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/logout")
def logout_page(request: Request) -> Response:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", status_code=303)
    return _spa_fallback(request, shared=False)


LEGAL = {
    "privacy": (
        "Privacy Policy",
        "How ClipGrid collects, uses and protects your data.",
    ),
    "terms": ("Terms of Service", "The terms for using ClipGrid."),
    "acceptable-use": ("Acceptable Use Policy", "What you may do with ClipGrid."),
    "cookie": ("Cookie Policy", "Your browsing cookies on ClipGrid."),
    "dmca": ("DMCA Notice", "Notice under the Digital Millennium Copyright Act."),
    "data-deletion": ("Data Deletion Request", "How to request deletion of your data."),
}


@fastapi_app.get("/privacy")
@fastapi_app.get("/terms")
@fastapi_app.get("/acceptable-use")
def legal_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/cookie")
def cookie_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/dmca")
def dmca_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/data-deletion")
def data_deletion_page(request: Request) -> Response:
    return _spa_fallback(request, shared=True)


@fastapi_app.get("/api/legal/{page}")
def legal_meta(page: str) -> dict[str, Any]:
    import html as _h

    if page not in LEGAL:
        raise HTTPException(404)
    title, desc = LEGAL[page]
    contact = config.CONTACT_EMAIL
    who = (
        f'<a href="mailto:{_h.escape(contact)}">{_h.escape(contact)}</a>'
        if contact
        else "the contact details on our website"
    )
    return {
        "page": page,
        "title": title,
        "desc": desc,
        "contact": who,
        "site": _h.escape(config.PUBLIC_URL),
        "name": _h.escape(config.LEGAL_NAME or "ClipGrid"),
        "law": (
            f"the laws of {_h.escape(config.LEGAL_COUNTRY)}"
            if config.LEGAL_COUNTRY
            else "the laws of the country where ClipGrid's operator is established"
        ),
    }


@fastapi_app.get("/app")
@fastapi_app.get("/app/{rest:path}")
def app_page(request: Request, rest: str = "") -> Response:
    return _spa_fallback(request, shared=False)


@fastapi_app.get("/admin")
@fastapi_app.get("/admin/{rest:path}")
def admin_page(request: Request, rest: str = "") -> Response:
    _admin(request)
    return _spa_fallback(request, shared=False)


@fastapi_app.get("/healthz")
def healthz() -> dict[str, Any]:
    with db.engine.connect() as c:
        c.execute(sa.text("select 1"))
    return {"ok": True}


@fastapi_app.get("/brand/{name}")
def brand(request: Request, name: str) -> Response:
    brand_dir = (ui / "brand").resolve()
    candidate = (brand_dir / name).resolve()
    if (
        not re.fullmatch(r"[\w.\-]+\.(svg|png|ico|webp|jpg|jpeg|mp4)", name)
        or not candidate.is_relative_to(brand_dir)
        or not candidate.is_file()
    ):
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
    asset_dir = (ui / "assets").resolve()
    candidate = (asset_dir / name).resolve()
    if (
        not re.fullmatch(
            r"[\w.\-]+\.(js|mjs|css|svg|png|jpg|jpeg|webp|ico|woff2|woff|json)",
            name,
        )
        or not candidate.is_relative_to(asset_dir)
        or not candidate.is_file()
    ):
        return Response(status_code=404, headers={"Cache-Control": "private, no-store"})
    etag = _etag_for(candidate)
    if (resp := _check_etag(request, etag)) is not None:
        return resp
    suffix = candidate.suffix.lower()
    media_type = ASSET_MEDIA_TYPES.get(suffix, "application/octet-stream")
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


def _signed_in(
    request: Request, user: Any, first: bool, redirect: str | None = None
) -> Response:
    token = auth.start_session(
        user.id, _ip(request), request.headers.get("user-agent", "")
    )
    resp: Response = (
        RedirectResponse(redirect, 303)
        if redirect
        else JSONResponse({"user": auth.public(user)})
    )
    resp.set_cookie(**auth.cookie_args(token))
    return resp


@fastapi_app.post("/api/auth/signup")
def signup(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    if not config.ACCOUNTS:
        raise HTTPException(404, "Sign-up is not available.")
    try:
        auth.throttle("signup:" + _ip(request), 8, 3600)
        user, first = auth.signup(
            str(body.get("email", "")),
            str(body.get("password", "")),
            str(body.get("name", "")),
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    if user is not None and not auth.is_verified(user.id):
        auth.send_verify(user)
    return _signed_in(request, user, first)


@fastapi_app.post("/api/auth/resend-verification")
def resend_verification(request: Request) -> dict[str, Any]:
    u = _me(request)
    if not u:
        raise HTTPException(401, "Please sign in.")
    if auth.is_verified(u.id):
        return {"verified": True}
    try:
        auth.throttle("verify:" + u.id, 3, 900)
    except auth.AuthError as e:
        raise HTTPException(429, "We've sent a few already.") from e
    from . import mailer

    return {"sent": auth.send_verify(u), "mail_ready": mailer.ready()}


@fastapi_app.get("/auth/verify")
def verify_email(request: Request, t: str = "") -> RedirectResponse:
    try:
        auth.verify_link(t)
    except auth.AuthError as e:
        return RedirectResponse("/app?verify_error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/app?verified=1", status_code=303)


@fastapi_app.get("/auth/github/start")
def github_start() -> RedirectResponse:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    try:
        url, _ = auth.github_url(next_path="/app")
        return RedirectResponse(url, 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=github", 303)


@fastapi_app.get("/auth/github/callback")
def github_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/app?oauth_error=github", 303)
    try:
        user, _first, _nxt = auth.github_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError as e:
        return RedirectResponse(
            "/app?" + urlencode({"oauth_error": f"github: {e}"}), status_code=303
        )
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=github", 303)


@fastapi_app.get("/auth/google/callback")
def google_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/login?error=google", 303)
    try:
        user, _first, _nxt = auth.google_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError:
        return RedirectResponse("/login?error=google", 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/login?error=google", 303)


@fastapi_app.get("/auth/apple/start")
def apple_start() -> RedirectResponse:
    if not config.ACCOUNTS:
        return RedirectResponse("/app", 303)
    try:
        url, _ = auth.apple_url(next_path="/app")
        return RedirectResponse(url, 303)
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=apple", 303)


@fastapi_app.get("/auth/apple/callback")
def apple_callback(
    request: Request, code: str = "", state: str = ""
) -> RedirectResponse:
    if not code:
        return RedirectResponse("/app?oauth_error=apple", 303)
    try:
        user, _first, _nxt = auth.apple_finish(code, state)
        token = auth.start_session(
            user.id, _ip(request), request.headers.get("user-agent", "")
        )
        resp = RedirectResponse("/app", 303)
        resp.set_cookie(**auth.cookie_args(token))
        return resp
    except auth.AuthError as e:
        return RedirectResponse(
            "/app?" + urlencode({"oauth_error": f"apple: {e}"}), status_code=303
        )
    except Exception:  # noqa: BLE001
        return RedirectResponse("/app?oauth_error=apple", 303)


@fastapi_app.post("/api/auth/forgot")
def forgot_password(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    email = str(body.get("email", "")).strip().lower()
    try:
        auth.throttle("forgot-ip:" + _ip(request), 10, 3600)
        auth.throttle("forgot:" + email, 3, 3600)
    except auth.AuthError as e:
        raise HTTPException(429, str(e)) from e
    auth.forgot(email)
    return {"ok": True}


@fastapi_app.post("/api/auth/reset")
def reset_password(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    try:
        auth.throttle("reset-ip:" + _ip(request), 20, 3600)
        user = auth.reset_password(
            str(body.get("token", "")), str(body.get("password", ""))
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return _signed_in(request, user, False)


@fastapi_app.post("/api/auth/login")
def login(request: Request, body: dict[str, Any] = Body(...)) -> Response:
    if not config.ACCOUNTS:
        raise HTTPException(404, "Sign-in is not available.")
    email = str(body.get("email", "")).strip().lower()
    try:
        auth.throttle("login-ip:" + _ip(request), 9, 600)
        if email:
            auth.throttle("login-email:" + email[:254], 12, 600)
        user = auth.login(email, str(body.get("password", "")))
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return _signed_in(request, user, False)


@fastapi_app.post("/api/auth/logout")
def logout(request: Request) -> JSONResponse:
    auth.end_session(request.cookies.get(auth.COOKIE, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@fastapi_app.get("/api/auth/me")
def me(request: Request) -> dict[str, Any]:
    user = _me(request)
    return {"user": auth.public(user) if user else None}


@fastapi_app.post("/api/auth/password")
def change_password(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle("pw:" + user.id, 6, 600)
        auth.change_password(
            user.id,
            str(body.get("current", "")),
            str(body.get("new", "")),
            keep_token=request.cookies.get(auth.COOKIE, ""),
        )
    except auth.AuthError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


# ================================================================ app status


def _tpl_err(e: Exception) -> None:
    if isinstance(e, KeyError):
        raise HTTPException(404, "No such style") from e
    if isinstance(e, ValueError):
        raise HTTPException(400, str(e)) from e


@fastapi_app.get("/api/templates")
def list_templates() -> dict[str, Any]:
    return templates.all_templates()


@fastapi_app.post("/api/templates")
def create_template(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _throttle(f"template_post:{ctx.uid()}", 60, 600)
    try:
        templates.add(str(body.get("name", "")), body.get("look"))
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@fastapi_app.put("/api/templates/{tid}")
def edit_template(tid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _throttle(f"template_put:{ctx.uid()}", 120, 600)
    try:
        templates.edit(tid, str(body.get("name", "")), body.get("look"))
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@fastapi_app.delete("/api/templates/{tid}")
def delete_template(tid: str) -> dict[str, Any]:
    try:
        templates.drop(tid)
        jobs.restyle()
        return templates.all_templates()
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@fastapi_app.post("/api/templates/{tid}/default")
def default_template(tid: str) -> dict[str, Any]:
    try:
        return templates.set_default(tid)
    except (KeyError, ValueError) as e:
        _tpl_err(e)
        raise


@fastapi_app.get("/fonts/{name}")
def template_font(name: str) -> FileResponse:
    allowed = set(templates.FONTS.values())
    if name not in allowed:
        raise HTTPException(404, "No such font")
    path = Path(__file__).resolve().parent / "fonts" / name
    if not path.is_file():
        raise HTTPException(404, "No such font")
    return FileResponse(
        path,
        media_type="font/ttf",
        headers={"Cache-Control": "public, max-age=2592000"},
    )


@fastapi_app.get("/api/status")
def status(request: Request) -> JSONResponse:
    from . import notices, updates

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
        "features": {
            "discover": config.DISCOVER,
            "campaigns": config.CAMPAIGNS,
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


# ================================================================ videos


def _job_or_404(jid: str) -> Any:
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    if not job:
        raise HTTPException(404, "No such video")
    return job


def _job_slots() -> None:
    from . import tools

    if tools.missing():
        raise HTTPException(503, tools.HELP)
    if jobs.busy_count() >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(
            429,
            f"You already have {config.MAX_ACTIVE_JOBS_PER_USER} videos in progress.",
        )


_create_lock = threading.Lock()
_lookups = threading.BoundedSemaphore(8)
_disk: dict[str, tuple[float, int]] = {}


def _quota() -> None:
    if load.disk_full():
        from . import storage

        raise HTTPException(507, storage.full_message())
    uid = ctx.uid()
    now = time.time()
    got = _disk.get(uid)
    if not got or now - got[0] > 60:
        total = 0
        root_dir = Path(config.user_dir(uid)).resolve()
        for root, _dirs, files in os.walk(root_dir):
            root_path = Path(root).resolve()
            if not root_path.is_relative_to(root_dir):
                continue
            for f in files:
                fp = (root_path / f).resolve()
                if fp.is_relative_to(root_path):
                    try:
                        total += fp.stat().st_size
                    except OSError:
                        pass
        if len(_disk) >= 1024:
            expired = [k for k, (ts, _) in _disk.items() if now - ts > 300]
            for k in expired[:512]:
                _disk.pop(k, None)
        got = _disk[uid] = (now, total)
    if got[1] > config.MAX_USER_GB * 1e9:
        raise HTTPException(
            507, "Your storage is full. Delete some older videos to make room."
        )


def _throttle(
    key: str,
    limit: int,
    window: int,
    msg: str = "Too many requests at once. Wait a moment.",
) -> None:
    try:
        auth.throttle(key, limit, window)
    except auth.AuthError as e:
        raise HTTPException(429, msg) from e


def _lookup(fn: Callable[..., dict[str, Any]], *a: Any) -> dict[str, Any]:
    if not _lookups.acquire(blocking=False):
        raise HTTPException(429, "Lots of people are looking things up right now.")
    try:
        return fn(*a)
    finally:
        _lookups.release()


def _creator_rows() -> list[Any]:
    out = []
    for c in creators.all_creators():
        if profiles.needs_refresh(c):
            profiles.refresh(c["id"])
        s = live.active_for(c["id"])
        out.append(
            {
                **c,
                "live_job": s.job["id"] if s else None,
                "log": creators.read_log(c["id"], 30),
            }
        )
    return out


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


@fastapi_app.get("/api/jobs")
def list_jobs() -> list[Any]:
    return [jobs.public(j) for j in jobs.list_jobs()]


@fastapi_app.get("/api/jobs/{jid}")
def get_job(jid: str) -> Any:
    return jobs.public(_job_or_404(jid))


def _clip_or_404(job: Any, cid: str) -> Any:
    clip = next((c for c in job["clips"] if c.get("id") == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    return clip


def _wire_time(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")


def _parse_wire_time(value: Any) -> float:
    if not isinstance(value, str) or not value.strip():
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a valid date and time."
        )
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as error:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Use a date and time with a UTC offset."
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Use a date and time with a UTC offset."
        )
    return parsed.timestamp()


def _delivery_dto(row: Any, replayed: bool = False) -> dict[str, Any]:
    is_allowed = row.state != posting.PENDING_REVIEW
    return {
        "id": str(row.id),
        "jobId": str(row.job_id),
        "clipId": str(row.clip_id),
        "clipVersion": int(row.clip_version),
        "accountId": str(row.account_id),
        "platform": str(row.platform),
        "state": str(row.state),
        "scheduledFor": _wire_time(row.scheduled_at),
        "publishedAt": _wire_time(row.posted_at),
        "decision": {
            "allowed": is_allowed,
            "code": "ALLOWED" if is_allowed else "POLICY_BLOCKED",
            "message": str(row.decision_reason or "Ready to post."),
        },
        "replayed": replayed,
    }


def _has_account_token(raw: dict[str, Any] | None) -> bool:
    """Return True if a stored account record has credentials and is not marked needs_reauth."""
    if not isinstance(raw, dict):
        return False
    if raw.get("status") == "needs_reauth":
        return False
    platform = raw.get("platform")
    if platform == "instagram":
        return bool(raw.get("token"))
    return bool(raw.get("access_token") or raw.get("refresh_token") or raw.get("token"))


def _account_capabilities() -> dict[str, Any]:
    connected = accounts.list_accounts()
    available_by_id: dict[str, tuple[bool, str]] = {}
    for entry in connected:
        raw = accounts.get(str(entry["id"]))
        ready, reason = accounts.account_ready(raw)
        available_by_id[str(entry["id"])] = (ready, reason)

    platforms = [
        {
            "id": platform,
            "label": label,
            "enabled": any(
                account.get("platform") == platform
                and available_by_id.get(str(account["id"]), (False, ""))[0]
                for account in connected
            ),
        }
        for platform, label in accounts.PLATFORM_NAMES.items()
    ]
    account_rows = [
        {
            "id": str(account["id"]),
            "platform": str(account["platform"]),
            "displayName": str(account["name"]),
            "publishingAvailable": available_by_id[str(account["id"])][0],
            "reason": available_by_id[str(account["id"])][1],
        }
        for account in connected
    ]
    return {"platforms": platforms, "accounts": account_rows}


def _read_cursor(
    token: str, user_id: str, from_ts: float | None, to_ts: float | None
) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        value = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as error:
        raise ContractHTTPError(
            400, "INVALID_CURSOR", "Refresh the calendar and try again."
        ) from error
    if (
        not isinstance(value, dict)
        or value.get("userId") != user_id
        or value.get("from") != from_ts
        or value.get("to") != to_ts
        or not isinstance(value.get("lastId"), int)
        or (
            value.get("lastTime") is not None
            and not isinstance(value.get("lastTime"), (int, float))
        )
    ):
        raise ContractHTTPError(
            400, "INVALID_CURSOR", "Refresh the calendar and try again."
        )
    return value


def _schedule_cursor(
    row: Any, user_id: str, from_ts: float | None, to_ts: float | None
) -> str:
    payload = json.dumps(
        {
            "userId": user_id,
            "from": from_ts,
            "to": to_ts,
            "lastTime": row.scheduled_at,
            "lastId": int(row.id),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _require_account_ids(body: dict[str, Any]) -> list[str]:
    account_ids = body.get("accountIds")
    if (
        not isinstance(account_ids, list)
        or not account_ids
        or any(not isinstance(item, str) or not item for item in account_ids)
        or len(set(account_ids)) != len(account_ids)
    ):
        raise ContractHTTPError(
            422,
            "INVALID_ACCOUNTS",
            "Choose one or more distinct connected accounts.",
        )
    return account_ids


def _validate_clip_version(body: dict[str, Any], clip: dict[str, Any]) -> int:
    expected = body.get("expectedClipVersion")
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise ContractHTTPError(
            422, "INVALID_CLIP_VERSION", "Refresh the clip before continuing."
        )
    current = clip.get("version", 0)
    if isinstance(current, bool) or not isinstance(current, int) or current < 0:
        raise RuntimeError("The clip has an invalid version.")
    if expected != current:
        raise ContractHTTPError(
            409,
            "CLIP_VERSION_CONFLICT",
            "This clip changed. Refresh it before posting.",
            {"expectedVersion": expected, "currentVersion": current},
        )
    return int(current)


def _validate_delivery_accounts(account_ids: list[str]) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    unavailable: list[str] = []
    for account_id in account_ids:
        account = accounts.get(account_id)
        if not account or account.get("platform") not in accounts.PLATFORM_NAMES:
            unavailable.append(account_id)
            continue
        ready, _ = accounts.account_ready(account)
        if not ready:
            unavailable.append(account_id)
            continue
        selected.append(account)
    if unavailable:
        raise ContractHTTPError(
            409,
            "ACCOUNT_UNAVAILABLE",
            "One or more selected accounts are no longer available.",
            {"accountIds": unavailable},
        )
    return selected


@fastapi_app.post("/api/jobs/{jid}/clips/{cid}/post")
def post_clip(jid: str, cid: str, body: dict[str, Any] = Body(...)) -> Response:
    if set(body) != {"accountIds", "expectedClipVersion"}:
        raise ContractHTTPError(
            400,
            "INVALID_REQUEST",
            "Choose accounts and refresh the clip before posting.",
        )
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    version = _validate_clip_version(body, clip)
    if clip.get("status") != "done" or clip.get("rejected"):
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is not ready to post."
        )
    account_ids = _require_account_ids(body)
    _validate_delivery_accounts(account_ids)

    results = posting.enqueue_with_results(job, clip, account_ids, now=True)
    deliveries: list[dict[str, Any]] = []
    with db.engine.connect() as conn:
        for item in results:
            row = conn.execute(
                db.posts.select().where(
                    sa.and_(
                        db.posts.c.id == int(item["id"]),
                        db.posts.c.user_id == ctx.uid(),
                    )
                )
            ).fetchone()
            if row is None:
                raise RuntimeError(
                    "A delivery was not available after posting was queued."
                )
            dto = _delivery_dto(row, replayed=not bool(item["created"]))
            if int(row.clip_version) != version:
                raise RuntimeError(
                    "The queued delivery does not match the requested clip version."
                )
            deliveries.append(dto)
    created_count = sum(bool(item["created"]) for item in results)
    replayed_count = len(results) - created_count
    queued_count = sum(item["state"] == posting.SCHEDULED for item in deliveries)
    review_count = sum(item["state"] == posting.PENDING_REVIEW for item in deliveries)
    status = 202 if created_count else 200
    return JSONResponse(
        status_code=status,
        content={
            "deliveries": deliveries,
            "requestedCount": len(account_ids),
            "createdCount": created_count,
            "replayedCount": replayed_count,
            "queuedCount": queued_count,
            "pendingReviewCount": review_count,
        },
    )


@fastapi_app.post("/api/jobs/{jid}/clips/{cid}/reject")
def reject_clip(
    jid: str, cid: str, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    if body:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "This rejection does not accept extra settings."
        )
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    REJECTABLE_STATUSES = {
        "done",
        "ready",
        "pending",
        "queued",
        "rendering",
        "candidate",
    }
    if clip.get("status") not in REJECTABLE_STATUSES:
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is not ready for review."
        )
    with db.engine.connect() as conn:
        conn.execute(
            db.posts.update()
            .where(
                sa.and_(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.job_id == job["id"],
                    db.posts.c.clip_id == clip["id"],
                    db.posts.c.state.in_((posting.SCHEDULED, posting.PENDING_REVIEW)),
                )
            )
            .values(state=posting.CANCELLED, updated_at=time.time())
        )
        active = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.user_id == ctx.uid(),
                    db.posts.c.job_id == job["id"],
                    db.posts.c.clip_id == clip["id"],
                    db.posts.c.state.in_(
                        (posting.UPLOADING, posting.PROCESSING, posting.PUBLISHED)
                    ),
                )
            )
        ).fetchone()
        if active:
            raise ContractHTTPError(
                409,
                "DELIVERY_ALREADY_QUEUED",
                "This clip already has a delivery. Manage it from the Scheduler.",
            )
        conn.commit()
    if not clip.get("rejected"):
        posting.reject_clip(job["id"], clip["id"])
    return {"jobId": job["id"], "clipId": clip["id"], "rejected": True}


@fastapi_app.delete("/api/jobs/{jid}/clips/{cid}")
def delete_clip(jid: str, cid: str) -> dict[str, Any]:
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    clip = (
        next((item for item in job["clips"] if item.get("id") == cid), None)
        if job
        else None
    )
    if clip is not None and clip.get("status") != "done":
        raise HTTPException(409, "Only finished clips can be deleted from review.")
    scope = sa.and_(
        db.posts.c.user_id == ctx.uid(),
        db.posts.c.job_id == jid,
        db.posts.c.clip_id == cid,
    )
    with db.engine.begin() as conn:
        # Claim pending rows before checking other accounts so approval cannot race deletion.
        removed = conn.execute(
            db.posts.update()
            .where(scope, db.posts.c.state == posting.PENDING_REVIEW)
            .values(state=posting.DELETED, updated_at=time.time())
        )
        if not removed.rowcount:
            raise HTTPException(409, "This clip is no longer waiting for approval.")
        active = conn.execute(
            sa.select(db.posts.c.id)
            .where(
                scope,
                db.posts.c.state.not_in(
                    (posting.DELETED, posting.CANCELLED, posting.FAILED)
                ),
            )
            .limit(1)
        ).first()
        if active is not None:
            raise ContractHTTPError(
                409,
                "DELIVERY_ALREADY_QUEUED",
                "This clip has a scheduled, active or published post and cannot be deleted.",
            )
        if job is not None and clip is not None:
            try:
                account.delete_clip(job["id"], cid)
            except account.Busy as exc:
                raise HTTPException(409, str(exc)) from exc
    return {"jobId": jid, "clipId": cid, "deleted": True}


@fastapi_app.get("/api/schedule")
def list_schedule(
    from_time: str | None = Query(default=None, alias="from"),
    to_time: str | None = Query(default=None, alias="to"),
    limit: int = 100,
    cursor: str | None = None,
) -> dict[str, Any]:
    if limit < 1 or limit > 200:
        raise ContractHTTPError(
            422, "INVALID_LIMIT", "Choose a calendar page size from 1 to 200."
        )
    from_ts = _parse_wire_time(from_time) if from_time is not None else None
    to_ts = _parse_wire_time(to_time) if to_time is not None else None
    if from_ts is not None and to_ts is not None and from_ts >= to_ts:
        raise ContractHTTPError(
            422, "INVALID_RANGE", "The end date must be after the start date."
        )
    uid = ctx.uid()
    conditions: list[Any] = [
        db.posts.c.user_id == uid,
        db.posts.c.state != posting.DELETED,
    ]
    if from_ts is not None:
        conditions.append(db.posts.c.scheduled_at >= from_ts)
    if to_ts is not None:
        conditions.append(db.posts.c.scheduled_at < to_ts)
    if cursor:
        current = _read_cursor(cursor, uid, from_ts, to_ts)
        last_time = current["lastTime"]
        last_id = current["lastId"]
        if last_time is None:
            conditions.append(
                sa.and_(
                    db.posts.c.scheduled_at.is_(None),
                    db.posts.c.id > last_id,
                )
            )
        else:
            conditions.append(
                sa.or_(
                    db.posts.c.scheduled_at > float(last_time),
                    sa.and_(
                        db.posts.c.scheduled_at == float(last_time),
                        db.posts.c.id > last_id,
                    ),
                    db.posts.c.scheduled_at.is_(None),
                )
            )
    with db.engine.connect() as conn:
        rows = conn.execute(
            db.posts.select()
            .where(sa.and_(*conditions))
            .order_by(
                sa.case((db.posts.c.scheduled_at.is_(None), 1), else_=0),
                db.posts.c.scheduled_at,
                db.posts.c.id,
            )
            .limit(limit + 1)
        ).fetchall()
    more = len(rows) > limit
    page = rows[:limit]
    return {
        "items": [_delivery_dto(row) for row in page],
        "nextCursor": _schedule_cursor(page[-1], uid, from_ts, to_ts)
        if more and page
        else None,
        "capabilities": _account_capabilities(),
    }


@fastapi_app.post("/api/schedule")
def create_schedule(body: dict[str, Any] = Body(...)) -> Response:
    required = {"jobId", "clipId", "expectedClipVersion", "accountIds", "scheduledFor"}
    if set(body) != required:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose a clip, accounts, and a scheduled time."
        )
    scheduled_for = _parse_wire_time(body["scheduledFor"])
    if scheduled_for <= time.time():
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a future date and time."
        )
    job_id, clip_id = body["jobId"], body["clipId"]
    if not isinstance(job_id, str) or not isinstance(clip_id, str):
        raise ContractHTTPError(400, "INVALID_REQUEST", "Choose a valid clip.")
    job = _job_or_404(job_id)
    clip = _clip_or_404(job, clip_id)
    version = _validate_clip_version(body, clip)
    if clip.get("status") != "done" or clip.get("rejected"):
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is not ready to schedule."
        )
    account_ids = _require_account_ids(body)
    selected_accounts = _validate_delivery_accounts(account_ids)
    blocked = []
    for account in selected_accounts:  # noqa: F402
        allowed, reason, _veto_until = posting._decide_post_rights(
            job, clip, account, time.time()
        )
        if not allowed:
            blocked.append({"accountId": str(account["id"]), "reason": reason})
    if blocked:
        raise ContractHTTPError(
            409,
            "POLICY_BLOCKED",
            "This clip cannot be scheduled for one or more selected accounts.",
            {"accounts": blocked},
        )

    results = posting.enqueue_with_results(
        job, clip, account_ids, scheduled_for=scheduled_for
    )
    deliveries: list[dict[str, Any]] = []
    with db.engine.connect() as conn:
        for item in results:
            row = conn.execute(
                db.posts.select().where(
                    sa.and_(
                        db.posts.c.id == int(item["id"]),
                        db.posts.c.user_id == ctx.uid(),
                    )
                )
            ).fetchone()
            if row is None:
                raise RuntimeError(
                    "A scheduled delivery was not available after saving."
                )
            if int(row.clip_version) != version:
                raise RuntimeError(
                    "The scheduled delivery does not match the requested clip version."
                )
            deliveries.append(_delivery_dto(row, replayed=not bool(item["created"])))
    created_count = sum(bool(item["created"]) for item in results)
    return JSONResponse(
        status_code=201 if created_count else 200,
        content={
            "items": deliveries,
            "createdCount": created_count,
            "replayedCount": len(results) - created_count,
        },
    )


def _owned_delivery_or_404(pid: str) -> Any:
    if not pid.isdigit():
        raise ContractHTTPError(
            404, "RESOURCE_NOT_FOUND", "This delivery was not found."
        )
    with db.engine.connect() as conn:
        row = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.id == int(pid),
                    db.posts.c.user_id == ctx.uid(),
                )
            )
        ).fetchone()
    if row is None:
        raise ContractHTTPError(
            404, "RESOURCE_NOT_FOUND", "This delivery was not found."
        )
    return row


def _delivery_policy_target(
    row: Any,
    allow_below_minimum: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str, float | None]:
    job = _job_or_404(str(row.job_id))
    clip = _clip_or_404(job, str(row.clip_id))
    _validate_clip_version({"expectedClipVersion": int(row.clip_version)}, clip)
    if clip.get("status") != "done" or clip.get("rejected"):
        raise ContractHTTPError(
            409, "CLIP_NOT_READY", "This clip is no longer ready for delivery."
        )
    account = _validate_delivery_accounts([str(row.account_id)])[0]
    allowed, reason, veto_until = posting._decide_post_rights(
        job, clip, account, time.time(), allow_below_minimum=allow_below_minimum
    )
    if not allowed:
        if reason == "score below minimum" and not allow_below_minimum:
            raise ContractHTTPError(
                409,
                "LOW_SCORE_CONFIRMATION_REQUIRED",
                "This clip is below the minimum score. Confirm once to post it anyway.",
            )
        raise ContractHTTPError(
            409,
            "POLICY_BLOCKED",
            "Current posting rules do not allow this delivery.",
            {"reason": reason},
        )
    return job, clip, account, reason, veto_until


@fastapi_app.delete("/api/schedule/{pid}", status_code=204)
def cancel_schedule(pid: str) -> Response:
    row = _owned_delivery_or_404(pid)
    if row.state == posting.CANCELLED:
        return Response(status_code=204)
    if row.state != posting.SCHEDULED:
        raise ContractHTTPError(
            409,
            "POST_NOT_CANCELLABLE",
            "Only deliveries that are still waiting can be cancelled.",
        )
    try:
        posting.cancel(pid)
    except ValueError as error:
        raise ContractHTTPError(409, "POST_NOT_CANCELLABLE", str(error)) from error
    return Response(status_code=204)


@fastapi_app.post("/api/schedule/{pid}/approve")
def approve_schedule(
    pid: str, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    if set(body) - {"allowBelowMinimum"} or not isinstance(
        body.get("allowBelowMinimum", False), bool
    ):
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose whether to post below-minimum clips."
        )
    row = _owned_delivery_or_404(pid)
    if row.state != posting.PENDING_REVIEW:
        raise ContractHTTPError(
            409, "DELIVERY_NOT_APPROVABLE", "This delivery is not waiting for approval."
        )
    _job, _clip, _account, reason, veto_until = _delivery_policy_target(
        row, allow_below_minimum=body.get("allowBelowMinimum", False)
    )
    if body.get("allowBelowMinimum", False):
        reason = "approved below minimum"
    now = time.time()
    scheduled_at = max(now, veto_until or now)
    try:
        posting.approve(pid, scheduled_at, veto_until, reason)
    except ValueError as error:
        raise ContractHTTPError(409, "DELIVERY_NOT_APPROVABLE", str(error)) from error
    with db.engine.connect() as conn:
        updated = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.id == int(pid),
                    db.posts.c.user_id == ctx.uid(),
                )
            )
        ).fetchone()
    if updated is None:
        raise RuntimeError("The approved delivery was not available after updating.")
    return _delivery_dto(updated)


@fastapi_app.patch("/api/schedule/{pid}")
def reschedule_delivery(pid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if set(body) != {"scheduledFor"}:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose a new scheduled date and time."
        )
    requested_at = _parse_wire_time(body["scheduledFor"])
    now = time.time()
    if requested_at <= now:
        raise ContractHTTPError(
            422, "INVALID_TIMESTAMP", "Choose a future date and time."
        )
    row = _owned_delivery_or_404(pid)
    if row.state != posting.SCHEDULED:
        raise ContractHTTPError(
            409, "POST_NOT_RESCHEDULABLE", "Only waiting deliveries can be rescheduled."
        )
    _job, _clip, _account, reason, veto_until = _delivery_policy_target(row)
    scheduled_at = max(requested_at, veto_until or requested_at)
    try:
        posting.reschedule(pid, scheduled_at, veto_until, reason)
    except ValueError as error:
        raise ContractHTTPError(409, "POST_NOT_RESCHEDULABLE", str(error)) from error
    with db.engine.connect() as conn:
        updated = conn.execute(
            db.posts.select().where(
                sa.and_(
                    db.posts.c.id == int(pid),
                    db.posts.c.user_id == ctx.uid(),
                )
            )
        ).fetchone()
    if updated is None:
        raise RuntimeError("The rescheduled delivery was not available after updating.")
    return _delivery_dto(updated)


@fastapi_app.get("/api/live/{jid}/status")
def live_status(jid: str) -> dict[str, Any]:
    job = _job_or_404(jid)
    session = live.mine(jid)
    snapshot = job.get("live") if isinstance(job.get("live"), dict) else {}
    if session is None and not snapshot:
        raise ContractHTTPError(
            404, "RESOURCE_NOT_FOUND", "This recording was not found."
        )

    if session is not None:
        with session.lock:
            snapshot = job.get("live") if isinstance(job.get("live"), dict) else {}
            is_recording = (
                not session.ended and not session.user_stopped and not session.finished
            )
            analysis_every = int(session.settings.get("ai_every_min", 3)) or 3
            max_clip_seconds = int(session.settings.get("max_len", 60))
            manual_requests = list(session.manual_requests.values())[-50:]
            available_end = session.samples / live.SR
            if session.seg_clock and session.seg_clock < available_end:
                available_end = session.seg_clock
            available_start = (
                session.segments[0][1] if session.segments else available_end
            )
            buffer_seconds = max(0, int(available_end - available_start))
            state = (
                "recording" if is_recording else "ended" if session.ended else "stopped"
            )
    else:
        is_recording = False
        analysis_every = int(snapshot.get("every_min", 3)) or 3
        max_clip_seconds = 60
        manual_requests = snapshot.get("manual_requests", [])
        buffer_seconds = int(snapshot.get("buffer_sec", 0) or 0)
        state = "ended" if job.get("status") == "done" else "stopped"

    observed_at = snapshot.get("observed_at")
    try:
        observed_time = float(observed_at) if observed_at is not None else time.time()
    except (TypeError, ValueError):
        observed_time = time.time()
    current_options = [1, 3, 5, 10, 15, 30]
    return {
        "jobId": jid,
        "state": state,
        "isRecording": is_recording,
        "observedAt": _wire_time(observed_time),
        "elapsedSeconds": float(snapshot.get("elapsed", job.get("duration", 0)) or 0),
        "bufferSeconds": buffer_seconds,
        "analysisEveryMin": analysis_every,
        "pendingClips": int(snapshot.get("pending_clips", 0) or 0),
        "level": snapshot.get("level")
        if isinstance(snapshot.get("level"), list)
        else [],
        "chat": snapshot.get("chat") if isinstance(snapshot.get("chat"), list) else [],
        "verdicts": snapshot.get("verdicts")
        if isinstance(snapshot.get("verdicts"), list)
        else [],
        "manualRequests": manual_requests if isinstance(manual_requests, list) else [],
        "checks": int(snapshot.get("checks", 0) or 0),
        "skipped": int(snapshot.get("skipped", 0) or 0),
        "tokens": int(snapshot.get("tokens", 0) or 0),
        "words": int(snapshot.get("words", 0) or 0),
        "limits": {
            "maxClipSeconds": max_clip_seconds,
            "analysisEveryMinOptions": current_options,
        },
    }


@fastapi_app.post("/api/live/{jid}/clip")
def request_live_clip(jid: str, body: dict[str, Any] = Body(...)) -> Response:
    if set(body) != {"seconds", "requestId"}:
        raise ContractHTTPError(
            400, "INVALID_REQUEST", "Choose a clip length and request ID."
        )
    seconds = body["seconds"]
    request_id = body["requestId"]
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, (int, float))
        or not isinstance(request_id, str)
        or not re.fullmatch(r"[\w-]{1,100}", request_id)
    ):
        raise ContractHTTPError(
            422, "INVALID_CLIP_DURATION", "Choose a valid clip length and try again."
        )
    job = _job_or_404(jid)
    session = live.mine(jid)
    if session is None:
        raise ContractHTTPError(
            409, "LIVE_NOT_RECORDING", "This recording is no longer active."
        )
    with session.lock:
        if session.ended or session.user_stopped or session.finished:
            raise ContractHTTPError(
                409, "LIVE_NOT_RECORDING", "This recording is no longer active."
            )
        maximum = int(session.settings.get("max_len", 60))
        available_end = session.samples / live.SR
        if session.seg_clock and session.seg_clock < available_end:
            available_end = session.seg_clock
        available_start = session.segments[0][1] if session.segments else available_end
        available = max(0.0, available_end - available_start)
    if seconds <= 0 or seconds > maximum or seconds > available:
        raise ContractHTTPError(
            422,
            "INVALID_CLIP_DURATION",
            "Choose a clip length within the available recording buffer.",
            {"maxClipSeconds": maximum, "bufferSeconds": round(available)},
        )
    try:
        result = session.clip_last(float(seconds), request_id)
    except ValueError as error:
        message = str(error)
        if "request ID" in message:
            raise ContractHTTPError(409, "REQUEST_ID_CONFLICT", message) from error
        raise ContractHTTPError(422, "INVALID_CLIP_DURATION", message) from error
    status = 200 if result.get("replayed") else 202
    return JSONResponse(
        status_code=status,
        content={
            "jobId": job["id"],
            "requestId": request_id,
            "state": result["state"],
            "clipId": result.get("clipId"),
            "replayed": bool(result.get("replayed")),
        },
    )


@fastapi_app.patch("/api/live/{jid}/settings")
def update_live_settings(jid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if set(body) != {"analysisEveryMin"}:
        raise ContractHTTPError(
            422, "INVALID_SETTING", "Choose a supported live setting."
        )
    every = body["analysisEveryMin"]
    supported = {1, 3, 5, 10, 15, 30}
    if isinstance(every, bool) or not isinstance(every, int) or every not in supported:
        raise ContractHTTPError(
            422,
            "INVALID_SETTING",
            "Choose one of the available AI check intervals.",
            {"analysisEveryMinOptions": sorted(supported)},
        )
    job = _job_or_404(jid)
    session = live.mine(jid)
    if session is None:
        raise ContractHTTPError(
            409, "LIVE_NOT_RECORDING", "This recording is no longer active."
        )
    with session.lock:
        if session.ended or session.user_stopped or session.finished:
            raise ContractHTTPError(
                409, "LIVE_NOT_RECORDING", "This recording is no longer active."
            )
        try:
            creators.update(str(job.get("creator") or ""), {"ai_every_min": every})
        except KeyError as error:
            raise ContractHTTPError(
                404, "RESOURCE_NOT_FOUND", "This recording was not found."
            ) from error
        session.settings["ai_every_min"] = every
    return {"jobId": jid, "analysisEveryMin": every}


# The look of one clip: its style, layout, captions, big text and trim. Sent by the editor.
# Changing only the post text saves on its own; changing the look makes the clip again.
_LOOK_KEYS = (
    "style",
    "layout",
    "captions",
    "hook",
    "start",
    "end",
    "look",
    "template",
    "aspectRatio",
)
_TEXT_KEYS = ("title", "description", "hashtags")


@fastapi_app.patch("/api/jobs/{jid}/clips/{cid}")
def patch_clip(jid: str, cid: str, body: dict[str, Any]) -> Any:
    job = _job_or_404(jid)
    _clip_or_404(job, cid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes as a group of settings.")
    look = {k: body[k] for k in _LOOK_KEYS if k in body}
    text = {k: body[k] for k in _TEXT_KEYS if k in body}
    try:
        if text:
            jobs.save_post_text(job, _clip_or_404(job, cid), text)
        if look:
            jobs.request_render(job["id"], cid, look)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return jobs.public(_job_or_404(jid))


def _fallback_post_copy(
    text: str, source_title: str, uploader: str, game: Any
) -> dict[str, Any]:
    """Post copy written without AI (provider unreachable): a title from the first
    spoken sentence, a plain description naming the source, and tags from what was
    actually said and named â€” never just generic filler."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    first = sentences[0] if sentences else ""
    title = (first or source_title or "Clip").strip()
    if len(title) > 70:
        title = title[:69].rstrip() + "â€¦"
    intro = ""
    if source_title:
        intro = f'From "{source_title}"'
        if uploader:
            intro += f" by {uploader}"
        intro += ". "
    description = (intro + " ".join(sentences[:2])).strip()
    if len(description) > 300:
        description = description[:297].rsplit(" ", 1)[0].rstrip() + "â€¦"

    # Stored hashtags are bare words (clean_hashtags strips any leading "#").
    tags: list[str] = []
    seen: set[str] = set()

    def add_tag(raw: Any) -> None:
        cleaned = re.sub(r"\W", "", str(raw or ""))[:30]
        if cleaned and cleaned.lower() not in seen:
            tags.append(cleaned)
            seen.add(cleaned.lower())

    for t in hashtags.make(text, source_title, uploader, game, limit=10):
        add_tag(t)
    for w in hashtags.keywords(text, source_title, count=10):
        add_tag(w)
    for t in hashtags.numbered(source_title):
        add_tag(t)
    for t in ("shorts", "clips", "viral", "fyp"):
        if len(tags) >= 8:
            break
        add_tag(t)
    return {"title": title, "description": description, "hashtags": tags[:12]}


@fastapi_app.post("/api/jobs/{jid}/clips/{cid}/generate-copy")
def generate_copy(jid: str, cid: str) -> dict[str, Any]:
    """Generate rich title, hook, description, transcript, and hashtags via AI and save to the clip."""
    _throttle(f"ai_write:{ctx.uid()}", 20, 60, "Too many AI requests. Wait a moment.")
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)

    text = (
        jobs.spoken_in(job, clip).strip() or str(clip.get("transcript") or "").strip()
    )
    if len(text.split()) < 4:
        has_transcript = bool(
            text
            or job.get("words")
            or clip.get("words")
            or (Path(job["dir"]) / "words.json").is_file()
        )
        if not has_transcript:
            raise HTTPException(503, "Transcript not available")
        raise HTTPException(400, "Too few words in this clip for AI to write about it.")

    game = job.get("game")
    uploader = job.get("uploader") or job.get("creator") or ""
    source_title = job.get("title") or (job.get("source") or {}).get("name") or ""

    prompt = brain._one_prompt(
        "Write compelling social media post metadata for this short clip. "
        "Create an intriguing hook (never 'WAIT FOR IT'), an informative 2-3 sentence description "
        "explaining what happens in the clip, and 10 diverse topic-specific hashtags.",
        text,
        source_title,
        uploader,
        game,
    )

    try:
        out, _model, _tokens = brain.ask_ai(prompt, purpose="Clip: post text")
        raw_item = brain._first(out)
        tidied = brain._tidy(raw_item, 0, 0, game) if raw_item else None
        if not tidied or not (tidied.get("title") or tidied.get("description")):
            tidied = _fallback_post_copy(text, source_title, uploader, game)
    except RuntimeError as e:
        if "not set up" in str(e):
            raise HTTPException(503, "The AI is not set up on this server.") from e
        logger.warning("AI post-copy generation failed (%s); using fallback copy", e)
        tidied = _fallback_post_copy(text, source_title, uploader, game)

    # A generic hook/title is the loudness fallback we are replacing; never save it back.
    if (tidied.get("hook") or "").strip().upper() in {"WAIT FOR IT", "WATCH THIS"} or (
        (tidied.get("title") or "").strip().lower() == "loud moment"
        and not (tidied.get("description") or "").strip()
    ):
        tidied = _fallback_post_copy(text, source_title, uploader, game)

    updates = {
        "title": tidied["title"],
        "hook": tidied.get("hook") or tidied["title"].upper()[:45],
        "description": tidied.get("description", ""),
        "hashtags": tidied.get("hashtags", []),
        "transcript": text,
    }
    try:
        jobs.save_post_text(job, clip, updates)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    return {"ok": True, **updates}


_TEXT_SAVE_KEYS = ("title", "description", "hook", "hashtags", "transcript")


@fastapi_app.post("/api/jobs/{jid}/clips/{cid}/text")
@fastapi_app.patch("/api/jobs/{jid}/clips/{cid}/text")
def save_clip_text(
    jid: str, cid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    """Save manually entered hook/title/description/hashtags for a clip.

    No AI call and no transcript/word-count requirement, so short or
    music-heavy clips that generate-copy rejects (400/503) can still be
    given copy by hand. Saves to the clip and its sidecar .json without
    re-rendering the video.
    """
    job = _job_or_404(jid)
    clip = _clip_or_404(job, cid)
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the changes as a group of settings.")
    changes = {k: body[k] for k in _TEXT_SAVE_KEYS if k in body}
    if not changes:
        raise HTTPException(
            400,
            "Send at least one of title, description, hook, hashtags, transcript.",
        )
    try:
        jobs.save_post_text(job, clip, changes)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {
        "ok": True,
        "title": clip.get("title"),
        "hook": clip.get("hook"),
        "description": clip.get("description"),
        "hashtags": clip.get("hashtags"),
        "transcript": clip.get("transcript"),
    }


@fastapi_app.get("/api/jobs/{jid}/stages")
def get_job_stages(jid: str) -> dict[str, Any]:
    job = _job_or_404(jid)
    return stages.load(jobs.job_dir(job["id"]))


@fastapi_app.delete("/api/jobs/{jid}/stages")
def clear_job_stages(jid: str, stage: str | None = None) -> dict[str, Any]:
    job = _job_or_404(jid)
    stages.forget(jobs.job_dir(job["id"]), stage)
    ctx.bump()
    return {"ok": True}


@fastapi_app.get("/api/preview")
def link_preview(request: Request, url: str = "") -> Any:
    url = url.strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(
            400, "Paste a full link to a YouTube, Twitch or Kick video."
        )
    me_user = _me(request)
    if not me_user:
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle(f"preview:{me_user.id}", 12, 60)
    except auth.AuthError as e:
        raise HTTPException(429, "Too many links at once.") from e
    try:
        return media.preview(url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e)) from e
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(422, "Couldn't open that video.") from e


async def enforce_daily_token_quota(
    user_id: str = Depends(ctx.uid),
) -> None:
    """FastAPI dependency that enforces per-user daily token ceiling."""
    if _has_user_byok_key(user_id):
        return

    with db.engine.connect() as conn:
        used_tokens = await ai_telemetry.get_user_tokens_last_24h(conn, user_id)

    if used_tokens >= DAILY_TOKEN_CEILING:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Daily AI token quota exceeded ({used_tokens:,} / "
                f"{DAILY_TOKEN_CEILING:,} tokens in the last 24h)."
            ),
            headers={"Retry-After": "3600"},
        )


@fastapi_app.post("/api/jobs")
def create_from_link(
    body: dict[str, Any] = Body(...),
) -> Any:
    _need_verified()
    _quota()
    _throttle("newjob:" + ctx.uid(), 30, 600)
    url = str(body.get("url", "")).strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link.")
    creator = str(body.get("creator") or "") or None
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        opts = jobs.clean_options(body.get("options") or {})
    except (ValueError, TypeError) as e:
        raise HTTPException(
            400, str(e) if isinstance(e, ValueError) else "Those options aren't valid."
        ) from e
    try:
        media.check_youtube(url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e)) from e
    with _create_lock:
        _job_slots()
        job = jobs.create(
            {"type": "url", "url": url, "name": url},
            opts,
            creator=creator,
        )
    seen = media._PREVIEWS.get(url)
    if seen:
        job.update(
            title=seen["title"], uploader=seen["uploader"], duration=seen["duration"]
        )
        if media.save_thumb(jobs.job_dir(job["id"]), url=url):
            job["thumb"] = True
        jobs.save(job)
    return jobs.public(job)


# ================================================================ Inbox API


@fastapi_app.get("/api/inbox")
def list_inbox() -> dict[str, Any]:
    all_jobs = jobs.list_jobs()
    inbox: list[dict[str, Any]] = []
    for job in all_jobs:
        for clip in job["clips"]:
            if (
                clip.get("status") == "done"
                and not clip.get("posted")
                and not clip.get("rejected")
            ):
                already_queued = False
                for post_list in clip.get("posts", {}).values():
                    state = post_list.get("state", post_list.get("status"))
                    if state in (
                        posting.OPEN_STATES
                        + (posting.PENDING_REVIEW, posting.PUBLISHED)
                    ):
                        already_queued = True
                        break
                if not already_queued:
                    transcript = clip.get("transcript") or jobs.spoken_in(job, clip)
                    inbox.append(
                        {
                            "jobId": job["id"],
                            "clipId": clip["id"],
                            "clipVersion": int(clip.get("version", 0)),
                            "clip": {**clip, "transcript": transcript},
                            "creator": job["creator"],
                            "title": clip.get("title") or clip.get("hook") or "Clip",
                            "score": clip.get("score", 0),
                            "duration": clip.get("end", 0) - clip.get("start", 0),
                            "file": clip.get("file"),
                            "cover": clip.get("cover"),
                            "thumb": clip.get("thumb"),
                            "start": clip.get("start"),
                            "end": clip.get("end"),
                            "transcript": transcript,
                        }
                    )
    inbox.sort(key=lambda x: -float(x["score"]))
    return {"clips": inbox}


@fastapi_app.get("/api/autopilot/status")
def autopilot_status() -> dict[str, Any]:
    all_creators = creators.all_creators()
    status_rows: list[dict[str, Any]] = []
    for c in all_creators:
        status_rows.append(
            {
                "creatorId": c["id"],
                "creatorName": c["name"],
                "autopost": c.get("autopost", False),
                "autonomy": c.get("autonomy", 1),
                "accounts": c.get("accounts", []),
                "postMinScore": c.get("post_min_score", 0),
                "dailyCap": c.get("daily_cap", 3),
                "postGapMin": c.get("post_gap_min", 120),
                "vetoWindowS": c.get("veto_window_s", 3600),
            }
        )
    settings_data = accounts.settings()
    return {
        "creators": status_rows,
        "globalPaused": bool(settings_data.get("paused", False)),
    }


@fastapi_app.put("/api/creators/{cid}/autonomy")
def set_creator_autonomy(
    request: Request, cid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "Creator not found")
    level = body.get("level")
    if level is None or not isinstance(level, int) or level < 0 or level > 3:
        raise HTTPException(400, "Autonomy level must be 0, 1, 2, or 3")
    creators.update(cid, {"autonomy": level})
    return {"ok": True, "autonomy": level}


@fastapi_app.put("/api/settings/posting")
def set_posting_settings(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    settings_data = accounts.settings()
    if "paused" in body:
        settings_data["paused"] = bool(body["paused"])
        accounts.save_settings(settings_data)
    return {"ok": True, "paused": bool(settings_data["paused"])}


@fastapi_app.post("/api/upload")
def create_from_file(
    file: UploadFile = File(...), options: str = Form(""), creator: str = Form("")
) -> Any:
    _need_verified()
    _quota()
    name, ext = _safe_video_name_and_ext(file.filename)
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    try:
        raw_opts = json.loads(options) if options else {}
        if not isinstance(raw_opts, dict):
            raise TypeError("Options must be an object.")
        opts = jobs.clean_options(raw_opts)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e
    _job_slots()
    updir = (config.TMP_DIR / "uploads").resolve()
    updir.mkdir(parents=True, exist_ok=True)
    name_safe = os.path.basename(name)  # prevent path traversal in filename
    tmp = (updir / f"{os.urandom(8).hex()}{name_safe}").resolve()
    if not tmp.is_relative_to(updir):
        raise HTTPException(400, "Invalid upload path.")
    limit, size = config.MAX_UPLOAD_MB * 1024 * 1024, 0
    try:
        with tmp.open("wb") as f:
            while chunk := file.file.read(4 * 1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "That file is too big.")
                f.write(chunk)
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create(
                    {"type": "file", "path": str(tmp), "name": name},
                    opts,
                    enqueue=False,
                    creator=creator or None,
                )
        except (ValueError, TypeError) as e:
            raise HTTPException(400, "Those options aren't valid.") from e
        _disk.pop(ctx.uid(), None)
        job_root = Path(jobs.job_dir(job["id"])).resolve()
        dest = (job_root / f"source{ext}").resolve()
        if not dest.is_relative_to(job_root):
            raise HTTPException(400, "Invalid destination path.")
        shutil.move(str(tmp), str(dest))
    finally:
        tmp.unlink(missing_ok=True)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


# ================================================================ chunked uploads


_UP_ROOT: Path | None = None


def _up_root() -> Path:
    global _UP_ROOT
    if _UP_ROOT is None:
        _UP_ROOT = (config.TMP_DIR / "uploads").resolve()
        _UP_ROOT.mkdir(parents=True, exist_ok=True)
    return _UP_ROOT


def _up_dir(upid: str) -> Path | None:
    if not _UPID_RE.fullmatch(upid):
        return None
    root = _up_root().resolve()
    candidate = (root / f"up-{upid}").resolve()
    if candidate.parent != root:
        return None
    return candidate


def _up_get(upid: str) -> dict[str, Any] | None:
    d = _up_dir(upid)
    if not d or not d.is_dir():
        return None
    meta_file = (d / "meta.json").resolve()
    if not meta_file.is_relative_to(d) or not meta_file.is_file():
        return None
    try:
        loaded = json.loads(meta_file.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except (OSError, ValueError):
        return None


def _up_sweep() -> None:
    now = time.time()
    uid = ctx.uid()
    root = _up_root().resolve()
    for entry in root.glob("up-*"):
        d = entry.resolve()
        if not d.is_relative_to(root) or not d.is_dir():
            continue
        try:
            meta_file = (d / "meta.json").resolve()
            if not meta_file.is_relative_to(d) or not meta_file.is_file():
                continue
            m = json.loads(meta_file.read_text(encoding="utf-8"))
            if m.get("user") != uid:
                continue
            mtime = d.stat().st_mtime
            if now - mtime > 900:
                shutil.rmtree(d, ignore_errors=True)
        except (OSError, ValueError):
            pass


@fastapi_app.post("/api/upload/start")
def upload_start(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _need_verified()
    _job_slots()
    _quota()
    try:
        auth.throttle("upstart:" + ctx.uid(), 30, 600)
    except auth.AuthError as e:
        raise HTTPException(429, "Too many upload starts. Wait a moment.") from e
    name, ext = _safe_video_name_and_ext(str(body.get("name") or "video.mp4"))
    size = body.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise HTTPException(400, "Bad file size.")
    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(
            413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB."
        )
    creator = str(body.get("creator") or "")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such creator")
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    try:
        jobs.clean_options(opts)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e
    _up_sweep()
    mine = 0
    root = _up_root().resolve()
    for entry in root.glob("up-*"):
        d_item = entry.resolve()
        if not d_item.is_relative_to(root):
            continue
        try:
            meta_file = (d_item / "meta.json").resolve()
            if meta_file.is_relative_to(d_item) and meta_file.is_file():
                mine += (
                    json.loads(meta_file.read_text(encoding="utf-8")).get("user")
                    == ctx.uid()
                )
        except (OSError, ValueError):
            pass
    if mine >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(
            429, f"You already have {mine} uploads in progress. Let one finish first."
        )
    part = config.UPLOAD_PART_MB * 1024 * 1024
    upid = os.urandom(12).hex()
    d = _up_dir(upid)
    if not d:
        raise HTTPException(500, "Could not initialize upload.")
    d.mkdir()
    meta = {
        "user": ctx.uid(),
        "name": name,
        "ext": ext,
        "size": size,
        "part": part,
        "parts": -(-size // part),
        "options": opts,
        "creator": creator,
        "t": time.time(),
    }
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return {"id": upid, "part": part, "parts": meta["parts"]}


@fastapi_app.put("/api/upload/{upid}/{n}")
async def upload_part(request: Request, upid: str, n: int) -> dict[str, Any]:
    d = _up_dir(upid)
    meta = _up_get(upid)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    if not 0 <= n < meta["parts"]:
        raise HTTPException(400, "No such piece.")
    want = (
        meta["part"]
        if n < meta["parts"] - 1
        else meta["size"] - meta["part"] * (meta["parts"] - 1)
    )
    tmp = (d / f"{n:05d}.{os.urandom(4).hex()}.tmp").resolve()
    final_part = (d / f"{n:05d}.part").resolve()
    if not tmp.is_relative_to(d) or not final_part.is_relative_to(d):
        raise HTTPException(400, "Invalid piece path.")
    got = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > want:
                    raise HTTPException(400, "That piece is the wrong size.")
                f.write(chunk)
        if got != want:
            raise HTTPException(400, "That piece is the wrong size.")
        tmp.replace(final_part)
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "n": n}


@fastapi_app.post("/api/upload/{upid}/finish")
def upload_finish(upid: str) -> Any:
    d = _up_dir(upid)
    meta = _up_get(upid)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    safe_ext = VIDEO_EXT_MAP.get(str(meta.get("ext") or "").lower())
    if not safe_ext:
        raise HTTPException(400, "Invalid upload format.")
    _need_verified()
    _quota()
    try:
        _create_lock.acquire()
        meta_file = (d / "meta.json").resolve()
        if not meta_file.is_relative_to(d) or not meta_file.is_file():
            raise HTTPException(404, "This upload is gone.")
        parts: list[Path] = []
        for idx in range(int(meta["parts"])):
            p = (d / f"{idx:05d}.part").resolve()
            if not p.is_relative_to(d) or not p.is_file():
                raise HTTPException(409, "A piece is missing.")
            parts.append(p)
        updir = (config.TMP_DIR / "uploads").resolve()
        updir.mkdir(parents=True, exist_ok=True)
        tmp = (updir / f"{os.urandom(8).hex()}{safe_ext}").resolve()
        if not tmp.is_relative_to(updir):
            raise HTTPException(400, "Invalid upload path.")
        try:
            with tmp.open("wb") as out:
                for p in parts:
                    with p.open("rb") as part_in:
                        shutil.copyfileobj(part_in, out, length=1024 * 1024)
                    p.unlink(missing_ok=True)
            shutil.rmtree(d, ignore_errors=True)
            name, _ = _safe_video_name_and_ext(str(meta.get("name") or "video.mp4"))
            opts = meta.get("options") or {}
            job = jobs.create(
                {"type": "file", "path": str(tmp), "name": name},
                opts,
                enqueue=False,
                creator=meta.get("creator") or None,
            )
            _disk.pop(ctx.uid(), None)
            job_root = Path(jobs.job_dir(job["id"])).resolve()
            dest = (job_root / f"source{safe_ext}").resolve()
            if not dest.is_relative_to(job_root):
                raise HTTPException(400, "Invalid destination path.")
            shutil.move(str(tmp), str(dest))
        finally:
            tmp.unlink(missing_ok=True)
        job["source"]["path"] = str(dest)
        jobs.enqueue(job)
        return jobs.public(job)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to finish chunked upload %s", upid)
        raise HTTPException(400, "Couldn't finish the upload.") from None
    finally:
        with contextlib.suppress(RuntimeError):
            _create_lock.release()


@fastapi_app.delete("/api/upload/{upid}")
def upload_cancel(upid: str) -> dict[str, Any]:
    d = _up_dir(upid)
    meta = _up_get(upid)
    if not d or not meta:
        raise HTTPException(404, "No such upload.")
    if meta["user"] != ctx.uid():
        raise HTTPException(404, "No such upload.")
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


# ================================================================ creators


@fastapi_app.get("/api/creators")
def list_creators() -> list[Any]:
    return list(creators.all_creators())


@fastapi_app.post("/api/creators")
def create_creator(body: schemas.CreatorCreate) -> dict[str, Any]:
    name = str(body.name).strip()
    if not name:
        raise HTTPException(400, "Name is required")
    creator = creators.create({"name": name})
    return {"id": creator["id"], "name": creator["name"]}


@fastapi_app.get("/api/creators/{cid}")
def get_creator(cid: str) -> Any:
    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "No such creator")
    return creator


@fastapi_app.put("/api/creators/{cid}")
def update_creator(cid: str, body: schemas.CreatorUpdate) -> Any:
    try:
        return creators.update(cid, body.model_dump(exclude_unset=True))
    except KeyError as e:
        raise HTTPException(404, "No such creator") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, "Those options aren't valid.") from e


@fastapi_app.delete("/api/creators/{cid}")
def delete_creator(cid: str) -> dict[str, Any]:
    if not creators.delete(cid):
        raise HTTPException(404, "No such creator")
    return {"ok": True}


@fastapi_app.post("/api/creators/{cid}/live/start")
def start_creator_live(cid: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Start a live recording session for a creator, or return the active session."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from . import live as live_mod
    from .db import engine, live_streams_table
    from .routers.live import _detect_platform, _resolve_manifest_url

    creator = creators.get(cid)
    if not creator:
        raise HTTPException(404, "No such creator")

    existing = live_mod.active_for(cid)
    job_id = existing.job["id"] if existing else None
    if not job_id:
        url = str(body.get("url", "")).strip() or None
        try:
            job = live_mod.start_session(creator, url)
            job_id = str(job["id"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    src_url = live_mod.normalize(str(body.get("url") or creator.get("channel") or ""))
    hls_url = ""
    try:
        hls_url, _ = _resolve_manifest_url(src_url)
    except Exception as exc:  # noqa: BLE001 - non-HLS sources simply have no manifest URL
        logger.debug("Could not resolve HLS manifest for %s: %s", src_url, exc)

    with engine.begin() as conn:
        found = conn.execute(
            select(live_streams_table).where(live_streams_table.c.id == job_id)
        ).first()
        if not found:
            now = datetime.now(UTC)
            conn.execute(
                live_streams_table.insert().values(
                    id=job_id,
                    platform=_detect_platform(src_url),
                    source_url=src_url,
                    hls_url=hls_url,
                    title=f"{creator.get('name', 'Creator')} Live",
                    creator_name=creator.get("name", "Creator"),
                    thumbnail_url=creator.get("avatar"),
                    viewer_count=None,
                    status="live",
                    started_at=now,
                    updated_at=now,
                )
            )
    return {"jobId": job_id, "streamId": job_id}


@fastapi_app.post("/api/creators/{creator_id}/clip-live")
def clip_creator_live(
    creator_id: str, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    return start_creator_live(creator_id, body)


# ================================================================ live discovery


def _feature_off(enabled: bool) -> None:
    if not enabled:
        raise HTTPException(404, "Not Found")


@fastapi_app.get("/api/discover/img")
def discover_image(u: str = "", w: str = "640") -> Response:
    _feature_off(config.DISCOVER or config.CAMPAIGNS)
    _throttle("img:" + ctx.uid(), 600, 60)
    try:
        data, media_type = discover.image(u, w)
    except discover.BadImage as e:
        raise HTTPException(404, "Not Found") from e
    max_age = 240 if "previews-" in urlparse(u).path else 3600
    return Response(
        data,
        media_type=media_type,
        headers={"Cache-Control": f"private, max-age={max_age}"},
    )


@fastapi_app.get("/api/discover/live")
def discover_live(lang: str = "en", kind: str = "all") -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover:" + ctx.uid(), 40, 60)
    try:
        return _lookup(discover.top_live, lang, kind)
    except discover.Unavailable as e:
        raise HTTPException(503, str(e)) from e


@fastapi_app.get("/api/discover/famous")
def discover_famous() -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover:" + ctx.uid(), 40, 60)
    try:
        return _lookup(discover.famous)
    except discover.Unavailable as e:
        raise HTTPException(503, str(e)) from e


@fastapi_app.get("/api/discover/search")
def discover_search(q: str = "") -> dict[str, Any]:
    _feature_off(config.DISCOVER)
    _throttle("discover-search:" + ctx.uid(), 30, 60)
    try:
        return _lookup(discover.search, q)
    except discover.Unavailable as e:
        raise HTTPException(503, str(e)) from e


# ================================================================ campaigns


@fastapi_app.get("/api/campaigns")
def list_campaigns() -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        return _lookup(campaigns.merged)
    except campaigns.Unavailable as e:
        raise HTTPException(503, str(e)) from e


@fastapi_app.get("/api/campaigns/{cid}")
def get_campaign(cid: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    _throttle("campaigns:" + ctx.uid(), 60, 60)
    try:
        return _lookup(campaigns.detail_for_user, cid)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, str(e)) from e


@fastapi_app.post("/api/campaigns")
def create_campaign(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    imported_id = str(body.get("imported_id") or "").strip()
    try:
        imported = campaigns.detail(imported_id) if imported_id else None
        if imported_id and imported is None:
            raise campaigns.NotFound(imported_id)
        return campaigns.own_create(body, imported)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such public campaign") from e
    except campaigns.Unavailable as e:
        raise HTTPException(503, str(e)) from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


def _campaign_key_or_400(key: str) -> str:
    checked = (key or "").strip()
    if not re.fullmatch(
        r"(?:[0-9a-f]{8}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
        checked,
    ):
        raise HTTPException(400, "Invalid campaign key")
    return checked


@fastapi_app.put("/api/campaigns/{key}")
def update_campaign(key: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        return campaigns.own_update(key, body)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@fastapi_app.delete("/api/campaigns/{key}")
def delete_campaign(key: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    if not campaigns.own_delete(key):
        raise HTTPException(404, "No such campaign")
    return {"ok": True}


@fastapi_app.post("/api/campaigns/{key}/logo")
async def upload_campaign_logo(
    key: str, file: UploadFile = File(...)
) -> dict[str, Any]:
    try:
        _feature_off(config.CAMPAIGNS)
        key = _campaign_key_or_400(key)
        if campaigns.get_own(key) is None:
            raise campaigns.NotFound(key)
        max_bytes = config.MAX_LOGO_MB * 1024 * 1024
        data = await file.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(
                413, f"That picture is too big. The limit is {config.MAX_LOGO_MB} MB."
            )
        saved = campaigns.set_logo(key, data)
        _disk.pop(ctx.uid(), None)
        return saved
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    except campaigns.StorageFull as e:
        raise HTTPException(507, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await file.close()


@fastapi_app.get("/api/campaigns/{key}/logo")
def get_campaign_logo(key: str) -> Response:
    _feature_off(config.CAMPAIGNS)
    key = _campaign_key_or_400(key)
    try:
        logo = campaigns.logo_file(key)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e
    if logo is None:
        raise HTTPException(404, "No campaign logo")
    path, media_type = logo
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


@fastapi_app.post("/api/campaigns/{key}/use")
def use_campaign(key: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    creator_id = str(body.get("creator_id") or "")
    try:
        return campaigns.use(key, creator_id)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign or creator") from e


@fastapi_app.get("/api/campaigns/{key}/usage")
def campaign_usage(key: str) -> dict[str, Any]:
    _feature_off(config.CAMPAIGNS)
    try:
        return campaigns.usage(key)
    except campaigns.NotFound as e:
        raise HTTPException(404, "No such campaign") from e


# ================================================================ account


@fastapi_app.post("/api/account/delete")
def delete_account(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    if not config.ACCOUNTS:
        raise HTTPException(409, "Account deletion is not available.")
    user = _me(request)
    if not user:
        raise HTTPException(401, "Please sign in.")
    confirm = str(body.get("confirm", ""))
    if confirm != user.email:
        raise HTTPException(409, "Email confirmation does not match.")
    account.delete_account(user.id)
    return {"ok": True}


# ================================================================ youtube cookies


@fastapi_app.get("/api/youtube-cookies")
def yt_cookies_get(request: Request) -> dict[str, Any]:
    _admin(request)
    f = config.YT_COOKIES
    return {
        "saved": f.is_file(),
        "updated": int(f.stat().st_mtime) if f.is_file() else 0,
    }


@fastapi_app.put("/api/youtube-cookies")
def yt_cookies_put(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    _admin(request)
    f = config.YT_COOKIES.resolve()
    text = str(body.get("text") or "")
    if body.get("remove"):
        f.unlink(missing_ok=True)
    else:
        rows = [
            line.split("\t")
            for line in text.splitlines()
            if line.strip() and not line.startswith("# ")
        ]
        if len(text) > 1_000_000 or not any(
            len(r) == 7 and _is_youtube_cookie_domain(r[0]) for r in rows
        ):
            raise HTTPException(
                400,
                "That doesn't look like a cookies.txt file with YouTube cookies in it. Export it "
                'from a browser signed in to YouTube, with an extension such as "Get cookies.txt LOCALLY".',
            )
        text = (
            text
            if text.startswith("# Netscape")
            else "# Netscape HTTP Cookie File\n" + text
        )
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        with contextlib.suppress(OSError):
            f.chmod(0o600)
    media._yt_refused_until = 0.0
    return yt_cookies_get(request)


# ================================================================ settings


@fastapi_app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    # Masked view: secret settings come back as booleans ("is one saved"),
    # never as the stored values themselves.
    return accounts.public_settings()


@fastapi_app.put("/api/settings")
def update_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from pydantic import ValidationError

    # Schema-declared fields keep their validation; alert/webhook settings in
    # accounts.SETTING_DEFAULTS (discord_webhook, custom_webhook, telegram_*,
    # whatsapp_*, sms_*) pass through and are allowlisted + validated (webhook
    # URLs must be http/https URLs) by save_settings.
    declared = {
        k: v for k, v in body.items() if k in schemas.SettingsUpdate.model_fields
    }
    try:
        patch: dict[str, Any] = schemas.SettingsUpdate.model_validate(
            declared
        ).model_dump(exclude_unset=True)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()) from exc
    for k in accounts.SETTING_DEFAULTS:
        if k in body and k not in patch:
            patch[k] = body[k]
    try:
        accounts.save_settings(patch)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return accounts.public_settings()


# ================================================================ AI settings


@fastapi_app.get("/api/ai")
def get_ai(request: Request) -> dict[str, Any]:
    _admin(request)
    current = ai.current()
    key_str = ai.key()
    key_hint = key_str[-4:] if len(key_str) >= 4 else ""
    return {
        "ready": ai.ready(),
        "has_key": bool(key_str),
        "provider": current.get("provider", ""),
        "protocol": current.get("protocol", ""),
        "model": current.get("models", [""])[0] if current.get("models") else "",
        "models": current.get("models", []),
        "base_url": current.get("base_url", ""),
        "key_hint": key_hint,
        "protocols": [
            {
                "id": protocol_id,
                "label": values[0],
                "base_url_example": values[1],
                "base_url_hint": values[2],
            }
            for protocol_id, values in ai.API_PROTOCOLS.items()
        ],
        "providers": [
            {"id": p, "label": ai.PROVIDERS[p][0], "models": ai.PROVIDERS[p][4]}
            for p in ai.PROVIDERS
        ],
        "task_routing": current.get("task_routing", {}),
        "fallback_models": current.get("fallback_models", {}),
    }


@fastapi_app.put("/api/ai")
def update_ai(request: Request, body: schemas.AICreate) -> dict[str, Any]:
    _admin(request)
    provider = str(body.provider).strip()
    key = str(body.key).strip() if body.key else ""
    models_str = str(body.models).strip() if body.models else ""
    base_url = str(body.base_url).strip() if body.base_url else ""

    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    if provider not in ai.NO_KEY and not key:
        current = ai.current()
        if current.get("provider") != provider or not current.get("key"):
            raise HTTPException(400, "Key required for this provider")
    if provider != "ollama" and not models_str:
        raise HTTPException(400, "At least one model is required")
    if provider == "custom" and not base_url:
        raise HTTPException(400, "Custom provider needs a base URL")

    model_list = (
        [m.strip() for m in models_str.split(",") if m.strip()] if models_str else []
    )
    try:
        ai.save(
            provider,
            model_list,
            base_url,
            key if key else None,
            protocol_id=body.protocol,
            task_routing=body.task_routing,
            fallback_models=body.fallback_models,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    usage.forget_all()
    return get_ai(request)


@fastapi_app.patch("/api/ai")
def patch_ai(request: Request, body: schemas.AIUpdate) -> dict[str, Any]:
    """Partial update of AI provider settings.

    PATCH-safe: empty or omitted `key` preserves the existing encrypted key,
    so clients can rotate base_url or models without losing credentials.
    Missing fields fall back to the current saved values.
    """
    _admin(request)
    current = ai.current()

    provider = str(body.provider or current.get("provider") or "").strip()
    protocol = str(
        body.protocol or current.get("protocol") or config.AI_PROTOCOL
    ).strip()
    if body.models is not None:
        models_str = (
            ", ".join(body.models)
            if isinstance(body.models, list)
            else str(body.models).strip()
        )
    elif isinstance(current.get("models"), list):
        models_str = ", ".join(current["models"])
    else:
        models_str = str(current.get("models") or "").strip()
    base_url = str(body.base_url or current.get("base_url") or "").strip()

    # Resolve key: PATCH-safe â€” empty/omitted preserves existing key
    new_key = None
    if body.key is not None:
        new_key = str(body.key).strip() or None

    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    if provider not in ai.NO_KEY and not new_key:  # noqa: SIM102
        if current.get("provider") != provider or not current.get("key"):
            raise HTTPException(400, "Key required for this provider")
    if provider != "ollama" and not models_str:
        raise HTTPException(400, "At least one model is required")
    if provider == "custom" and not base_url:
        raise HTTPException(400, "Custom provider needs a base URL")

    model_list = (
        [m.strip() for m in models_str.split(",") if m.strip()] if models_str else []
    )

    # Merge task_routing and fallback_models at key level so partial PATCH
    # updates (e.g. only scoring fallback) preserve existing bindings.
    current_routing = current.get("task_routing") or {}
    current_fallbacks = current.get("fallback_models") or {}
    if body.task_routing is not None:
        current_routing = {**current_routing, **body.task_routing}
    if body.fallback_models is not None:
        current_fallbacks = {**current_fallbacks, **body.fallback_models}

    try:
        ai.save(
            provider,
            model_list,
            base_url,
            new_key,
            protocol_id=protocol,
            task_routing=current_routing or None,
            fallback_models=current_fallbacks or None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    usage.forget_all()
    return get_ai(request)


@fastapi_app.get("/api/usage")
def ai_usage() -> dict[str, Any]:
    creator_names = {str(c["id"]): str(c["name"]) for c in creators.all_creators()}
    return usage.summary(creator_names)


@fastapi_app.post("/api/ai/models")
def list_ai_models(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    _admin(request)
    provider = str(body.get("provider", "")).strip()
    key = str(body.get("key", "")).strip()
    base_url = str(body.get("base_url", "")).strip()
    protocol_id = body.get("protocol")
    if not provider or provider not in ai.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if base_url and not isHttpUrl(base_url):
        raise HTTPException(400, "base_url must be an http or https URL")
    effective_key = key
    if not effective_key:
        current = ai.current()
        if current.get("provider") == provider:
            effective_key = ai.key().strip()

    if provider not in ai.NO_KEY and not effective_key:
        raise HTTPException(400, "API key is required")

    try:
        models = ai.list_models(
            provider,
            address=base_url,
            with_key=effective_key,
            protocol_id=str(protocol_id) if protocol_id is not None else None,
        )
        return {"models": models}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from None


@fastapi_app.post("/api/ai/test")
def test_ai(
    request: Request, body: dict[str, Any] = Body(default={})
) -> dict[str, Any]:
    _admin(request)
    try:
        result = ai.test()
        return {
            "ok": True,
            "model": result.get("model", ""),
            "ok_result": result.get("ok", False),
        }
    except ai.AIError as e:
        raise HTTPException(502, str(e)) from None
    except ValueError:
        logger.exception("AI test failed due to invalid configuration or input")
        return {"ok": False, "model": "", "ok_result": False, "error": "AI test failed"}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            502, str(exc) or "Failed to connect to AI provider."
        ) from None


@fastapi_app.get("/api/ai/usage")
def read_ai_usage(
    task: str | None = Query(
        default=None,
        description="Optional pipeline task filter",
        pattern="^(scoring|captions|chat)$",
    ),
    user_id: str = Depends(ctx.uid),
) -> dict[str, Any]:
    from datetime import timedelta

    since = datetime.now(UTC) - timedelta(days=30)
    # The AI telemetry table is part of the in-progress AI work; if it has not
    # been created yet, report empty usage instead of failing the settings page.
    try:
        with db.engine.connect() as conn:
            usage = ai_telemetry.get_user_usage_summary(conn, user_id, since, task=task)
    except Exception:  # noqa: BLE001 - telemetry table may not exist yet
        usage = []
    return {
        "task": task or "all",
        "usage": usage,
    }


# ---- Daily token quota enforcement -----------------------------------------

DAILY_TOKEN_CEILING = int(os.environ.get("CLIPGRID_DAILY_TOKEN_CEILING", "2000000"))


def _has_user_byok_key(user_id: str) -> bool:
    """Return True if the user has their own AI key configured (BYOK)."""
    try:
        current_ai = ai.current()
        if not current_ai:
            return False
        # If provider is in NO_KEY, it's a local provider, no quota needed
        if current_ai.get("provider") in ai.NO_KEY:
            return True
        # Check if user has a key saved
        key_str = ai.key()
        return bool(key_str)
    except Exception:  # noqa: BLE001
        return False


# ================================================================ media / clips


@fastapi_app.get("/media/{job_id}/{filename}")
def serve_media(job_id: str, filename: str, download: str = "") -> FileResponse:
    # Guard against path traversal in the filename parameter
    filename = os.path.basename(filename)
    if not _SAFE_FILENAME_RE.fullmatch(filename) or filename in (".", ".."):
        raise HTTPException(400, "Invalid filename")
    job = _job_or_404(job_id)
    # the clip's video, or the still picture taken from it (used by the editor's preview)
    clip = next(
        (
            c
            for c in job["clips"]
            if c.get("file") == filename or c.get("cover") == filename
        ),
        None,
    )
    if not clip:
        raise HTTPException(404, "No such clip")
    is_cover = clip.get("cover") == filename and clip.get("file") != filename
    base_dir = Path(job["dir"]).resolve()
    clips_dir = (base_dir / "clips").resolve()
    candidates = [
        (base_dir / filename).resolve(),
        (clips_dir / filename).resolve(),
    ]
    resolved = next(
        (
            p
            for p in candidates
            if p.is_file()
            and (p.is_relative_to(base_dir) or p.is_relative_to(clips_dir))
        ),
        None,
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


# ================================================================ apps / OAuth config


@fastapi_app.get("/api/apps")
def get_apps(request: Request) -> dict[str, Any]:
    _admin(request)
    res: dict[str, Any] = accounts.apps_public()
    return res


@fastapi_app.put("/api/apps")
def update_app(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _admin(request)
    platform = str(body.get("platform", "")).strip()
    client_id = str(body.get("client_id", "")).strip()
    client_secret = str(body.get("client_secret", "")).strip()
    login_config_id = str(body.get("login_config_id", "")).strip()
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(400, "Unknown platform")
    try:
        accounts.save_app(platform, client_id, client_secret, login_config_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {platform: accounts.apps_public()[platform]}


@fastapi_app.get("/oauth/{platform}/start")
def connect_start(platform: str) -> RedirectResponse:
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    try:
        return RedirectResponse(accounts.connect_url(platform), 303)
    except ValueError as e:
        return _back(connect_error=str(e))


@fastapi_app.get("/oauth/{platform}/callback")
def connect_callback(
    platform: str,
    code: str = "",
    state: str = "",
    error: str = "",
    error_description: str = "",
    error_reason: str = "",
) -> RedirectResponse:
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    name = accounts.PLATFORM_NAMES[platform]
    if error or not code:
        why = (
            "you cancelled"
            if error in ("access_denied",) or error_reason == "user_denied"
            else (error_description or error or "no sign-in code came back")
        )
        return _back(connect_error=f"{name} was not connected: {why[:160]}.")
    try:
        _throttle("connect:" + ctx.uid(), 30, 600)
        acc = accounts.connect_finish(platform, code, state)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        return _back(connect_error=f"{name} was not connected: {safe.friendly(e, 240)}")
    return _back(connected=platform, name=acc["name"])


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
        clips_dir = (Path(job["dir"]) / "clips").resolve()
        f = (clips_dir / name).resolve()
    if not f.is_relative_to(clips_dir) or not f.is_file():
        raise HTTPException(404)
    return FileResponse(
        f, media_type="video/mp4", headers={"Cache-Control": "private, no-store"}
    )


@fastapi_app.get("/api/accounts")
def list_accounts() -> list[Any]:
    res: list[Any] = accounts.list_accounts()
    return res


@fastapi_app.get("/api/overview")
def overview() -> dict[str, Any]:
    return {"creators": creators.all_creators()}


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


def _uid_ok(uid: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{6,40}", uid):
        raise HTTPException(404)
    return uid


@fastapi_app.get("/api/admin/overview")
def admin_overview(request: Request) -> dict[str, Any]:
    _admin(request)
    try:
        res: dict[str, Any] = admins.overview()
        return res
    except Exception as e:
        raise HTTPException(500, str(e)) from e


@fastapi_app.get("/api/admin/users/{uid}")
def admin_user(request: Request, uid: str) -> dict[str, Any]:
    _admin(request)
    try:
        res: dict[str, Any] = admins.user_detail(_uid_ok(uid))
        return res
    except admins.Refused as e:
        raise HTTPException(e.status, str(e)) from e


@fastapi_app.post("/api/admin/users/{uid}/disabled")
def admin_disable(
    request: Request, uid: str, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    me_ = _admin(request)
    disabled = body.get("disabled")
    if not isinstance(disabled, bool):
        raise HTTPException(400, "disabled must be true or false")
    try:
        res: dict[str, Any] = admins.set_disabled(me_, _uid_ok(uid), disabled)
        return res
    except admins.Refused as e:
        raise HTTPException(e.status, str(e)) from e


@fastapi_app.post("/api/admin/users/{uid}/delete")
def admin_delete_user(
    request: Request, uid: str, body: dict[str, Any] = Body(...)
) -> dict[str, bool]:
    me_ = _admin(request)
    target = auth.get_user(_uid_ok(uid))
    if not target:
        raise HTTPException(404, "No such account")
    if target.id == me_.id:
        raise HTTPException(400, "You can't delete your own account from here.")
    if str(body.get("confirm") or "").strip().lower() != target.email.lower():
        raise HTTPException(400, "Type the account's email address exactly to confirm.")
    try:
        account.delete_account(target.id)
    except account.Busy as e:
        raise HTTPException(409, str(e)) from e
    with db.engine.begin() as c:
        admins._log(c, me_.id, "delete", target.id, "account deleted")
    return {"ok": True}


# ================================================================ storage


@fastapi_app.get("/api/storage")
def get_storage(request: Request) -> dict[str, Any]:
    from . import storage

    _admin(request)
    res: dict[str, Any] = storage.info(_on_this_computer(request))
    return res


@fastapi_app.put("/api/storage")
def update_storage(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    from . import storage

    _admin(request)
    if "cancel" in body:
        storage.cancel_change()
        res: dict[str, Any] = storage.info(_on_this_computer(request))
        return res
    if "path" in body:
        try:
            storage.change(str(body["path"]), move=bool(body.get("move", True)))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    res = storage.info(_on_this_computer(request))
    return res


@fastapi_app.post("/api/storage/open")
def open_storage(request: Request) -> dict[str, bool]:
    from . import storage

    _admin(request)
    if not _on_this_computer(request):
        raise HTTPException(
            400, "The folder can only be opened on the computer ClipGrid runs on."
        )
    try:
        storage.open_folder()
    except OSError as e:
        raise HTTPException(
            500, "Couldn't open the folder: " + safe.friendly(e, 200)
        ) from e
    return {"ok": True}


# ================================================================ speech models


@fastapi_app.get("/api/speech")
def get_speech(request: Request) -> dict[str, Any]:
    _admin(request)
    from . import fetch_model

    return {
        "models": [
            {"lang": k, "state": fetch_model.status(k), "size_mb": m[3]}
            for k, m in fetch_model.MODELS.items()
        ]
    }


@fastapi_app.post("/api/speech/{lang}")
def install_speech(request: Request, lang: str) -> dict[str, Any]:
    _admin(request)
    from . import fetch_model

    if lang not in fetch_model.MODELS:
        raise HTTPException(400, "Unknown language")
    fetch_model.ensure(lang)
    return {"state": fetch_model.status(lang)}


@fastapi_app.delete("/api/speech/{lang}")
def uninstall_speech(request: Request, lang: str) -> dict[str, Any]:
    _admin(request)
    from . import fetch_model

    if lang not in fetch_model.MODELS:
        raise HTTPException(404, "Unknown language")
    if lang == fetch_model.DEFAULT:
        raise HTTPException(400, "The default language model cannot be removed.")
    if not transcribe.unload(lang):
        raise HTTPException(
            409, "This model is in use right now. Try again when it is free."
        )
    fetch_model.uninstall(lang)
    return {"state": fetch_model.status(lang)}


def shared_safe_outbound_url(url: str) -> str:
    """Resolve and validate an outbound URL, rejecting private/loopback/link-local/CGNAT/ULA/.internal.

    Pins ports to 80/443. Re-validates on redirect. Raises HTTPException on failure.
    """
    from urllib.parse import urlparse, urlunparse

    try:
        parsed = urlparse(url.strip())
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Invalid URL")

    if parsed.scheme not in ("http", "https"):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    # Resolve hostname to IP and validate against private/reserved ranges
    # This prevents SSRF via hostnames that resolve to internal IPs
    import ipaddress
    import socket

    try:
        infos = socket.getaddrinfo(
            host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM
        )
    except socket.gaierror:
        raise HTTPException(400, "Webhook URL host could not be resolved")

    allowed_ips = set()
    for info in infos:
        ip_str = info[4][0]
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        # Reject IPv4/IPv6 private, loopback, link-local, CGNAT, ULA, reserved, documentation
        if (
            addr.is_loopback
            or addr.is_link_local
            or addr.is_private
            or getattr(addr, "is_documentation", False)
            or addr.is_reserved
        ):
            continue
        allowed_ips.add(ip_str)

    if not allowed_ips:
        raise HTTPException(400, "Webhook URL host is not allowed")

    # Reject .internal TLD
    import re

    if re.search(r"\.internal$", host, re.IGNORECASE):
        raise HTTPException(400, "Webhook URL host is not allowed")

    # Pin port to standard â€” reject non-standard ports
    if port not in (80, 443):
        raise HTTPException(400, "Webhook URL port must be 80 or 443")

    # Reconstruct a clean URL with standard port
    clean = urlunparse(
        (
            parsed.scheme,
            host,
            parsed.path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        )
    )
    return clean


@fastapi_app.get("/api/webhooks")
def get_webhooks() -> dict[str, Any]:
    """Get the current webhook configuration."""
    return {
        "url": accounts.settings().get("webhook_url", ""),
        "events": accounts.settings().get("webhook_events", []),
    }


@fastapi_app.put("/api/webhooks")
def save_webhooks(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Save webhook configuration."""
    url = str(body.get("url", "")).strip()
    events = body.get("events", [])

    if url and not isHttpUrl(url):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    if not isinstance(events, list):
        raise HTTPException(400, "Events must be a list")

    valid_events = {"clip.created", "clip.updated", "clip.published", "job.completed"}
    for ev in events:
        if ev not in valid_events:
            raise HTTPException(400, f"Invalid event: {ev}")

    accounts.save_settings({"webhook_url": url, "webhook_events": events})
    return {"ok": True, "url": url, "events": events}


@fastapi_app.post("/api/webhooks/test")
async def test_webhook(
    request: Request, body: dict[str, Any] = Body(...)
) -> dict[str, Any]:
    _admin(request)
    url = str(body.get("url", "")).strip()
    events = body.get("events", ["clip.rendered"])
    tg_token = str(body.get("telegram_token", "")).strip()
    tg_chat = str(body.get("telegram_chat", "")).strip()

    import httpx

    # 1. Telegram test mode: telegram_token + telegram_chat in the body,
    # or url == "telegram". Calls Telegram's sendMessage API directly.
    if tg_token or tg_chat or url == "telegram":
        if not (tg_token and tg_chat):
            raise HTTPException(400, "Telegram bot token and chat ID are required")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    f"https://api.telegram.org/bot{tg_token}/sendMessage",
                    json={
                        "chat_id": tg_chat,
                        "text": "ClipGrid test notification: Telegram alerts are connected.",
                    },
                )
                detail: str | None = None
                if response.status_code >= 400:
                    detail = response.text[:300]
                    try:
                        parsed = response.json()
                    except ValueError:
                        parsed = {}
                    if isinstance(parsed, dict) and parsed.get("description"):
                        detail = str(parsed["description"])[:300]
                return {
                    "ok": response.status_code < 400,
                    "status_code": response.status_code,
                    "body": detail,
                }
        except httpx.HTTPError as e:
            # Never echo the bot token (it is embedded in the request URL) back.
            raise HTTPException(
                422,
                f"Failed to reach Telegram: {str(e).replace(tg_token, '***')}",
            ) from e

    # 2. Discord / Slack / custom webhook URL test mode. The payload carries
    # "content" (Discord), "text" (Slack/Mattermost), and "message"/"event"/
    # "events" (custom endpoints) so no receiver rejects it as an empty message.
    if not url:
        raise HTTPException(400, "Webhook URL is required")
    if not isHttpUrl(url):
        raise HTTPException(400, "Webhook URL must be an http or https URL")

    safe_url = _webhook_target_url(url)
    text = "ClipGrid test notification: your webhook is connected."
    payload = {
        "content": text,
        "text": text,
        "message": text,
        "event": "webhook.test",
        "events": events,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                safe_url,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "ClipGrid-Webhook/1.0",
                },
            )
            return {
                "ok": response.status_code < 400,
                "status_code": response.status_code,
                "body": response.text[:300] if response.status_code >= 400 else None,
            }
    except httpx.HTTPError as e:
        # Never echo the webhook URL (it carries a secret token) back.
        raise HTTPException(
            422, f"Failed to send webhook: {str(e).replace(safe_url, '<webhook>')}"
        ) from e


def _webhook_target_url(raw_url: str) -> str:
    """Resolve a webhook target URL through SSRF-safe outbound validation."""
    return shared_safe_outbound_url(raw_url.strip())


@fastapi_app.get("/api/system/version")
def system_version(request: Request) -> dict[str, Any]:
    _admin(request)
    repo = Path(__file__).resolve().parent.parent
    commit = (
        subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        or "unknown"
    )
    branch = (
        subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        or "main"
    )
    return {"commit": commit, "branch": branch}


@fastapi_app.post("/api/system/update")
def system_update(request: Request) -> dict[str, Any]:
    _admin(request)
    repo = Path(__file__).resolve().parent.parent
    pull = subprocess.run(
        ["git", "pull", "--ff-only"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if pull.returncode != 0:
        raise HTTPException(
            400, f"Git pull failed: {(pull.stderr or pull.stdout).strip()}"
        )
    out = (pull.stdout or "").strip()
    updated = "Already up to date." not in out
    if updated and "requirements.txt" in out:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
    return {
        "ok": True,
        "updated": updated,
        "message": out
        or "Updated to latest version. Restart ClipGrid to load backend changes.",
    }


def new_creator(data: dict[str, Any]) -> dict[str, Any]:
    """Create a new creator with validation."""
    name = str(data.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "Name is required")
    if "captions" in data and type(data["captions"]) is not bool:
        raise HTTPException(400, "Invalid captions preference")
    res: dict[str, Any] = creators.create(data)
    return res


# Apply Gate middleware after all routes are defined
app: Any = Gate(fastapi_app)


# ================================================================ main


def main() -> None:
    # Launched from the desktop icon: reuse a running server, or open the
    # browser once this one is up instead of dying silently on the port.
    if config.env("CLIPGRID_OPEN_BROWSER") == "1" and shortcut.open_clipgrid_when_ready(
        config.PORT, f"{config.PUBLIC_URL}/app"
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
    uvicorn.run(
        app,
        host=config.HOST,
        port=config.PORT,
        log_level="warning",
        backlog=4096,
        proxy_headers=_trust_proxy(),
        forwarded_allow_ips=list(_PROXY_CIDRS),
    )


if __name__ == "__main__":
    main()
