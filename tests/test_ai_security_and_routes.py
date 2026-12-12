"""Comprehensive pytest suite for AI connector security and routes.

Covers:
* SSRF private/reserved IPv4/IPv6 CIDR blocks
* DNS rebinding prevention (any private record = full rejection)
* Loopback scoping: allowed only for NO_KEY providers (lmstudio/ollama) over HTTP
* PATCH /api/ai key-preservation semantics
* >2 MB response stream abort
* Secret log redaction (httpx query keys + auth headers)
"""

import logging
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai_security import (
    SSRFSecurityError,
    is_private_or_reserved_ip,
    pin_dns,
    ssrf_safe_request,
)
from app.logging_redaction import SecretRedactingFilter, redact_text
from app.server import app


@pytest.fixture
def client() -> TestClient:
    return TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        headers={"Origin": "http://127.0.0.1:8000"},
    )


# ============================================================================
# 1. SSRF Private / Reserved IPv4 & IPv6 CIDR Tests
# ============================================================================


@pytest.mark.parametrize(
    "blocked_ip",
    [
        "127.0.0.1",  # Loopback
        "127.255.255.254",  # Loopback upper bound
        "10.0.0.1",  # Private Class A
        "172.16.0.1",  # Private Class B start
        "172.31.255.255",  # Private Class B end
        "192.168.1.1",  # Private Class C
        "169.254.169.254",  # AWS / GCP / Azure Metadata
        "100.64.0.1",  # Carrier-grade NAT (RFC 6598)
        "0.0.0.0",  # Current network
        "::1",  # IPv6 loopback
        "fe80::1",  # IPv6 link-local
        "fc00::1",  # IPv6 unique local
        "fd12:3456:789a::1",  # IPv6 unique local
        "::ffff:127.0.0.1",  # IPv4-mapped IPv6 loopback bypass
        "::ffff:169.254.169.254",  # IPv4-mapped IPv6 cloud metadata bypass
        "::ffff:10.0.0.5",  # IPv4-mapped IPv6 private Class A
    ],
)
def test_blocks_private_and_reserved_ips(blocked_ip: str) -> None:
    assert is_private_or_reserved_ip(blocked_ip) is True


@pytest.mark.parametrize(
    "public_ip",
    [
        "8.8.8.8",
        "1.1.1.1",
        "172.32.0.1",  # Just outside 172.16.0.0/12
        "192.169.0.1",  # Just outside 192.168.0.0/16
        "2606:4700:4700::1111",  # Public IPv6
    ],
)
def test_allows_public_ips(public_ip: str) -> None:
    assert is_private_or_reserved_ip(public_ip) is False


# ============================================================================
# 2. DNS Pinning & Loopback Scoping (Local Providers vs. Custom/HTTPS)
# ============================================================================


def test_pin_dns_blocks_domain_resolving_to_private_ip() -> None:
    """A domain that resolves to an internal IP must be rejected."""
    with (
        patch(
            "app.ai_security.resolve_hostname",
            return_value=[("10.0.0.42", 4)],
        ),
        pytest.raises(SSRFSecurityError),
    ):
        pin_dns("https://evil-rebind.example.com/v1/chat/completions")


def test_pin_dns_blocks_mixed_public_and_private_records() -> None:
    """If ANY A/AAAA record is private, the entire host must be rejected."""
    with (
        patch(
            "app.ai_security.resolve_hostname",
            return_value=[("93.184.216.34", 4), ("169.254.169.254", 4)],
        ),
        pytest.raises(SSRFSecurityError),
    ):
        pin_dns("https://dual-record.example.com/v1/models")


