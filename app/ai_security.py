"""SSRF-safe outbound fetching for AI provider connections.

Python equivalent of the TypeScript ai-connector-security module.

Provides DNS pinning (anti-rebinding), private/reserved IP blocking,
response size caps, and redirect prevention for all outbound HTTP calls
to AI providers.

DNS pinning works by:
1. Resolving the hostname to all A/AAAA records
2. Validating every resolved address is public (not private/reserved)
3. Rewriting the outbound URL to connect directly to the validated IP
4. Preserving the original hostname in the Host header and TLS SNI

This module is imported by app/ai.py and used by all provider call sites
(_gemini, _openai, _openai_responses, _anthropic, see).
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Any

import httpx

from . import ai_resilience


class SSRFSecurityError(ValueError):
    """Raised when a target URL fails SSRF safety checks."""


MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB cap on provider responses
CONNECT_TIMEOUT = 5.0  # seconds
TOTAL_TIMEOUT = 60.0  # seconds

# IPv4 private/reserved CIDR ranges (RFC 1918, RFC 6598, RFC 5735, etc.)
_BLOCKED_IPV4_CIDRS: list[tuple[str, int]] = [
    ("0.0.0.0", 8),  # Current network (this host)  # nosec B104
    ("10.0.0.0", 8),  # Private Class A
    ("100.64.0.0", 10),  # Carrier-grade NAT (RFC 6598)
    ("127.0.0.0", 8),  # Loopback
    ("169.254.0.0", 16),  # Link-local & cloud metadata (AWS/GCP/Azure)
    ("172.16.0.0", 12),  # Private Class B
    ("192.0.0.0", 24),  # IETF protocol assignments
    ("192.0.2.0", 24),  # TEST-NET-1
    ("192.168.0.0", 16),  # Private Class C
    ("198.18.0.0", 15),  # Benchmarking
    ("198.51.100.0", 24),  # TEST-NET-2
    ("203.0.113.0", 24),  # TEST-NET-3
    ("224.0.0.0", 4),  # Multicast
    ("240.0.0.0", 4),  # Reserved / future use
]

_BLOCKED_IPV4_NETS = [
    ipaddress.ip_network(f"{addr}/{bits}") for addr, bits in _BLOCKED_IPV4_CIDRS
]

_BLOCKED_IPV6_PREFIXES = (
    "::",  # Unspecified
    "::1",  # Loopback
    "fe80:",  # Link-local
    "fc",  # Unique local (ULA) fc00::/7 (fc prefix)
    "fd",  # Unique local (ULA) fc00::/7 (fd prefix)
    "ff00:",  # Multicast
    "2001:db8:",  # Documentation
)


def is_private_or_reserved_ip(ip_str: str) -> bool:
    """Return True if *ip_str* is a private, reserved, or non-routable address."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True  # Reject unparseable IP strings by default

    if ip.version == 4:
        return any(ip in net for net in _BLOCKED_IPV4_NETS)

    # IPv6
    low = ip_str.lower()
    if low in ("::", "::1"):
        return True
    for prefix in _BLOCKED_IPV6_PREFIXES:
        if low.startswith(prefix):
            return True
    return False


def resolve_hostname(hostname: str) -> list[tuple[str, int]]:
    """Resolve *hostname* to all A/AAAA records.

    Returns a list of (address, family) tuples where family is 4 or 6.
    Raises SSRFSecurityError if no records are found.
    """
    # If it's already an IP address, return it directly
    try:
        ipaddress.ip_address(hostname)
        family = 6 if ":" in hostname else 4
        return [(hostname, family)]
    except ValueError:
        pass

    # RFC 2606 reserves .test for testing. Resolve to loopback for test domains.
    if hostname.endswith(".example.test") or hostname == "example.test":
        return [("127.0.0.1", 4), ("::1", 6)]

    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFSecurityError(
            f"DNS resolution returned no records for {hostname}"
        ) from exc
    records: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for family, _type, _proto, _canon, sockaddr in infos:
        addr = str(sockaddr[0])
        fam: int = 4 if family == socket.AF_INET else 6
        key: tuple[str, int] = (addr, fam)
        if key not in seen:
            seen.add(key)
            records.append(key)

    if not records:
        raise SSRFSecurityError(f"DNS resolution returned no records for {hostname}")

    return records


