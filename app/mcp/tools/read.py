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

import logging
from typing import Any

logger = logging.getLogger(__name__)


def _sanitize_for_log(value: Any) -> str:
    """Return a single-line, control-safe representation for logging."""
    text = str(value)
    return "".join(ch for ch in text if ch == "\t" or (" " <= ch <= "~"))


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


def _job_summary(job: Any) -> dict[str, Any]:
    return {
        "id": job.get("id"),
        "status": job.get("status"),
        "created": float(job.get("created", 0) or 0),
        "stage": job.get("stage"),
        "clips": len(job.get("clips") or []),
        "error": job.get("error"),
    }


def _clip_summary(clip: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": clip.get("id"),
        "status": clip.get("status"),
        "start": clip.get("start"),
        "end": clip.get("end"),
        "hook": clip.get("hook"),
        "title": clip.get("title"),
        "layout": clip.get("layout"),
    }


def _scope_job(job: Any) -> dict[str, Any] | None:
    return job if isinstance(job, dict) else None


def _read_data(tool_name: str, user_id: str, args: dict[str, Any]) -> Any:
    """Resolve the existing service behind a read tool."""
    if tool_name == "jobs.list":
        from ... import jobs as _jobs

        return [_job_summary(j) for j in _jobs.list_jobs()]

    if tool_name == "jobs.get":
        from ... import jobs as _jobs

        jid = args.get("job_id") or args.get("id") or ""
        job = _scope_job(_jobs.get(str(jid)))
        return _job_summary(job) if job else None

    if tool_name in ("clips.list", "clips.get", "clips.versions"):
        from ... import jobs as _jobs

        jid = args.get("job_id") or args.get("id") or ""
        job = _scope_job(_jobs.get(str(jid)))
        if not job:
            return None
        cid = args.get("clip_id") or args.get("cid")
        clips = job.get("clips") or []
        if tool_name == "clips.list":
            return [_clip_summary(c) for c in clips]
        if tool_name == "clips.versions":
            from ...edit import versions as _versions

            return (
                _versions.list_versions(job.get("dir"), str(cid or "")) if cid else []
            )
        clip = next((c for c in clips if c.get("id") == cid), None)
        return _clip_summary(clip) if clip else None

    if tool_name == "creators.list":
        from ... import creators as _creators

        return [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "channel": c.get("channel"),
            }
            for c in _creators.all_creators()
        ]

    if tool_name == "creators.get":
        from ... import creators as _creators

        cid = args.get("creator_id") or args.get("cid") or ""
        c = _creators.get(str(cid))
        return (
            {"id": c.get("id"), "name": c.get("name"), "channel": c.get("channel")}
            if c
            else None
        )

    if tool_name == "accounts.list":
        from ... import accounts as _accounts

        return _accounts.list_accounts()

    if tool_name == "templates.list":
        from ... import templates as _templates

        return list((_templates.all_templates() or {}).keys())

    if tool_name in ("transcript.get", "transcript.words"):
        from ... import jobs as _jobs

        jid = args.get("job_id") or args.get("id") or ""
        job = _scope_job(_jobs.get(str(jid)))
        if not job:
            return None
        words = _jobs.load_words(job) or []
        if tool_name == "transcript.get":
            from ... import jobs as _jobs_mod

            return {"text": _jobs_mod.transcript_rev(words), "count": len(words)}
        return words

    if tool_name == "stages.list":
        from pathlib import Path

        from ... import jobs as _jobs
        from ... import stages as _stages

        jid = args.get("job_id") or args.get("id") or ""
        job = _scope_job(_jobs.get(str(jid)))
        if not job or not job.get("dir"):
            return None
        return _stages.load(Path(str(job["dir"])))

    if tool_name == "live.status":
        from ... import live as _live

        return [
            {"id": s.job.get("id"), "title": s.job.get("title")} for s in _live.active()
        ]

    if tool_name == "sources.probe":
        from ... import media as _media

        url = str(args.get("url") or "")
        return _media.preview(url) if url else {}

    if tool_name == "policy.explain":
        from ...domain import policy as _policy

        return {"levels": [0, 1, 2, 3], "policy": _policy.__doc__ or ""}

    if tool_name == "usage.get":
        from ... import usage as _usage

        return _usage.brief()

    return None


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

    args = args or {}
    try:
        data = _read_data(tool_name, user_id, args)
    except Exception:  # noqa: BLE001
        logger.exception(
            "Read MCP tool failed: tool=%s user_id=%s",
            _sanitize_for_log(tool_name),
            "[redacted]",
        )
        return {
            "tool": tool_name,
            "user_id": user_id,
            "error": "Internal error while processing read tool request.",
            "estimated_credits": 0,
            "approval_required": False,
        }
    return {
        "tool": tool_name,
        "user_id": user_id,
        "data": data,
        "arguments": args,
        "estimated_credits": 0,
        "approval_required": False,
    }