def test_pin_dns_rejects_loopback_over_https_even_if_flag_true() -> None:
    """HTTPS never allows loopback targets."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("https://127.0.0.1:11434/v1/models", allow_loopback=True)


def test_pin_dns_allows_http_loopback_only_when_explicitly_enabled() -> None:
    """Local Ollama / LM Studio on http://127.0.0.1 is allowed only with allow_loopback=True."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("http://127.0.0.1:1234/v1/models", allow_loopback=False)

    pinned_url, original_host = pin_dns(
        "http://127.0.0.1:1234/v1/models", allow_loopback=True
    )
    assert pinned_url == "http://127.0.0.1:1234/v1/models"
    assert original_host == "127.0.0.1"


def test_pin_dns_rejects_custom_https_loopback() -> None:
    """Custom HTTPS endpoints to loopback must always be rejected."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("https://localhost:8443/v1", allow_loopback=True)


def test_pin_dns_rejects_cloud_metadata_url() -> None:
    """AWS/GCP/Azure metadata IPs must be blocked."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("https://169.254.169.254/latest/meta-data/")


def test_pin_dns_rejects_ipv4_mapped_ipv6_loopback() -> None:
    """::ffff:127.0.0.1 must be blocked even over HTTPS."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("https://[::ffff:127.0.0.1]/v1")


def test_pin_dns_blocks_private_ip_over_http() -> None:
    """Private IPs over HTTP must be blocked unless explicitly loopback-allowed."""
    with pytest.raises(SSRFSecurityError):
        pin_dns("http://10.0.0.1:8080/internal-admin")


# ============================================================================
# 3. Oversized Response (> 2 MB) Stream Guard
# ============================================================================


def _make_oversized_response() -> httpx.Response:
    """Return a response with Content-Length > 2 MB (triggers pre-stream cap)."""
    return httpx.Response(
        200,
        content=b"x",
        headers={"content-length": str(3 * 1024 * 1024)},  # 3 MB
    )


def _make_small_response() -> httpx.Response:
    """Return a small JSON response under the 2 MB limit."""
    return httpx.Response(200, content=b'{"data": [{"id": "gpt-4o"}]}')


def test_ssrf_safe_request_aborts_when_content_length_exceeds_max_bytes() -> None:
    """Responses with Content-Length > 2 MB must abort before streaming."""
    transport = httpx.MockTransport(lambda req: _make_oversized_response())
    client = httpx.Client(transport=transport)

    with (
        patch(
            "app.ai_security.pin_dns",
            return_value=("https://104.18.7.192/v1/models", "api.openai.com"),
        ),
        patch("app.ai_security.httpx.Client", return_value=client),
        pytest.raises(SSRFSecurityError, match="exceed"),
    ):
        ssrf_safe_request(
            "GET",
            "https://api.openai.com/v1/models",
            max_bytes=2 * 1024 * 1024,
        )


def test_ssrf_safe_request_under_limit_passes() -> None:
    """Responses under 2 MB pass through cleanly."""
    transport = httpx.MockTransport(lambda req: _make_small_response())
    client = httpx.Client(transport=transport)

    with (
        patch(
            "app.ai_security.pin_dns",
            return_value=("https://104.18.7.192/v1/models", "api.openai.com"),
        ),
        patch("app.ai_security.httpx.Client", return_value=client),
    ):
        response = ssrf_safe_request(
            "GET",
            "https://api.openai.com/v1/models",
            max_bytes=2 * 1024 * 1024,
        )
        assert response.status_code == 200


# ============================================================================
# 4. PATCH /api/ai Key Preservation & Rotation
# ============================================================================


def test_patch_ai_preserves_saved_key_when_blank(client: TestClient) -> None:
    """Updating base_url or models with an empty key must keep the existing secret."""
    # Seed initial provider configuration with a secret key
    init_res = client.patch(
        "/api/ai",
        json={
            "provider": "openai",
            "protocol": "openai-chat-completions",
            "base_url": "https://api.openai.com/v1",
            "key": "sk-proj-supersecretkey1234567890abcd",
            "models": ["gpt-4o", "gpt-4o-mini"],
        },
    )
    assert init_res.status_code == 200
    assert init_res.json().get("key_hint", "").endswith("abcd")

    # Send partial update with blank key and updated model list
    patch_res = client.patch(
        "/api/ai",
        json={
            "base_url": "https://api.openai.com/v1",
            "key": "",
            "models": ["gpt-4o"],
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body.get("key_hint", "").endswith("abcd")
    assert "supersecretkey" not in str(body)


def test_patch_ai_with_key_rotates_secret(client: TestClient) -> None:
    """Providing a new non-empty key replaces the saved secret."""
    # Seed with first key
    client.patch(
        "/api/ai",
        json={
            "provider": "openai",
            "protocol": "openai-chat-completions",
            "base_url": "https://api.openai.com/v1",
            "key": "sk-proj-originalkey1234567890abcd",
            "models": ["gpt-4o"],
        },
    )

    # Rotate to a new key
    patch_res = client.patch(
        "/api/ai",
        json={
            "provider": "openai",
            "protocol": "openai-chat-completions",
            "base_url": "https://api.openai.com/v1",
            "key": "sk-proj-newkey1234567890wxyz",
            "models": ["gpt-4o-mini"],
        },
    )
    assert patch_res.status_code == 200
    body = patch_res.json()
    assert body.get("key_hint", "").endswith("wxyz")
    assert body.get("key_hint", "") != "abcd"


# ============================================================================
# 5. Local LM Studio Discovery Without API Key
# ============================================================================


def test_lmstudio_local_discovery_without_api_key(client: TestClient) -> None:
    """LM Studio in NO_KEY should save and discover models on localhost without a key."""
    save_res = client.patch(
        "/api/ai",
        json={
            "provider": "lmstudio",
            "protocol": "openai-chat-completions",
            "base_url": "http://127.0.0.1:1234/v1",
            "key": "",
            "models": ["qwen2.5-coder-7b-instruct"],
        },
    )
    assert save_res.status_code == 200

    # POST /api/ai/models is the model discovery endpoint
    mock_models_payload = b'{"data": [{"id": "qwen2.5-coder-7b-instruct"}]}'
    with (
        patch(
            "app.ai_security.pin_dns",
            return_value=("http://127.0.0.1:1234/v1", "127.0.0.1"),
        ),
        patch(
            "app.ai.httpx.get",
            return_value=httpx.Response(200, content=mock_models_payload),
        ),
    ):
        models_res = client.post(
            "/api/ai/models",
            json={
                "provider": "lmstudio",
                "base_url": "http://127.0.0.1:1234/v1",
            },
        )
        assert models_res.status_code == 200
        assert "qwen2.5-coder-7b-instruct" in str(models_res.json())


# ============================================================================
# 6. Secret Redaction in Logs (httpx Query Keys & Auth Headers)
# ============================================================================


def test_secret_redacting_filter_scrubs_httpx_and_header_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    test_logger = logging.getLogger("httpx.test")
    test_logger.addFilter(SecretRedactingFilter())

    with caplog.at_level(logging.INFO, logger="httpx.test"):
        test_logger.info(
            'HTTP Request: POST https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=AIzaSyDummySecretKey987654321 "HTTP/1.1 200 OK"'
        )
        test_logger.info(
            "Headers: {'Authorization': 'Bearer sk-proj-secret9988776655443322'}"
        )

    assert "AIzaSyDummySecretKey987654321" not in caplog.text
    assert "sk-proj-secret9988776655443322" not in caplog.text
    assert "[REDACTED]" in caplog.text


def test_redact_text_preserves_non_sensitive_context() -> None:
    raw = "Completed request to api.openai.com with Authorization: Bearer sk-ant-api03-abcdef1234567890 in 142ms"
    cleaned = redact_text(raw)
    assert "sk-ant-api03-abcdef1234567890" not in cleaned
    domain_token = next(
        (token for token in cleaned.split() if token == "api.openai.com"), ""
    )
    parsed = urlparse(f"https://{domain_token}") if domain_token else urlparse("")
    assert parsed.hostname == "api.openai.com"
    assert "142ms" in cleaned
