"""Write MCP tools .

Every write tool requires approval on every call. An unapproved call returns
`approval_required` and performs zero state change. Write tools may consume
credits (via the credit state machine in app/mcp/credits.py).

Destructive tools: jobs.cancel, clips.delete, publish.cancel
"""

from __future__ import annotations

import logging
from typing import Any

from ... import config, ctx

logger = logging.getLogger(__name__)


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
        ok = _jobs.cancel(str(jid))
        return {
            "tool": "jobs.cancel",
            "job_id": jid,
            "cancelled": bool(ok),
            "state_changed": True,
        }

    if tool_name == "clips.delete":
        from ... import account as _account

        jid = args.get("job_id")
        cid = args.get("clip_id") or args.get("cid")
        if not jid or not cid:
            return {"error": "clips.delete requires job_id and clip_id"}
        ok = _account.delete_clip(str(jid), str(cid))
        return {
            "tool": "clips.delete",
            "job_id": jid,
            "clip_id": cid,
            "deleted": bool(ok),
            "state_changed": True,
        }

    if tool_name == "jobs.submit":
        from ... import jobs as _jobs

        raw_source = args.get("source")
        if raw_source is None and args.get("url"):
            raw_source = {"url": args["url"]}
        if not isinstance(raw_source, dict):
            return {"error": "jobs.submit requires a URL source"}
        if "path" in raw_source or raw_source.get("type") not in (None, "url"):
            return {"error": "jobs.submit accepts URL sources only"}

        try:
            url = _jobs.validate_source_url(raw_source.get("url"))
        except ValueError:
            return {"error": "invalid source url"}
        if not url:
            return {"error": "invalid source url"}

        options = args.get("options", {})
        if not isinstance(options, dict):
            return {"error": "jobs.submit options must be an object"}
        source = {"type": "url", "url": url}
        job = _jobs.create(
            source=source,
            options=options,
            creator=args.get("creator"),
        )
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
        return _publish_write(tool_name, user_id, args)

    if tool_name in ("live.start", "live.clip"):
        return _live_write(tool_name, user_id, args)

    return {"error": f"Write tool '{tool_name}' not implemented"}


def _publish_write(
    tool_name: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    """publish.* tools operate on the posts table for this user."""
    from ... import db
    from ... import posting as _posting

    post_id = args.get("post_id") or args.get("id")
    if not post_id:
        return {"error": f"{tool_name} requires post_id"}
    try:
        pid = int(post_id)
    except (TypeError, ValueError):
        return {"error": f"{tool_name} post_id must be numeric"}
    with db.engine.begin() as conn:
        row = (
            conn.execute(
                db.posts.select().where(
                    db.posts.c.id == pid,
                    db.posts.c.user_id == user_id,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return {"error": "post not found"}
        if tool_name == "publish.cancel":
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id == pid)
                .values(state=_posting.CANCELLED)
            )
            state = _posting.CANCELLED
        elif tool_name == "publish.approve":
            conn.execute(
                db.posts.update()
                .where(db.posts.c.id == pid)
                .values(state=_posting.SCHEDULED)
            )
            state = _posting.SCHEDULED
        else:
            state = row["state"]
    return {
        "tool": tool_name,
        "post_id": str(pid),
        "state": state,
        "state_changed": True,
    }


def _live_write(tool_name: str, user_id: str, args: dict[str, Any]) -> dict[str, Any]:
    """live.start / live.clip operate on live sessions for this user."""
    from ... import live as _live

    if tool_name == "live.start":
        url = str(args.get("url") or "").strip()
        if not url:
            return {"error": "live.start requires url"}
        from ... import creators as _creators

        creator = _creators.get(str(args.get("creator_id") or "")) or dict(
            _creators.DEFAULTS, name="MCP"
        )
        try:
            job = _live.start_session(creator, url)
        except ValueError as exc:
            logger.exception("live.start failed", exc_info=exc)
            return {"error": "Unable to start live session"}
        return {
            "tool": tool_name,
            "job_id": str(job.get("id")),
            "state_changed": True,
        }

    # live.clip
    url = str(args.get("url") or "").strip()
    seconds = float(args.get("seconds") or 30)
    if not url:
        return {"error": "live.clip requires url"}
    from ... import creators as _creators

    creator = _creators.get(str(args.get("creator_id") or "")) or dict(
        _creators.DEFAULTS, name="MCP"
    )
    try:
        job = _live.start_session(creator, url)
    except ValueError as exc:
        logger.exception("live.clip failed", exc_info=exc)
        return {"error": "Unable to start live session"}
    return {
        "tool": tool_name,
        "job_id": str(job.get("id")),
        "seconds": seconds,
        "state_changed": True,
    }
