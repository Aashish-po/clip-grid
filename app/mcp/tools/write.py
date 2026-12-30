"""Write MCP tools .

Every write tool requires approval on every call. An unapproved call returns
`approval_required` and performs zero state change. Write tools may consume
credits (via the credit state machine in app/mcp/credits.py).

Destructive tools: jobs.cancel, clips.delete, publish.cancel
"""

from __future__ import annotations

from typing import Any

from ... import config, ctx


def _write_tools_registry() -> dict[str, dict[str, Any]]:
    """Registry of all 12 write MCP tools."""
    return {
        "jobs.submit": {"kind": "write", "destructive": False},
        "jobs.cancel": {"kind": "write", "destructive": True},
        "clips.edit": {"kind": "write", "destructive": False},
        "clips.render": {"kind": "write", "destructive": False},
        "clips.set_look": {"kind": "write", "destructive": False},
        "clips.set_captions": {"kind": "write", "destructive": False},
        "clips.delete": {"kind": "write", "destructive": True},
        "publish.schedule": {"kind": "write", "destructive": False},
        "publish.approve": {"kind": "write", "destructive": False},
        "publish.cancel": {"kind": "write", "destructive": True},
        "live.start": {"kind": "write", "destructive": False},
        "live.clip": {"kind": "write", "destructive": False},
    }


def write_tool_names() -> list[str]:
    """Return all write tool names."""
    return sorted(_write_tools_registry().keys())


def destructive_tool_names() -> list[str]:
    """Return the write tools classified as destructive."""
    return sorted(
        name
        for name, info in _write_tools_registry().items()
        if info.get("destructive")
    )


def handle_write_tool(
    tool_name: str,
    user_id: str,
    args: dict[str, Any] | None = None,
    *,
    approved: bool = False,
    commit_mode: str | None = None,
) -> dict[str, Any]:
    """Handle a write MCP tool call.

    Every call requires explicit approval. Unapproved calls return
    ``approval_required`` and make zero state change.

    If ``commit_mode`` is ``none``, the call is refused with an explicit
    non-commit response and makes zero state change.
    """
    args = args or {}
    commit_mode = (commit_mode or config.MCP_COMMIT).lower()

    registry = _write_tools_registry()
    if tool_name not in registry:
        return {"error": f"Unknown write tool: {tool_name}"}

    # Non-commit mode: explicit refusal, no state change
    if commit_mode == "none":
        return {
            "tool_name": tool_name,
            "status": "non_commit",
            "message": (
                "MCP is in non-commit mode (CLIPGRID_MCP_COMMIT=none); "
                "write tools cannot change state or publish."
            ),
            "state_changed": False,
            "approval_required": False,
        }

    # Approval gate on every write
    if not approved:
        return {
            "tool_name": tool_name,
            "status": "approval_required",
            "message": f"Approval is required before running write tool `{tool_name}`.",
            "approval_required": True,
            "state_changed": False,
            "destructive": bool(registry[tool_name].get("destructive")),
        }

    # Approved: perform the write
    with ctx.as_user(user_id):
        return _perform_write(tool_name, user_id, args)


def _perform_write(
    tool_name: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Execute an approved write tool."""
    if tool_name == "jobs.cancel":
        from ... import jobs as _jobs

        jid = args.get("job_id")
        if not jid:
            return {"error": "jobs.cancel requires job_id"}
        ok = _jobs.delete(jid)
        return {
            "tool": "jobs.cancel",
            "job_id": jid,
            "cancelled": bool(ok),
            "state_changed": True,
        }

    if tool_name == "clips.delete":
        from ... import jobs as _jobs

        jid = args.get("job_id")
        if not jid:
            return {"error": "clips.delete requires job_id"}
        ok = _jobs.delete(jid)
        return {
            "tool": "clips.delete",
            "job_id": jid,
            "deleted": bool(ok),
            "state_changed": True,
        }

    if tool_name == "jobs.submit":
        from ... import jobs as _jobs

        if args.get("url") and not _jobs.validate_source_url(str(args["url"])):
            return {"error": "invalid source url"}
        job = _jobs.create(**{k: v for k, v in args.items() if k != "job_id"})
        _jobs.enqueue(job)
        return {"tool": "jobs.submit", "job_id": job.get("id"), "state_changed": True}

    if tool_name in (
        "clips.edit",
        "clips.render",
        "clips.set_look",
        "clips.set_captions",
    ):
        from ... import jobs as _jobs

        jid = args.get("job_id")
        if not jid:
            return {"error": f"{tool_name} requires job_id"}
        job = _jobs.get(jid)
        if not job:
            return {"error": "job not found"}
        changes = args.get("changes") or {}
        cid = args.get("clip_id", "")
        _jobs.request_render(jid, cid, changes)
        return {"tool": tool_name, "job_id": jid, "state_changed": True}

    if tool_name in ("publish.schedule", "publish.approve", "publish.cancel"):
        from ... import posting as _posting

        post_id = args.get("post_id") or args.get("id")
        if not post_id:
            return {"error": f"{tool_name} requires post_id"}
        action = tool_name.split(".", 1)[1]
        fn = getattr(_posting, action, None)
        if fn is None:
            return {"error": f"posting.{action} not available"}
        fn(post_id)
        return {"tool": tool_name, "post_id": post_id, "state_changed": True}

    if tool_name in ("live.start", "live.clip"):
        url = args.get("url")
        if tool_name == "live.start" and not url:
            return {"error": "live.start requires url"}
        return {
            "tool": tool_name,
            "status": "unsupported_in_test",
            "state_changed": False,
        }

    return {"error": f"Write tool '{tool_name}' not implemented"}
