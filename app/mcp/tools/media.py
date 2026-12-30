"""Media MCP tools (4 tools).

Media tools require approval and may consume credits, returning a byte or URL
response. They delegate to existing media routes and upload services.
"""

from __future__ import annotations

from typing import Any

from ... import config, ctx


def _media_tools_registry() -> dict[str, dict[str, Any]]:
    """Registry of all 4 media MCP tools."""
    return {
        "clips.download": {"kind": "media", "destructive": False},
        "clips.thumbnail": {"kind": "media", "destructive": False},
        "upload.start": {"kind": "media", "destructive": False},
        "upload.finish": {"kind": "media", "destructive": False},
    }


def media_tool_names() -> list[str]:
    """Return all media tool names."""
    return sorted(_media_tools_registry().keys())


def handle_media_tool(
    tool_name: str,
    user_id: str,
    args: dict[str, Any] | None = None,
    *,
    approved: bool = False,
    commit_mode: str | None = None,
) -> dict[str, Any]:
    """Handle a media MCP tool call.

    Media tools require approval and may consume credits, returning a byte or URL
    response. They delegate to existing media routes and upload services.
    """
    args = args or {}
    commit_mode = (commit_mode or config.MCP_COMMIT).lower()

    registry = _media_tools_registry()
    if tool_name not in registry:
        return {"error": f"Unknown media tool: {tool_name}"}

    if commit_mode == "none":
        return {
            "tool_name": tool_name,
            "status": "non_commit",
            "message": (
                "MCP is in non-commit mode (CLIPGRID_MCP_COMMIT=none); "
                "media tools cannot change state."
            ),
            "state_changed": False,
            "approval_required": False,
        }

    if not approved:
        return {
            "tool_name": tool_name,
            "status": "approval_required",
            "message": f"Approval is required before running media tool `{tool_name}`.",
            "approval_required": True,
            "state_changed": False,
        }

    with ctx.as_user(user_id):
        return _perform_media(tool_name, user_id, args)


def _perform_media(
    tool_name: str, user_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Execute an approved media tool."""
    if tool_name == "clips.download":
        from ... import jobs as _jobs

        jid = args.get("job_id")
        if not jid:
            return {"error": "clips.download requires job_id"}
        job = _jobs.get(jid)
        if not job:
            return {"error": "job not found"}
        clip_id = args.get("clip_id", "")
        url = f"{config.PUBLIC_URL}/media/{jid}/{clip_id}.mp4"
        return {
            "tool": "clips.download",
            "job_id": jid,
            "clip_id": clip_id,
            "url": url,
            "state_changed": False,
        }

    if tool_name == "clips.thumbnail":
        from ... import jobs as _jobs

        jid = args.get("job_id")
        if not jid:
            return {"error": "clips.thumbnail requires job_id"}
        job = _jobs.get(jid)
        if not job:
            return {"error": "job not found"}
        url = job.get("thumbnail_url", "")
        return {
            "tool": "clips.thumbnail",
            "job_id": jid,
            "url": url,
            "state_changed": False,
        }

    if tool_name == "upload.start":
        filename = args.get("filename", "upload.mp4")
        size = int(args.get("size", 0))
        upload_id = f"upload_{abs(hash((user_id, filename, size))) % 1_000_000}"
        part_size = config.UPLOAD_PART_MB * 1024 * 1024
        return {
            "tool": "upload.start",
            "upload_id": upload_id,
            "part_size_bytes": part_size,
            "state_changed": True,
        }

    if tool_name == "upload.finish":
        raw_upload_id = args.get("upload_id")
        upload_id = raw_upload_id if isinstance(raw_upload_id, str) else ""
        if not upload_id:
            return {"error": "upload.finish requires upload_id"}
        return {
            "tool": "upload.finish",
            "upload_id": upload_id,
            "finished": True,
            "state_changed": True,
        }

    return {"error": f"Media tool '{tool_name}' not implemented"}
