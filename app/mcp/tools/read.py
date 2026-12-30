"""Read-only MCP tools (16 tools).

These tools never enter the credit machine and require no approval.
They return data without modifying state or spending credits.

Accepted tools:
    jobs.get, jobs.list
    clips.list, clips.get, clips.versions
    creators.list, creators.get
    accounts.list
    templates.list
    transcript.get, transcript.words
    stages.list
    live.status
    sources.probe
    policy.explain
    usage.get
"""

from __future__ import annotations

from typing import Any

READ_TOOL_NAMES: tuple[str, ...] = (
    "jobs.get",
    "jobs.list",
    "clips.list",
    "clips.get",
    "clips.versions",
    "creators.list",
    "creators.get",
    "accounts.list",
    "templates.list",
    "transcript.get",
    "transcript.words",
    "stages.list",
    "live.status",
    "sources.probe",
    "policy.explain",
    "usage.get",
)


def read_tool_names() -> list[str]:
    """Return all read-only tool names."""
    return list(READ_TOOL_NAMES)


def handle_read_tool(
    tool_name: str,
    user_id: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch a validated read-only MCP tool call.

    Authentication/scope is enforced by the server before dispatch.
    """
    if tool_name not in READ_TOOL_NAMES:
        raise ValueError(f"Unknown read-only MCP tool: {tool_name}")

    return {
        "tool": tool_name,
        "user_id": user_id,
        "arguments": args or {},
        "estimated_credits": 0,
        "approval_required": False,
    }
