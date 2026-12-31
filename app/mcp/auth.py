"""OAuth 2.1 + PKCE authentication for the MCP server .

The MCP surface authenticates with OAuth 2.1 authorization-code + PKCE. Tokens
resolve to the same `(user_id, scopes)` shape as API keys so `app/api/deps.py`
keeps one scope-enforcement path for both.

For single-user installs (`CLIPGRID_ACCOUNTS=0`) there is no account to
authorize against: MCP binds to loopback only and requires a one-time consent
token written to the data directory under `CLIPGRID_DATA`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Any

from .. import config

CONSENT_SESSION_KEY = "mcp_consent_state"

# OAuth 2.1 protected-resource metadata (section 4.3.5).
PROTECTED_RESOURCE_SCOPES = ("read", "write:clips", "publish", "admin")
AUTH_CODE_TTL_S = 300
ACCESS_TOKEN_TTL_S = 3600


@dataclass
class AuthCode:
    code: str
    user_id: str
    scopes: tuple[str, ...]
    code_challenge: str
    code_challenge_method: str
    redirect_uri: str
    client_id: str
    expires_at: float


@dataclass
class AccessToken:
    token: str
    user_id: str
    scopes: tuple[str, ...]
    client_id: str
    expires_at: float


# In-process stores (single-node; multi-node moves to a shared store later).
_auth_codes: dict[str, AuthCode] = {}
_access_tokens: dict[str, AccessToken] = {}

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def _pkce_challenge(verifier: str) -> str:
    """S256 code challenge for a PKCE code_verifier."""
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def verify_pkce(verifier: str, challenge: str, method: str = "S256") -> bool:
    """Verify a PKCE code_verifier against a stored challenge."""
    if not verifier or not challenge:
        return False
    if method == "plain":
        return hmac.compare_digest(verifier, challenge)
    return hmac.compare_digest(_pkce_challenge(verifier), challenge)


def is_loopback(host: str) -> bool:
    return (host or "") in LOOPBACK_HOSTS


def issue_auth_code(
    user_id: str,
    scopes: list[str] | tuple[str, ...],
    code_challenge: str,
    redirect_uri: str,
    client_id: str = "clipgrid-mcp",
    code_challenge_method: str = "S256",
) -> AuthCode:
    """Create a one-time authorization code bound to (user_id, scopes)."""
    code = secrets.token_urlsafe(32)
    rec = AuthCode(
        code=code,
        user_id=user_id,
        scopes=tuple(scopes),
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
        redirect_uri=redirect_uri,
        client_id=client_id,
        expires_at=time.time() + AUTH_CODE_TTL_S,
    )
    _auth_codes[code] = rec
    return rec


def exchange_code(
    code: str,
    code_verifier: str,
    redirect_uri: str | None = None,
) -> AccessToken | None:
    """Exchange an authorization code for an access token (single use)."""
    rec = _auth_codes.pop(code, None)
    if rec is None:
        return None
    if rec.expires_at < time.time():
        return None
    if redirect_uri is not None and redirect_uri != rec.redirect_uri:
        return None
    if not verify_pkce(code_verifier, rec.code_challenge, rec.code_challenge_method):
        return None
    token = "mcp_" + secrets.token_urlsafe(32)
    at = AccessToken(
        token=token,
        user_id=rec.user_id,
        scopes=rec.scopes,
        client_id=rec.client_id,
        expires_at=time.time() + ACCESS_TOKEN_TTL_S,
    )
    _access_tokens[token] = at
    return at


def resolve_token(token: str) -> dict[str, Any] | None:
    """Resolve an MCP access token to the (user_id, scopes) principal shape."""
    if not token:
        return None
    at = _access_tokens.get(token)
    if at is None or at.expires_at < time.time():
        return None
    return {"user_id": at.user_id, "scopes": set(at.scopes), "is_key_auth": False}


def loopback_consent(
    user_id: str, scopes: list[str] | tuple[str, ...]
) -> dict[str, Any]:
    """Record a one-time loopback consent for accounts-off installs.

    Returns the consent record. The token itself is minted as a scoped API key
    by the caller so bearer auth keeps one enforcement path.
    """
    return {
        "user_id": user_id,
        "scopes": list(scopes),
        "consent_time": time.time(),
        "loopback_only": True,
    }


def protected_resource_metadata(public_url: str) -> dict[str, Any]:
    """OAuth 2.1 protected-resource metadata document."""
    base = public_url.rstrip("/")
    endpoint = f"{base}{config.API_V1_PREFIX}/mcp"
    return {
        "resource": endpoint,
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
        "scopes_supported": list(PROTECTED_RESOURCE_SCOPES),
        "resource_documentation": f"{endpoint}/.well-known/oauth-protected-resource",
    }


def reset_all() -> None:
    """Clear in-process OAuth state (used by tests)."""
    _auth_codes.clear()
    _access_tokens.clear()


__all__ = [
    "CONSENT_SESSION_KEY",
    "PROTECTED_RESOURCE_SCOPES",
    "AccessToken",
    "AuthCode",
    "exchange_code",
    "is_loopback",
    "issue_auth_code",
    "loopback_consent",
    "protected_resource_metadata",
    "reset_all",
    "resolve_token",
    "verify_pkce",
]
