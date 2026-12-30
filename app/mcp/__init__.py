"""MCP server package .

Exposes a Streamable HTTP transport at /api/v1/mcp with OAuth 2.1 / PKCE
authentication, a credit state machine, and 32 thin wrappers over existing
services. Read-only tools never enter the credit machine; every write requires
an explicit approval prompt.
"""

from __future__ import annotations

from . import approval, credits

__all__ = [
    "approval",
    "credits",
]
