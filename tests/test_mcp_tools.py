"""Tests for the MCP tool registry and dispatch.

Covers:
- Tool registry counts: 16 read + 12 write + 4 media = 32 total
- Read tools never enter the credit machine; return estimated_credits=0
- Write tools require explicit approval on every call
- Write tools with config.MCP_COMMIT=none return non_commit refusal
- Media tools require approval
- Unapproved write returns approval_required with zero state change
- Tool-limits gate per config.MCP_TOOLS
- Registry conformance: every tool has a known kind
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config
from app.mcp import server as mcp_server
from app.mcp.tools.media import (
    handle_media_tool,
    media_tool_names,
)
from app.mcp.tools.read import READ_TOOL_NAMES, handle_read_tool
from app.mcp.tools.write import (
    _write_tools_registry,
    handle_write_tool,
)

WRITE_NAMES = sorted(_write_tools_registry())
MEDIA_NAMES = media_tool_names()


def test_registry_counts() -> None:
    assert len(READ_TOOL_NAMES) == 16
    assert len(WRITE_NAMES) == 12
    assert len(MEDIA_NAMES) == 4
    assert len(READ_TOOL_NAMES) + len(WRITE_NAMES) + len(MEDIA_NAMES) == 32


def test_registry_names_unique() -> None:
    assert len(set(READ_TOOL_NAMES)) == len(READ_TOOL_NAMES)
    assert len(set(WRITE_NAMES)) == len(WRITE_NAMES)
    assert len(set(MEDIA_NAMES)) == len(MEDIA_NAMES)
    assert set(READ_TOOL_NAMES).isdisjoint(WRITE_NAMES)
    assert set(READ_TOOL_NAMES).isdisjoint(MEDIA_NAMES)
    assert set(WRITE_NAMES).isdisjoint(MEDIA_NAMES)


def test_tool_kind_every_tool() -> None:
    """Every tool in the combined registry resolves to a kind."""
    for name in (*READ_TOOL_NAMES, *WRITE_NAMES, *MEDIA_NAMES):
        assert mcp_server._tool_kind(name) in {"read", "write", "media"}


def test_read_tools_free() -> None:
    for name in READ_TOOL_NAMES:
        out = handle_read_tool(name, "u1", {"x": 1})
        assert out["tool"] == name
        assert out["estimated_credits"] == 0
        assert out["approval_required"] is False


def test_write_tools_require_approval() -> None:
    for name in WRITE_NAMES:
        out = handle_write_tool(name, "u1", {}, approved=False)
        assert out.get("approval_required") is True
        assert out.get("state_changed") is False


def test_jobs_submit_rejects_local_file_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import jobs

    monkeypatch.setattr(config, "MCP_COMMIT", "commit")
    monkeypatch.setattr(
        jobs,
        "create",
        lambda **_kwargs: pytest.fail("local file source reached jobs.create"),
    )

    out = handle_write_tool(
        "jobs.submit",
        "u1",
        {
            "source": {"type": "file", "path": "D:\\private\\other-user.mp4"},
            "options": {},
        },
        approved=True,
    )

    assert out == {"error": "jobs.submit accepts URL sources only"}


def test_jobs_submit_creates_only_validated_url_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import jobs

    monkeypatch.setattr(config, "MCP_COMMIT", "commit")
    monkeypatch.setattr(jobs, "validate_source_url", lambda value: str(value))
    created: dict[str, object] = {}
    monkeypatch.setattr(
        jobs,
        "create",
        lambda **kwargs: created.update(kwargs) or {"id": "job-1"},
    )
    enqueued: list[dict[str, object]] = []
    monkeypatch.setattr(jobs, "enqueue", enqueued.append)

    out = handle_write_tool(
        "jobs.submit",
        "u1",
        {
            "source": {"type": "url", "url": "https://youtube.com/watch?v=abc"},
            "options": {"max_clips": 2},
        },
        approved=True,
    )

    assert created == {
        "source": {"type": "url", "url": "https://youtube.com/watch?v=abc"},
        "options": {"max_clips": 2},
        "creator": None,
    }
    assert enqueued == [{"id": "job-1"}]
    assert out["job_id"] == "job-1"


def test_write_commit_none_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MCP_COMMIT", "none")
    for name in WRITE_NAMES:
        out = handle_write_tool(name, "u1", {}, approved=True)
        assert out.get("status") == "non_commit"
        assert out.get("state_changed") is False


def test_media_require_approval() -> None:
    for name in MEDIA_NAMES:
        out = handle_media_tool(name, "u1", {}, approved=False)
        assert out.get("approval_required") is True
        assert out.get("state_changed") is False


def test_media_commit_none_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MCP_COMMIT", "none")
    for name in MEDIA_NAMES:
        out = handle_media_tool(name, "u1", {}, approved=True)
        assert out.get("status") == "non_commit"
        assert out.get("state_changed") is False


def test_tools_limit_read_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MCP_TOOLS", "read")
    for name in READ_TOOL_NAMES:
        assert mcp_server._tools_limit_allows(name) is True
    for name in (*WRITE_NAMES, *MEDIA_NAMES):
        assert mcp_server._tools_limit_allows(name) is False


def test_tools_limit_all(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MCP_TOOLS", "all")
    for name in (*READ_TOOL_NAMES, *WRITE_NAMES, *MEDIA_NAMES):
        assert mcp_server._tools_limit_allows(name) is True


def test_tools_count_invariant() -> None:
    assert len(mcp_server.ALL_TOOLS) == 32
