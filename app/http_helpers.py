"""Shared request handling for ClipGrid routers.

Routes use these helpers to resolve client addresses, check account access,
apply rate limits and turn lookup failures into HTTP responses.
"""

from __future__ import annotations

import ipaddress
import threading
from collections.abc import Callable
from ipaddress import IPv4Network, IPv6Network
from typing import Any

from fastapi import (
    HTTPException,
    Request,
)
from fastapi.responses import (
    JSONResponse,
    RedirectResponse,
    Response,
)

from app import (
    auth,
    config,
    creators,
    live,
    profiles,
)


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


_lookups = threading.BoundedSemaphore(8)
disk_usage_cache: dict[str, tuple[float, int]] = {}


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


def _feature_off(enabled: bool) -> None:
    if not enabled:
        raise HTTPException(404, "Not Found")
