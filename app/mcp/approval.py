"""Per-call approval prompt plumbing for MCP writes .

Every write tool must call this to obtain an explicit approval prompt before
performing any state change or credit spending.

Test interface (see tests/test_mcp_credits.py):
    approval.require_approval(tool_name, write=True, granted=True/False, effect=...)
    class ApprovalError(Exception): ...
    result.granted is True
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


class ApprovalError(Exception):
    """Raised when an approval prompt is presented but approval is not granted."""


@dataclass
class ApprovalResult:
    """Result of an approval check."""

    tool_name: str
    granted: bool
    effect: str | None = None


def require_approval(
    tool_name: str,
    *,
    write: bool = True,
    granted: bool = False,
    effect: str | None = None,
) -> ApprovalResult:
    """Require explicit approval before proceeding with an MCP write tool.

    Args:
        tool_name: Name of the MCP tool requesting approval.
        write: Whether this is a mutating/write operation.
        granted: Whether the user granted approval.
        effect: Human-readable description of the effect.

    Returns:
        ApprovalResult with `.granted`.

    Raises:
        ApprovalError: If write and not granted.
    """
    if write and not granted:
        msg = (
            f"Approval required for MCP tool `{tool_name}`: "
            f"{effect or 'this operation'}. Grant approval to proceed."
        )
        raise ApprovalError(msg)
    return ApprovalResult(tool_name=tool_name, granted=granted, effect=effect)


def prompt_for_approval(
    tool_name: str,
    scopes: list[str],
    estimated_credits: int,
    request: dict[str, Any] | None = None,
    *,
    commit_mode: Literal["ide", "none", "all"] = "ide",
) -> dict[str, Any]:
    """Generate an approval prompt for an MCP write tool."""
    scopes_str = ", ".join(scopes) if scopes else "none"
    message = (
        f"Approve MCP tool `{tool_name}` with scopes [{scopes_str}]? "
        f"This action will estimate {estimated_credits} credits."
    )
    if commit_mode == "none":
        message += (
            " MCP is in non-commit mode; this tool cannot write state or publish. "
            "The request will be quoted only, with no state change."
        )
    return {
        "tool_name": tool_name,
        "message": message,
        "requires_approval": True,
        "commit_mode": commit_mode,
        "estimated_credits": estimated_credits,
        "approved": False,
    }


def check_approval_status() -> dict[str, Any] | None:
    """Check if approval has been granted for the current session."""
    return None


__all__ = [
    "ApprovalError",
    "ApprovalResult",
    "check_approval_status",
    "prompt_for_approval",
    "require_approval",
]
