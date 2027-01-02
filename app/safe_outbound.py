"""SSRF-safe outbound URL validation (DS-07 prerequisite)."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx


class SSRFUnsafeError(ValueError):
    """Outbound URL targets a disallowed address (private, loopback, link-local, etc.)."""


# RFC 1918 + loopback + link-local + CGNAT + multicast + reserved + IPv6 variants.
_BLOCKED_NETWORKS_V4 = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
]
_BLOCKED_NETWORKS_V6 = [
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
]


def _is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _BLOCKED_NETWORKS_V4)
    return any(ip in net for net in _BLOCKED_NETWORKS_V6)


def _resolve_host(hostname: str) -> list[str]:
    """Return every A/AAAA record for hostname; empty list when DNS lookup fails."""
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError):
        return []
    return list({str(info[4][0]) for info in infos})


def validate_outbound_url(url: str) -> str:
    """Validate *url* for SSRF safety. Raises SSRFUnsafeError on private/loopback targets."""
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise SSRFUnsafeError(f"Invalid URL: {url!r}") from exc
    if parsed.scheme not in ("http", "https"):
        raise SSRFUnsafeError(f"Disallowed scheme: {parsed.scheme!r}")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise SSRFUnsafeError("URL has no hostname")
    # IP literal checks.
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if _is_ip_blocked(str(ip)):
            raise SSRFUnsafeError(f"URL targets a blocked IP: {hostname}")
        return url
    # Hostname: DNS resolution is a hint; the hop guard below re-validates.
    addrs = _resolve_host(hostname)
    if not addrs:
        raise SSRFUnsafeError(f"Hostname {hostname!r} could not be resolved")
    for addr in addrs:
        if _is_ip_blocked(addr):
            raise SSRFUnsafeError(
                f"Hostname {hostname!r} resolves to blocked IP {addr}"
            )
    return url


def validate_outbound_hop(current_url: str, location: str) -> str:
    """Validate an HTTP redirect hop; returns the resolved absolute URL."""
    if location.startswith("/"):
        # Relative redirect — keep scheme+host from current_url.
        parsed = urlparse(current_url)
        location = f"{parsed.scheme}://{parsed.netloc}{location}"
    return validate_outbound_url(location)


def fetch_with_hop_validation(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    follow_redirects: bool = True,
    max_redirects: int = 5,
    on_hop: Callable[[str], None] | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """HTTP request that validates *every* hop's target URL through the SSRF guard."""
    validate_outbound_url(url)
    if on_hop:
        on_hop(url)
    hops = 0
    current_url = url
    initial_netloc = urlparse(url).netloc
    while True:
        if not follow_redirects:
            # Single request — no redirects; still validate the initial URL.
            resp = client.request(method, current_url, **kwargs)
            return resp
        resp = client.request(method, current_url, follow_redirects=False, **kwargs)
        if resp.status_code not in (301, 302, 303, 304, 307, 308):
            return resp
        location = resp.headers.get("location")
        if not location:
            raise SSRFUnsafeError("Redirect response missing Location header")
        hops += 1
        if hops > max_redirects:
            raise SSRFUnsafeError("Too many redirects")
        # Resolve relative redirect targets against the source URL.
        if location.startswith("/"):
            parsed = urlparse(current_url)
            location = f"{parsed.scheme}://{parsed.netloc}{location}"
        else:
            location = urljoin(current_url, location)
        # Strip credentials (Authorization, cookies) when the redirect changes origin.
        hop_netloc = urlparse(location).netloc
        if hop_netloc != initial_netloc:
            headers = kwargs.get("headers") or {}
            if isinstance(headers, dict):
                clean = {
                    k: v
                    for k, v in headers.items()
                    if k.lower()
                    not in ("authorization", "cookie", "proxy-authorization")
                }
                kwargs["headers"] = clean
        current_url = validate_outbound_hop(current_url, location)
        if on_hop:
            on_hop(current_url)


__all__ = [
    "SSRFUnsafeError",
    "fetch_with_hop_validation",
    "shared_safe_outbound_url",
    "validate_outbound_hop",
    "validate_outbound_url",
]


def shared_safe_outbound_url(url: str) -> str:
    """Backward-compatible alias for validate_outbound_url."""
    return validate_outbound_url(url)
