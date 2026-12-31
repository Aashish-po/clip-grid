"""Tests for the MCP credit state machine.

Covers all six invariants:

1. ``estimated_credits == 0`` is a valid free quote: no work, no charge.
2. ``maxCredits < estimated_credits`` -> quote-only, stays at ``quoted``.
3. ``held`` reserves before work; ``charged <= held``; ``released`` returns the full hold.
4. A ``held`` row older than ``CLIPGRID_MCP_HOLD_TTL_S`` is released by the reaper and logged.
5. Quote and execution share one code path; no separate estimate endpoint.
6. Approval required for every write; unapproved call -> ``approval_required``, zero state change.
"""

from __future__ import annotations

import pathlib
import sys
import time
from collections.abc import Iterator

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config
from app.mcp import approval, credits


@pytest.fixture(autouse=True)
def _clean_machine(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(config, "MCP_APPROVAL", "never")
    monkeypatch.setattr(config, "MCP_HOLD_TTL_S", 1)
    credits.reset_all()
    yield
    credits.reset_all()


class TestInvariantZeroFreeQuote:
    """Invariant 1: estimated_credits == 0 performs no work and charges nothing."""

    def test_zero_estimate_charges_nothing(self) -> None:
        out = credits.run_quote("u1", "jobs.list", 0, 0)
        assert out["estimated_credits"] == 0
        assert out["charged"] == 0
        assert out["performed"] is False
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.QUOTED
        assert credits.held_total("u1") == 0

    def test_zero_estimate_with_positive_ceiling_still_free(self) -> None:
        out = credits.run_quote("u1", "jobs.list", 0, 50)
        assert out["charged"] == 0
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.QUOTED


class TestInvariantQuoteBelowCeiling:
    """Invariant 2: maxCredits < estimated_credits -> quote-only, stays at quoted."""

    def test_max_credits_below_quote_rejected(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=3
        )
        assert out["state"] == credits.REJECTED
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.REJECTED
        assert rec.charged == 0
        assert credits.held_total("u1") == 0

    def test_equal_max_and_estimate_allowed(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=10
        )
        assert out["state"] == credits.QUOTED
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.QUOTED


class TestInvariantHoldChargeRelease:
    """Invariant 3: held reserves before work; charged <= held; released returns full hold."""

    def test_then_charge_le_held(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=10, approved=True
        )
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.HELD
        assert rec.held == 10
        credits.charge(rec.id, actual_credits=4)
        updated = credits.get(rec.id)
        assert updated is not None
        assert updated.state == credits.CHARGED
        assert updated.charged == 4
        assert updated.charged <= updated.held

    def test_charge_exceeds_held_rejected(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=10, approved=True
        )
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.HELD
        with pytest.raises(credits.CreditError):
            credits.charge(rec.id, actual_credits=11)

    def test_release_returns_full_hold(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=10, approved=True
        )
        rec = credits.get(out["record"].id)
        assert rec is not None
        credits.release(rec.id)
        released = credits.get(rec.id)
        assert released is not None
        assert released.state == credits.RELEASED
        assert credits.held_total("u1") == 0


class TestInvariantReaper:
    """Invariant 4: held rows past CLIPGRID_MCP_HOLD_TTL_S are released by the reaper."""

    def test_reaper_releases_expired_hold(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=10, max_credits=10, approved=True
        )
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.HELD

        credits.reap_expired(now=time.time() + 2)
        reaped = credits.get(out["record"].id)
        assert reaped is not None
        assert reaped.state == credits.RELEASED
        assert credits.held_total("u1") == 0
        assert any(e["action"] == "credit_reaped" for e in credits.audit_log())


class TestInvariantOneCodePath:
    """Invariant 5: quote and execution share one code path."""

    def test_run_quote_uses_same_path(self) -> None:
        free = credits.run_quote("u1", "jobs.list", 0, 5)
        assert free["performed"] is False

        worked = credits.run_quote(
            "u1",
            "jobs.submit",
            estimated_credits=7,
            max_credits=7,
            approved=True,
            work=lambda: {"job_id": "j1"},
        )
        assert worked["performed"] is True
        assert worked["result"] == {"job_id": "j1"}
        rec = credits.get(worked["record"].id)
        assert rec is not None
        assert rec.state == credits.CHARGED


class TestInvariantApproval:
    """Invariant 6: every write needs approval; unapproved call -> approval_required, zero state change."""

    def test_unapproved_write_returns_approval_required(self) -> None:
        out = credits.run_quote(
            "u1", "jobs.submit", estimated_credits=4, max_credits=4, approved=False
        )
        assert out["state"] == credits.QUOTED
        assert out["approval_required"] is True
        rec = credits.get(out["record"].id)
        assert rec is not None
        assert rec.state == credits.QUOTED
        assert credits.held_total("u1") == 0

    def test_read_tool_no_approval(self) -> None:
        out = credits.run_quote("u1", "jobs.list", estimated_credits=0, max_credits=0)
        assert out["performed"] is False
        assert not out.get("approval_required")

    def test_approval_required_raises_if_not_granted(self) -> None:
        with pytest.raises(approval.ApprovalError):
            approval.require_approval(
                "jobs.submit", write=True, granted=False, effect="submit a job"
            )

    def test_approval_granted_passes(self) -> None:
        res = approval.require_approval(
            "jobs.submit", write=True, granted=True, effect="submit a job"
        )
        assert res.granted is True
