"""Aggregates the public /api/v1 domain routers and deprecation middleware ."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter

from ... import config
from . import (
    clips,
    creators,
    jobs,
    keys,
    schedule,
    sources,
    templates,
    usage,
    webhooks,
)

# Default RFC 7231 / IMF-fixdate Sunset header used when a route under the v1
# prefix is marked deprecated without a route-specific override.
DEFAULT_SUNSET = "Wed, 30 Jun 2027 00:00:00 GMT"

# Explicit map of deprecated route paths (or prefixes) -> Sunset HTTP-date.
# Entries may be exact paths (e.g. "/api/v1/old") or prefixes ending in "/".
DEPRECATED_ROUTES: dict[str, str] = {}


def deprecation_headers(sunset: str = DEFAULT_SUNSET) -> list[tuple[bytes, bytes]]:
    """Return standard RFC 8594 deprecation headers as raw ASGI header pairs."""
    return [
        (b"deprecation", b"true"),
        (b"sunset", sunset.encode("latin-1")),
    ]


def _sunset_for_path(
    path: str,
    prefix: str,
    routes: dict[str, str],
) -> str | None:
    if not path.startswith(prefix):
        return None
    if path in routes:
        return routes[path]
    for pattern, sunset in routes.items():
        if pattern.endswith("/") and path.startswith(pattern):
            return sunset
    return None


class DeprecationMiddleware:
    """ASGI middleware that attaches Deprecation/Sunset headers on deprecated v1 routes."""

    def __init__(
        self,
        app: Any,
        *,
        prefix: str | None = None,
        routes: dict[str, str] | None = None,
    ) -> None:
        self.app = app
        self.prefix = (prefix if prefix is not None else config.API_V1_PREFIX).rstrip(
            "/"
        )
        self.routes = DEPRECATED_ROUTES if routes is None else routes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        sunset = _sunset_for_path(path, self.prefix, self.routes)
        if sunset is None:
            await self.app(scope, receive, send)
            return

        extra = deprecation_headers(sunset)

        async def send_with_deprecation(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or [])
                existing = {name.lower() for name, _ in headers}
                for name, value in extra:
                    if name not in existing:
                        headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_deprecation)


router = APIRouter(prefix="/api/v1", tags=["v1"])

router.include_router(jobs.router)
router.include_router(clips.router)
router.include_router(creators.router)
router.include_router(schedule.router)
router.include_router(templates.router)
router.include_router(usage.router)
router.include_router(sources.router)
router.include_router(keys.router)
router.include_router(webhooks.router)

__all__ = [
    "DEFAULT_SUNSET",
    "DEPRECATED_ROUTES",
    "DeprecationMiddleware",
    "deprecation_headers",
    "router",
]
