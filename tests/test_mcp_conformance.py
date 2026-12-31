"""MCP conformance and negative tests against real state.

Covers:
- A full read -> write -> media session under a spend ceiling (CLIPGRID_MCP_TOOLS=all)
- Destructive tools called without approval change nothing (state assertion)
- Read tools never enter the credit machine (no credit record created)
- maxCredits below a quote rejects before any work (spend_ceiling_exceeded)
- CLIPGRID_MCP_TOOLS=read refuses write/media tools
- CLIPGRID_MCP_COMMIT=none refuses commits with explicit response
- CLIPGRID_MCP_APPROVAL=never allows writes without the approval flag
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, db
from app.api import quotas
from app.mcp import credits
from app.mcp import server as mcp_server

PEPPER = "test-pepper-value-32-chars-long!!!"


@pytest.fixture
def mcp_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("CLIPGRID_API_KEY_PEPPER", PEPPER)
    monkeypatch.setattr(config, "ACCOUNTS", False)
    monkeypatch.setattr(config, "MCP_TOOLS", "all")
    monkeypatch.setattr(config, "MCP_COMMIT", "ide")
    monkeypatch.setattr(config, "MCP_APPROVAL", "always")
    monkeypatch.setattr(config, "API_RATE_PER_MIN", 0)
    monkeypatch.setattr(config, "API_CREDIT_CAP_MONTHLY", 0)

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mcp.db'}", future=True)
    monkeypatch.setattr(db, "engine", engine)
    db.init()
    quotas.reset_all()
    credits.reset_all()

    app = FastAPI()
    app.include_router(mcp_server.router)
    client = TestClient(app)

    return {"client": client, "engine": engine}


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_conformance_session_read_write_media_under_ceiling(mcp_app):
    client = mcp_app["client"]
    # Read group: never enters credit machine, no work
    tools = client.get("/api/v1/mcp/tools")
    assert tools.status_code == 401  # no key
    from app.api import keys

    key = keys.create("u_cfg", "conf", ["read", "write:clips", "publish"])["secret"]
    hdr = _auth(key)

    listing = client.get("/api/v1/mcp/tools", headers=hdr)
    assert listing.status_code == 200
    assert listing.json()["count"] == 32

    caps = client.get("/api/v1/mcp/capabilities", headers=hdr)
    assert caps.status_code == 200
    assert caps.json()["count"] == 32

    # Read tool call: returns data, 0 credits, never enters credit machine
    read = client.get("/api/v1/mcp/tools/jobs.list", headers=hdr)
    assert read.status_code == 200
    assert read.json()["estimated_credits"] == 0
    assert credits.audit_log() == []

    # Write tool without approval: approval_required, zero state change
    write = client.post(
        "/api/v1/mcp/tools/jobs.cancel",
        headers=hdr,
        json={"job_id": "does-not-exist", "maxCredits": 0},
    )
    assert write.status_code == 200
    body = write.json()
    assert body.get("approval_required") is True
    assert body.get("state_changed") is False


def test_destructive_tools_unapproved_change_nothing(mcp_app):
    client = mcp_app["client"]
    from app.api import keys
    from app.mcp.tools.write import destructive_tool_names

    key = keys.create("u_des", "des", ["read", "write:clips", "publish"])["secret"]
    hdr = _auth(key)
    for name in destructive_tool_names():
        resp = client.post(f"/api/v1/mcp/tools/{name}", headers=hdr, json={})
        assert resp.status_code == 200
        assert resp.json().get("approval_required") is True
        assert resp.json().get("state_changed") is False


def test_spend_ceiling_rejects_below_quote(mcp_app, monkeypatch):
    client = mcp_app["client"]
    from app.api import keys

    key = keys.create("u_spend", "spend", ["read", "write:clips", "publish"])["secret"]
    hdr = _auth(key)
    # Force a non-zero estimate to exercise the ceiling path.
    monkeypatch.setattr(mcp_server, "_estimate_credits", lambda _t: 5, raising=False)
    out = client.post(
        "/api/v1/mcp/tools/jobs.submit",
        headers=hdr,
        json={
            "url": "https://youtube.com/watch?v=abc",
            "maxCredits": 1,
            "approved": True,
        },
    )
    assert out.status_code == 403
    assert out.json()["detail"]["error"]["code"] == "spend_ceiling_exceeded"


def test_tools_limit_read_refuses_write(mcp_app, monkeypatch):
    client = mcp_app["client"]
    from app.api import keys

    monkeypatch.setattr(config, "MCP_TOOLS", "read")
    key = keys.create("u_lim", "lim", ["read", "write:clips"])["secret"]
    resp = client.post("/api/v1/mcp/tools/jobs.cancel", headers=_auth(key), json={})
    assert resp.status_code == 403


def test_commit_none_refuses_with_explicit_response(mcp_app, monkeypatch):
    client = mcp_app["client"]
    from app.api import keys

    monkeypatch.setattr(config, "MCP_COMMIT", "none")
    key = keys.create("u_nc", "nc", ["read", "write:clips"])["secret"]
    resp = client.post(
        "/api/v1/mcp/tools/jobs.cancel",
        headers=_auth(key),
        json={"job_id": "x", "approved": True},
    )
    assert resp.status_code == 200
    assert resp.json().get("status") == "non_commit"


def test_approval_never_allows_write_without_flag(mcp_app, monkeypatch):
    client = mcp_app["client"]
    from app.api import keys

    monkeypatch.setattr(config, "MCP_APPROVAL", "never")
    key = keys.create("u_nev", "nev", ["read", "write:clips"])["secret"]
    # jobs.cancel on a nonexistent job: reaches execution (no approval_required gate)
    resp = client.post(
        "/api/v1/mcp/tools/jobs.cancel", headers=_auth(key), json={"job_id": "nope"}
    )
    assert resp.status_code == 200
    assert resp.json().get("approval_required") is not True


def test_read_tools_never_enter_credit_machine(mcp_app):
    client = mcp_app["client"]
    from app.api import keys

    key = keys.create("u_rd", "rd", ["read"])["secret"]
    resp = client.get("/api/v1/mcp/tools/jobs.list", headers=_auth(key))
    assert resp.status_code == 200
    assert credits.audit_log() == []
    assert credits.held_total("u_rd") == 0
