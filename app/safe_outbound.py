"""SSRF-safe outbound URL validation (DS-07 prerequisite)."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import urljoin, urlparse

import httpcore
import httpx


class SSRFUnsafeError(ValueError):
    """Outbound URL targets a disallowed address (private, loopback, link-local, etc.)."""


_CREDENTIAL_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})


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
    for addr in addrs:
        if _is_ip_blocked(addr):
            raise SSRFUnsafeError(
                f"Hostname {hostname!r} resolves to blocked IP {addr}"
            )
    return url


def origin_of(url: str) -> tuple[str, str, int | None]:
    """Return normalized ``(scheme, hostname, effective_port)`` for *url*."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        if scheme == "http":
            port = 80
        elif scheme == "https":
            port = 443
    return scheme, host, port


def strip_credential_headers(headers: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a copy of *headers* without Authorization, Cookie, or Proxy-Authorization."""
    if not headers:
        return {}
    return {
        k: v for k, v in headers.items() if str(k).lower() not in _CREDENTIAL_HEADERS
    }


def _strip_request_credentials(request: httpx.Request) -> None:
    """Remove credential headers in place from a built httpx.Request."""
    for name in list(request.headers.keys()):
        if name.lower() in _CREDENTIAL_HEADERS:
            del request.headers[name]


class _PinnedSyncBackend(httpcore.SyncBackend):
    """Network backend that validates resolved IPs at connect time and pins TCP connects."""

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        target_host = host
        clean = (host or "").strip("[]").lower()
        try:
            ip = ipaddress.ip_address(clean)
        except ValueError:
            ip = None
        if ip is not None:
            if _is_ip_blocked(str(ip)):
                raise SSRFUnsafeError(f"URL targets a blocked IP: {host}")
            target_host = str(ip)
        else:
            addrs = _resolve_host(clean)
            if not addrs:
                raise SSRFUnsafeError(f"Hostname {host!r} could not be resolved")
            for addr in addrs:
                if _is_ip_blocked(addr):
                    raise SSRFUnsafeError(
                        f"Hostname {host!r} resolves to blocked IP {addr}"
                    )
            target_host = addrs[0]
        return super().connect_tcp(
            target_host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


class PinnedHTTPTransport(httpx.HTTPTransport):
    """httpx transport that connects only to SSRF-validated IP addresses.

    Preserves the original Host header, TLS SNI, and certificate verification
    because httpcore keeps the logical hostname separate from the TCP connect IP.
    """

    def __init__(
        self,
        *,
        verify: ssl.SSLContext | str | bool = True,
        trust_env: bool = True,
        http1: bool = True,
        http2: bool = False,
        retries: int = 0,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            verify=verify,
            trust_env=trust_env,
            http1=http1,
            http2=http2,
            retries=retries,
            **kwargs,
        )
        ssl_context = httpx.create_ssl_context(verify=verify, trust_env=trust_env)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            http1=http1,
            http2=http2,
            retries=retries,
            network_backend=_PinnedSyncBackend(),
        )


def pinned_transport(**kwargs: Any) -> PinnedHTTPTransport:
    """Create a PinnedHTTPTransport enforcing connection-time SSRF validation."""
    return PinnedHTTPTransport(**kwargs)


def validate_outbound_hop(current_url: str, location: str) -> str:
    """Resolve and validate an HTTP redirect hop; returns the absolute URL."""
    resolved = urljoin(current_url, location)
    validate_outbound_url(resolved)
    cur_scheme = (urlparse(current_url).scheme or "").lower()
    next_scheme = (urlparse(resolved).scheme or "").lower()
    if cur_scheme == "https" and next_scheme == "http":
        raise SSRFUnsafeError("Refusing HTTPS-to-HTTP redirect downgrade")
    return resolved


def fetch_with_hop_validation(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    follow_redirects: bool = True,
    max_redirects: int = 5,
    max_bytes: int | None = None,
    headers_only: bool = False,
    on_hop: Callable[[str], None] | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """HTTP request that validates *every* hop's target URL through the SSRF guard.

    When *max_bytes* is set, streams the response body and stops reading if it
    exceeds the byte bound (including chunked responses without Content-Length).
    When *headers_only* is True, returns status and headers without buffering the body.
    """
    validate_outbound_url(url)
    if on_hop:
        on_hop(url)
    hops = 0
    current_url = url
    initial_origin = origin_of(url)
    stripped_credentials = False
    req_kwargs = dict(kwargs)
    if "headers" in req_kwargs and isinstance(req_kwargs["headers"], Mapping):
        req_kwargs["headers"] = dict(req_kwargs["headers"])

    def _send_once(target_url: str, *, stream: bool) -> httpx.Response:
        call_kwargs = dict(req_kwargs)
        call_kwargs.pop("follow_redirects", None)
        explicit_auth = call_kwargs.pop("auth", httpx.USE_CLIENT_DEFAULT)
        if stripped_credentials:
            call_kwargs["headers"] = strip_credential_headers(
                call_kwargs.get("headers")
            )
            request = client.build_request(method, target_url, **call_kwargs)
            _strip_request_credentials(request)
            return client.send(
                request,
                stream=stream,
                auth=None,
                follow_redirects=False,
            )
        if stream:
            request = client.build_request(method, target_url, **call_kwargs)
            return client.send(
                request,
                stream=True,
                auth=explicit_auth,
                follow_redirects=False,
            )
        return client.request(
            method,
            target_url,
            follow_redirects=False,
            auth=explicit_auth,
            **call_kwargs,
        )

    def _bounded_response(resp: httpx.Response) -> httpx.Response:
        try:
            if headers_only:
                resp.close()
                return httpx.Response(
                    status_code=resp.status_code,
                    headers=resp.headers,
                    content=b"",
                    request=resp.request,
                )
            cl_raw = resp.headers.get("content-length") or ""
            if max_bytes and max_bytes > 0 and cl_raw:
                try:
                    if int(cl_raw) > max_bytes:
                        raise ValueError(
                            f"Response declared {cl_raw} bytes, above limit {max_bytes}."
                        )
                except ValueError as exc:
                    if "above limit" in str(exc):
                        raise
            buf = bytearray()
            for chunk in resp.iter_bytes():
                buf.extend(chunk)
                if max_bytes and max_bytes > 0 and len(buf) > max_bytes:
                    raise ValueError(
                        f"Response exceeded maximum allowed size ({max_bytes} bytes)."
                    )
            out_headers = httpx.Headers(
                [
                    (k, v)
                    for k, v in resp.headers.raw
                    if k.lower() != b"content-encoding"
                ]
            )
            return httpx.Response(
                status_code=resp.status_code,
                headers=out_headers,
                content=bytes(buf),
                request=resp.request,
            )
        finally:
            resp.close()

    use_stream = bool(headers_only or (max_bytes is not None and max_bytes > 0))
    while True:
        if not follow_redirects:
            resp = _send_once(current_url, stream=use_stream)
            return _bounded_response(resp) if use_stream else resp
        resp = _send_once(current_url, stream=use_stream)
        if resp.status_code not in (301, 302, 303, 304, 307, 308):
            return _bounded_response(resp) if use_stream else resp
        try:
            location = resp.headers.get("location")
        finally:
            if use_stream:
                resp.close()
        if not location:
            raise SSRFUnsafeError("Redirect response missing Location header")
        hops += 1
        if hops > max_redirects:
            raise SSRFUnsafeError("Too many redirects")
        next_url = validate_outbound_hop(current_url, location)
        if origin_of(next_url) != initial_origin or origin_of(next_url) != origin_of(
            current_url
        ):
            stripped_credentials = True
            req_kwargs["headers"] = strip_credential_headers(req_kwargs.get("headers"))
        current_url = next_url
        if on_hop:
            on_hop(current_url)


__all__ = [
    "PinnedHTTPTransport",
    "SSRFUnsafeError",
    "fetch_with_hop_validation",
    "origin_of",
    "pinned_transport",
    "shared_safe_outbound_url",
    "strip_credential_headers",
    "validate_outbound_hop",
    "validate_outbound_url",
]


def shared_safe_outbound_url(url: str) -> str:
    """Backward-compatible alias for validate_outbound_url."""
    return validate_outbound_url(url)
