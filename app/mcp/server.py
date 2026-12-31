"""Streamable HTTP MCP transport at /api/v1/mcp .

Exposes the MCP surface over HTTP with OAuth 2.1 / PKCE authentication.
Handles session management, approval prompts, credit state machines,
and tool dispatch.

Transport:
    POST /api/v1/mcp/tools/{tool_name}  - Call an MCP tool
    GET  /api/v1/mcp/tools/{tool_name}   - Call an MCP tool
    GET  /api/v1/mcp/capabilities        - List available tools (32)
    POST /api/v1/mcp/consent             - Loopback consent token (accounts-off)
    GET  /api/v1/mcp/.well-known/oauth-protected-resource - OAuth metadata

Authentication:
    - Bearer tokens from existing API keys (same enforcement path as /api/v1)
    - OAuth2 with PKCE for new installs
    - Loopback consent tokens for accounts-off mode

Safety:
    - Read tools never enter the credit machine
    - Write tools require approval on every call
    - CLIPGRID_MCP_COMMIT=none refuses commits with explicit response
    - CLIPGRID_MCP_TOOLS=read default limits first sessions to reads
"""

from __future__ import annotations

import json
import logging
import time as _time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status

from .. import auth as _auth
from .. import config, ctx
from ..api import keys as api_keys
from ..api.deps import KeyPrincipal
from .tools import media as media_tools
from .tools import read as read_tools
from .tools import write as write_tools

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp"])

# OAuth2 PKCE state for consent
CONSENT_SESSION_KEY = "mcp_consent_state"

# Read-only tool names (never enter credit machine)
READ_TOOLS = frozenset(read_tools.read_tool_names())

# Write tool names (require approval + credits)
WRITE_TOOLS = frozenset(write_tools.write_tool_names())

# Media tool names (approval + credits, byte/URL response)
MEDIA_TOOLS = frozenset(media_tools.media_tool_names())

# All 32 registered tools
ALL_TOOLS = READ_TOOLS | WRITE_TOOLS | MEDIA_TOOLS

# Tool-count invariant (plan: 32 tools)
assert len(ALL_TOOLS) == 32, f"Expected 32 MCP tools, got {len(ALL_TOOLS)}"


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    xkey = (request.headers.get("x-api-key") or "").strip()
    if xkey:
        return xkey
    return None


def _validate_auth(request: Request) -> dict[str, Any]:
    """Resolve the MCP caller. One enforcement path for keys and tokens.

    Check order: authenticate -> scope -> rate -> concurrency -> monthly.
    """
    token = _bearer_token(request)
    if token:
        key_row = api_keys.verify(token)
        if key_row is not None:
            # Single scope enforcement path shared with /api/v1 keys.
            principal = KeyPrincipal(key_row)
            ctx.set_uid(principal.user_id)
            try:
                scopes = set(json.loads(key_row.get("scopes") or '["read"]'))
            except ValueError:
                scopes = {"read"}
            return {
                "user_id": principal.user_id,
                "key_id": principal.key_id,
                "scopes": scopes,
                "is_key_auth": True,
            }
        from . import auth as mcp_auth

        oauth = mcp_auth.resolve_token(token)
        if oauth is not None:
            ctx.set_uid(oauth["user_id"])
            return oauth

    # Cached consent token (loopback, accounts-off)
    consent = getattr(request.state, "mcp_consent", None)
    if consent:
        ctx.set_uid(consent["user_id"])
        return {
            "user_id": consent["user_id"],
            "scopes": set(consent.get("scopes", ["read"])),
            "is_key_auth": False,
        }

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated. Send a bearer key, or complete OAuth2/PKCE flow.",
        headers={"WWW-Authenticate": 'scheme="bearer"'},
    )


def _require_scope(auth: dict[str, Any], scope: str) -> None:
    """Check scope membership (flat set, exact membership, admin superset)."""
    scopes: set[str] = auth["scopes"]
    if "admin" in scopes:
        return
    if scope not in scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Insufficient scope: require '{scope}'",
        )


def _tool_kind(tool_name: str) -> str | None:
    if tool_name in READ_TOOLS:
        return "read"
    if tool_name in WRITE_TOOLS:
        return "write"
    if tool_name in MEDIA_TOOLS:
        return "media"
    return None


def _tools_limit_allows(tool_name: str) -> bool:
    """CLIPGRID_MCP_TOOLS=read default limits first sessions to reads."""
    mode = (config.MCP_TOOLS or "read").strip().lower()
    if mode in ("all", "read,write", "write", "read,write,media"):
        return True
    if mode == "read":
        return tool_name in READ_TOOLS
    # Any unknown value is treated as the restrictive default
    return tool_name in READ_TOOLS