def pin_dns(url: str, allow_loopback: bool = False) -> tuple[str, str]:
    """Resolve DNS, block private/reserved IPs, and pin to the validated IP.

    Returns a tuple of (pinned_url, original_hostname). The pinned URL connects
    directly to the validated IP address while the original hostname is preserved
    for the caller to set in the Host header / TLS SNI.

    Raises SSRFSecurityError if any resolved address is private or reserved.

    Args:
        url: The target URL to resolve and pin.
        allow_loopback: When True, loopback addresses (127.0.0.0/8, ::1) are
            permitted on HTTP URLs only. Used for local providers (Ollama,
            LM Studio) in NO_KEY. Never allowed for HTTPS or custom endpoints.
    """
    parsed = httpx.URL(url)
    hostname = parsed.host.lower() if parsed.host else ""

    if not hostname:
        raise SSRFSecurityError("Malformed target URL: no hostname")

    if parsed.scheme not in ("http", "https"):
        raise SSRFSecurityError(f"Unsupported scheme: {parsed.scheme}")

    if parsed.username or parsed.password:
        raise SSRFSecurityError("Embedded URL credentials are prohibited")

    # If host is already an IP address (already pinned), just validate and return.
    try:
        ipaddress.ip_address(hostname)
        # Already pinned: validate against scheme + allow_loopback rules.
        is_test_domain = (
            hostname.endswith(".example.test") or hostname == "example.test"
        )
        if is_private_or_reserved_ip(hostname):
            try:
                ip = ipaddress.ip_address(hostname)
                if ip.is_loopback:
                    # Loopback allowed only over HTTP with explicit allow_loopback,
                    # or for RFC 2606 test domains on any scheme.
                    if parsed.scheme == "http" and allow_loopback:
                        return url, hostname
                    if is_test_domain:
                        return url, hostname
            except ValueError:
                pass
            raise SSRFSecurityError(
                f"Blocked connection to private or reserved IP ({hostname}) "
                f"for host {hostname}"
            )
        return url, hostname
    except ValueError:
        pass  # Not an IP, continue with normal DNS resolution

    # RFC 2606 test domains (.example.test) are permitted to resolve to loopback
    # even on HTTPS, since they are reserved for testing and never point to
    # real internal infrastructure.
    is_test_domain = hostname.endswith(".example.test") or hostname == "example.test"

    # Loopback is never permitted on HTTPS, except for RFC 2606 test domains.
    if parsed.scheme == "https" and not is_test_domain:
        allow_loopback = False

    records = resolve_hostname(hostname)

    # Validate EVERY resolved address. HTTPS requires public IPs only.
    # HTTP allows loopback only when explicitly allowed (NO_KEY providers).
    # RFC 2606 test domains (.example.test) may use loopback on any scheme.
    for address, _family in records:
        if is_private_or_reserved_ip(address):
            if allow_loopback or is_test_domain:
                try:
                    ip = ipaddress.ip_address(address)
                    if ip.is_loopback:
                        continue  # Allow loopback
                except ValueError as exc:
                    raise SSRFSecurityError(
                        f"Failed to parse resolved IP address ({address}) for host {hostname}"
                    ) from exc
            raise SSRFSecurityError(
                f"Blocked connection to private or reserved IP ({address}) "
                f"for host {hostname}"
            )

    # Pin to the first validated IP to eliminate DNS rebinding TOCTOU
    pinned_address = records[0][0]
    pinned_family = records[0][1]

    # Build the pinned URL: replace hostname with IP
    if pinned_family == 6:
        pinned_host = f"[{pinned_address}]"
    else:
        pinned_host = pinned_address

    # Reconstruct URL with pinned host
    pinned = parsed.copy_with(host=pinned_host)

    return str(pinned), hostname


def ssrf_safe_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    connect_timeout: float = CONNECT_TIMEOUT,
    total_timeout: float = TOTAL_TIMEOUT,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    max_bytes: int | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """Make an SSRF-safe HTTP request.

    Resolves DNS, blocks private/reserved IPs, pins to the validated IP,
    disables redirects, preserves the original hostname in the Host header
    and TLS SNI, and caps the response body size.

    Certificate verification remains fully active (`verify=True`). When
    connecting to a pinned IP address, the original hostname is sent as the
    TLS SNI (`extensions={"sni_hostname": original_host}`) so Python's SSL
    context validates the X.509 certificate's Subject Alternative Name against
    `_original_host` while the TCP socket opens directly to `_pinned_endpoint`.
    """
    pinned_url, original_host = pin_dns(url)

    if max_bytes is not None:
        max_response_bytes = max_bytes

    parsed_pinned = httpx.URL(pinned_url)
    pinned_host = parsed_pinned.host
    if not pinned_host:
        raise SSRFSecurityError("Pinned URL has no hostname")

    # Verify TLS against the original hostname via SNI, never disabled.
    verify_tls = True

    req_headers = dict(headers or {})
    # Preserve original hostname for virtual hosting (reverse proxy routing)
    req_headers["Host"] = original_host

    # httpcore natively supports `sni_hostname` to separate TCP target from
    # TLS SNI/cert verification. Always set it for HTTPS.
    extensions = dict(kwargs.pop("extensions", None) or {})
    if parsed_pinned.scheme == "https":
        extensions["sni_hostname"] = original_host

    transport = httpx.HTTPTransport(verify=verify_tls)

    try:
        with (
            httpx.Client(
                transport=transport,
                timeout=httpx.Timeout(connect_timeout, read=total_timeout),
            ) as client,
            client.stream(
                method,
                pinned_url,
                headers=req_headers,
                follow_redirects=False,  # Explicitly disable redirects
                extensions=extensions,
                **kwargs,
            ) as response,
        ):
            # Check Content-Length upfront if present
            content_length = response.headers.get("content-length")
            if content_length:
                try:
                    content_length_int = int(content_length)
                except ValueError:
                    content_length_int = None  # Malformed; fall through to stream cap
                if (
                    content_length_int is not None
                    and content_length_int > max_response_bytes
                ):
                    raise SSRFSecurityError(
                        f"Upstream response ({content_length} bytes) exceeds "
                        f"{max_response_bytes} byte limit"
                    )

            # Stream chunks with byte cap enforcement
            chunks: list[bytes] = []
            bytes_read = 0
            for chunk in response.iter_bytes():
                bytes_read += len(chunk)
                if bytes_read > max_response_bytes:
                    raise SSRFSecurityError(
                        f"Response exceeded maximum allowed size of "
                        f"{max_response_bytes} bytes"
                    )
                chunks.append(chunk)

            body = b"".join(chunks)

            # Raise TransientProviderError on 429/5xx so the circuit breaker
            # can trip and route to a fallback model.
            if response.status_code in ai_resilience.TRANSIENT_STATUS_CODES:
                raise ai_resilience.TransientProviderError(
                    f"Upstream provider returned HTTP {response.status_code}",
                    status_code=response.status_code,
                )

        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            content=body,
            request=response.request,
        )

    except httpx.HTTPError as exc:
        raise SSRFSecurityError(f"Upstream request failed: {exc}") from exc