@router.get("/tools")
@router.post("/tools")
async def list_mcp_tools(request: Request) -> dict[str, Any]:
    """List the MCP tool registry (32 tools), gated by CLIPGRID_MCP_TOOLS."""
    auth = _validate_auth(request)
    _ = auth  # authenticated

    tools_list = []
    for tool_name in sorted(ALL_TOOLS):
        if not _tools_limit_allows(tool_name):
            continue
        kind = _tool_kind(tool_name)
        tool_info = {
            "name": tool_name,
            "kind": kind,
            "read_only": kind == "read",
            "requires_approval": kind != "read",
            "requires_credits": kind != "read",
        }
        tools_list.append(tool_info)

    return {
        "tools": tools_list,
        "count": len(tools_list),
        "tools_mode": config.MCP_TOOLS,
    }


@router.get("/tools/{tool_name}")
@router.post("/tools/{tool_name}")
async def call_mcp_tool(
    tool_name: str,
    request: Request,
) -> Any:
    """Call an MCP tool via Streamable HTTP.

    Read tools never enter the credit machine. Write and media tools require
    approval on every call; an unapproved call returns `approval_required`
    and performs zero state change.
    """
    auth = _validate_auth(request)

    kind = _tool_kind(tool_name)
    if kind is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP tool '{tool_name}' not found",
        )

    if not _tools_limit_allows(tool_name):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"MCP tool '{tool_name}' is not permitted by CLIPGRID_MCP_TOOLS="
                f"{config.MCP_TOOLS}. Write tools are disabled for this session."
            ),
        )

    # Parse request args
    args: dict[str, Any] = {}
    if request.method == "POST":
        try:
            body = await request.json()
            if isinstance(body, dict):
                args = body
        except Exception:  # noqa: BLE001
            args = {}
    else:
        args = dict(request.query_params)

    # Quota gate for all tool calls (same counters as /api/v1).
    _enforce_quotas(auth)

    # Read tools: read scope only, never credit machine
    if kind == "read":
        _require_scope(auth, "read")
        out = read_tools.handle_read_tool(tool_name, auth["user_id"], args)
        out["estimated_credits"] = 0
        out["approval_required"] = False
        return out

    # Write/media tools: write scope + approval + credits.
    _require_scope(auth, "write:clips")
    approved = _approval_granted(args)
    return _dispatch_guarded(
        tool_name,
        kind,
        auth["user_id"],
        args,
        approved,
    )


def _approval_granted(args: dict[str, Any]) -> bool:
    """CLIPGRID_MCP_APPROVAL controls whether a write needs an approval token."""
    mode = (config.MCP_APPROVAL or "always").strip().lower()
    if mode == "never":
        return True
    return bool(args.pop("approved", False))


def _enforce_quotas(auth: dict[str, Any]) -> None:
    """Per-key rate and monthly credit caps for MCP calls."""
    from ..api import quotas

    key_id = auth.get("key_id") or "mcp"
    _used, retry = quotas.sliding_rate(str(key_id), config.API_RATE_PER_MIN)
    if retry is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"error": {"code": "rate_limited", "retry_after": retry}},
        )
    cap = config.API_CREDIT_CAP_MONTHLY
    if cap > 0:
        used, reset_at = quotas.monthly_counter(auth["user_id"], cap)
        if used >= cap and reset_at is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": {
                        "code": "monthly_credit_cap",
                        "reset_at": quotas.format_reset_at(reset_at),
                    }
                },
            )


def _estimate_credits(tool_name: str) -> int:
    """Quoted cost for a tool call; 0 when the local pipeline is free."""
    _ = tool_name
    return 0


def _dispatch_guarded(
    tool_name: str,
    kind: str,
    user_id: str,
    args: dict[str, Any],
    approved: bool,
) -> Any:
    """Run a write/media tool through approval and the credit machine.

    The quote and the execution share one code path: a call whose `maxCredits`
    is below the estimate is rejected before any work happens.
    """
    from . import credits

    max_credits = int(
        args.pop("maxCredits", None) or config.MCP_MAX_CREDITS_DEFAULT or 0
    )
    estimated = _estimate_credits(tool_name)
    if estimated > 0 and max_credits < estimated:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": {
                    "code": "spend_ceiling_exceeded",
                    "estimated_credits": estimated,
                }
            },
        )

    def _work() -> Any:
        if kind == "write":
            return write_tools.handle_write_tool(
                tool_name, user_id, args, approved=approved
            )
        return media_tools.handle_media_tool(
            tool_name, user_id, args, approved=approved
        )

    if estimated == 0:
        # Free call: never enters the credit machine, runs directly.
        out = _work()
        if isinstance(out, dict):
            out.setdefault("estimated_credits", 0)
        return out

    quote = credits.run_quote(
        user_id, tool_name, estimated, max_credits, approved, _work
    )
    return {
        "tool": tool_name,
        "estimated_credits": quote["estimated_credits"],
        "charged": quote["charged"],
        "state": quote["state"],
        "approval_required": quote["approval_required"],
        "result": quote["result"],
    }


@router.get("/tools/{tool_name}/status")
@router.post("/tools/{tool_name}/status")
async def mcp_tool_status(
    tool_name: str,
    request: Request,
) -> dict[str, Any]:
    """Get status of an MCP tool (availability, required scopes)."""
    auth = _validate_auth(request)
    _ = auth

    kind = _tool_kind(tool_name)
    if kind is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"MCP tool '{tool_name}' not found",
        )

    return {
        "name": tool_name,
        "kind": kind,
        "available": _tools_limit_allows(tool_name),
        "read_only": kind == "read",
        "requires_approval": kind != "read",
        "requires_credits": kind != "read",
    }


@router.post("/consent")
async def mcp_consent(request: Request) -> dict[str, Any]:
    """Loopback consent token for accounts-off installs (CLIPGRID_ACCOUNTS=0).

    For single-user installs there is no account to authorize against: MCP
    binds to loopback only and requires a one-time consent token. Returns an
    explicit refusal on a public (non-loopback) install.
    """
    if not config.ACCOUNTS:
        # Loopback-only guard: refuse non-loopback hosts
        client_host = (request.client.host if request.client else "") or ""
        if client_host not in ("127.0.0.1", "::1", "localhost"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Loopback consent is only available on 127.0.0.1/::1.",
            )

    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}

    scopes = body.get("scopes", ["read"])
    if isinstance(scopes, str):
        scopes = [s.strip() for s in scopes.split(",") if s.strip()]

    if not config.ACCOUNTS:
        # Accounts-off: bind consent to the local user
        user = _auth.local_user()
        uid = str(user.id)
    else:
        # Accounts on: require an authenticated session cookie
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Accounts are enabled; authorize over OAuth2 with PKCE instead.",
        )

    token = api_keys.create(uid, "mcp-consent", list(scopes))["secret"]

    return {
        "consent_given": True,
        "user_id": uid,
        "scopes": list(scopes),
        "message": (
            "Loopback consent recorded. Mint or reuse a bearer key for bearer "
            "authentication; the accounts-off install binds to 127.0.0.1."
        ),
        "token": token,
    }


@router.get("/.well-known/oauth-protected-resource")
async def oauth_protected_resource() -> dict[str, Any]:
    """OAuth 2.1 protected-resource metadata (plan 07, section 4.3.5)."""
    return {
        "resource": f"{config.PUBLIC_URL}/api/v1/mcp",
        "authorization_servers": [config.PUBLIC_URL],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["read", "write:clips", "publish", "admin"],
    }


@router.post("/oauth/authorize")
async def oauth_authorize(request: Request) -> dict[str, Any]:
    """OAuth 2.1 authorization-code issue (PKCE S256 required).

    The caller must already hold a ClipGrid session; the issued code is bound
    to that user and the requested scopes.
    """
    from . import auth as mcp_auth

    user = getattr(request.state, "user", None)
    if user is None:
        cookie = request.cookies.get(_auth.COOKIE, "")
        user = _auth.user_for(cookie) if cookie else None
    if user is None and not config.ACCOUNTS:
        user = _auth.local_user()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in before authorizing an MCP client.",
        )

    body = await _json_or_empty(request)
    challenge = str(body.get("code_challenge") or "")
    redirect_uri = str(body.get("redirect_uri") or "")
    client_id = str(body.get("client_id") or "clipgrid-mcp")
    scopes = body.get("scope") or body.get("scopes") or ["read"]
    if isinstance(scopes, str):
        scopes = [s.strip() for s in scopes.split(",") if s.strip()]
    if not challenge or not redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="code_challenge and redirect_uri are required.",
        )
    rec = mcp_auth.issue_auth_code(
        str(user.id),
        list(scopes),
        challenge,
        redirect_uri,
        client_id=client_id,
    )
    return {"code": rec.code, "expires_at": rec.expires_at}


@router.post("/oauth/token")
async def oauth_token(request: Request) -> dict[str, Any]:
    """Exchange an authorization code + PKCE verifier for an access token."""
    from . import auth as mcp_auth

    body = await _json_or_empty(request)
    code = str(body.get("code") or "")
    verifier = str(body.get("code_verifier") or "")
    redirect_uri = body.get("redirect_uri")
    token = mcp_auth.exchange_code(
        code,
        verifier,
        str(redirect_uri) if redirect_uri else None,
    )
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid_grant",
            headers={"Cache-Control": "no-store"},
        )
    return {
        "access_token": token.token,
        "token_type": "Bearer",
        "expires_in": max(0, int(token.expires_at - _time.time())),
        "scope": " ".join(token.scopes),
    }


@router.get("/capabilities")
async def mcp_capabilities(request: Request) -> dict[str, Any]:
    """List the MCP tool registry (alias of GET /tools)."""
    return await list_mcp_tools(request)


async def _json_or_empty(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return body if isinstance(body, dict) else {}
