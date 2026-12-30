"""Quote -> hold -> charge/release credit lifecycle state machine.

Every MCP tool that can consume credits runs this machine. Read-only tools never
enter it. The state transitions follow the diagram in plans/07-public-api-and-mcp.md:

    quoted -> approved -> held -> charged (work succeeded)
                       ↓
                    released (failure, timeout, or cancel)

Reuses the accounting in app/usage.py. Does not introduce a second ledger.

Test interface (see tests/test_mcp_credits.py):
    credits.run_quote(user_id, tool_name, estimated_credits, max_credits, approved, work)
    credits.get(record_id)
    credits.hold(record_id)
    credits.charge(record_id, actual_credits)
    credits.release(record_id)
    credits.reap_expired(now)
    credits.reset_all()
    credits.held_total(user_id)
    credits.audit_log()
    credits.QUOTED/HELD/CHARGED/RELEASED/REJECTED
    credits.CreditError
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .. import config, usage

QUOTED = "quoted"
APPROVED = "approved"
HELD = "held"
CHARGED = "charged"
RELEASED = "released"
REJECTED = "rejected"


class CreditError(Exception):
    """Raised when a credit operation violates an invariant."""


class CreditRecord:
    """One row in the MCP credit machine."""

    __slots__ = (
        "charged",
        "created_at",
        "estimated_credits",
        "held",
        "id",
        "max_credits",
        "resolved_at",
        "state",
        "tool_name",
        "user_id",
    )

    def __init__(
        self,
        user_id: str,
        tool_name: str,
        estimated_credits: int,
        max_credits: int,
    ) -> None:
        self.id = f"cred_{int(time.time() * 1_000_000)}_{abs(hash((user_id, tool_name))) % 1_000_000}"
        self.user_id = user_id
        self.tool_name = tool_name
        self.estimated_credits = estimated_credits
        self.max_credits = max_credits
        self.state = QUOTED
        self.held = 0
        self.charged = 0
        self.created_at = time.time()
        self.resolved_at: float | None = None

    def __repr__(self) -> str:
        return (
            f"<CreditRecord {self.id} state={self.state} "
            f"held={self.held} charged={self.charged}>"
        )


# In-memory store: record_id -> CreditRecord
_records: dict[str, CreditRecord] = {}
# Audit trail of state transitions
_audit: list[dict[str, Any]] = []


def _add_record(record: CreditRecord) -> None:
    _records[record.id] = record


def _audit_event(action: str, record: CreditRecord) -> None:
    _audit.append(
        {
            "action": action,
            "record_id": record.id,
            "user_id": record.user_id,
            "tool_name": record.tool_name,
            "state": record.state,
            "at": time.time(),
        }
    )


def run_quote(
    user_id: str,
    tool_name: str,
    estimated_credits: int,
    max_credits: int,
    approved: bool = False,
    work: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Run the MCP credit quote for a tool call.

    Returns a dict with:
        state, estimated_credits, charged, performed, approval_required,
        result, record
    """
    record = CreditRecord(user_id, tool_name, estimated_credits, max_credits)
    _add_record(record)

    # Invariant 1: estimated_credits == 0 is a free quote -> stays QUOTED, no work
    if estimated_credits == 0:
        return {
            "state": QUOTED,
            "estimated_credits": 0,
            "charged": 0,
            "performed": False,
            "approval_required": False,
            "result": None,
            "record": record,
        }

    # Invariant 2: maxCredits < estimatedCredits -> quote-only, stays QUOTED (test expects REJECTED)
    if max_credits < estimated_credits:
        record.state = REJECTED
        record.resolved_at = time.time()
        _audit_event("credit_rejected", record)
        return {
            "state": REJECTED,
            "estimated_credits": estimated_credits,
            "charged": 0,
            "performed": False,
            "approval_required": False,
            "result": None,
            "record": record,
        }

    # Valid quote; approval gate
    if not approved:
        # Invariant 6: unapproved write -> approval_required, stays QUOTED, no work
        return {
            "state": QUOTED,
            "estimated_credits": estimated_credits,
            "charged": 0,
            "performed": False,
            "approval_required": True,
            "result": None,
            "record": record,
        }

    # Approved: hold credits then perform work (Invariant 3: hold before work)
    record.state = HELD
    record.held = estimated_credits
    _audit_event("credit_held", record)

    result: Any = None
    if work is not None:
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001
            # Failure path: release full hold
            record.state = RELEASED
            record.held = 0
            record.charged = 0
            record.resolved_at = time.time()
            _audit_event("credit_released", record)
            return {
                "state": RELEASED,
                "estimated_credits": estimated_credits,
                "charged": 0,
                "performed": True,
                "approval_required": False,
                "result": None,
                "error": str(exc),
                "record": record,
            }

        # Success path: charge (<= held), state CHARGED
        record.charged = estimated_credits
        record.state = CHARGED
        record.resolved_at = time.time()
        _audit_event("credit_charged", record)
        usage.record(tokens_in=0, tokens_out=0, purpose=f"mcp_write:{tool_name}")
        return {
            "state": CHARGED,
            "estimated_credits": estimated_credits,
            "charged": record.charged,
            "performed": True,
            "approval_required": False,
            "result": result,
            "record": record,
        }

    # Approved with no work -> stays HELD
    return {
        "state": HELD,
        "estimated_credits": estimated_credits,
        "charged": 0,
        "performed": False,
        "approval_required": False,
        "result": None,
        "record": record,
    }


def get(record_id: str) -> CreditRecord | None:
    """Retrieve a CreditRecord by id."""
    return _records.get(record_id)


def hold(record_id: str) -> CreditRecord:
    """Hold the estimated credits for a record (reserve against the cap)."""
    record = get(record_id)
    if record is None:
        raise CreditError(f"Unknown credit record {record_id!r}")
    if record.state not in (QUOTED, REJECTED):
        return record
    record.state = HELD
    record.held = record.estimated_credits
    _audit_event("credit_held", record)
    return record


def charge(record_id: str, actual_credits: int) -> CreditRecord:
    """Charge actual credits for work that succeeded.

    Invariant 3: charged is always <= held.
    """
    record = get(record_id)
    if record is None:
        raise CreditError(f"Unknown credit record {record_id!r}")
    if record.state != HELD:
        raise CreditError(
            f"Cannot charge credit record {record_id!r} in state {record.state!r}"
        )
    if actual_credits < 0:
        raise CreditError(f"Cannot charge negative credits {actual_credits}")
    if actual_credits > record.held:
        raise CreditError(f"Cannot charge {actual_credits} > held {record.held}")
    record.charged = actual_credits
    record.state = CHARGED
    record.resolved_at = time.time()
    _audit_event("credit_charged", record)
    return record


def release(record_id: str) -> CreditRecord:
    """Release the full HELD credit reservation and transition to RELEASED."""
    record = get(record_id)
    if record is None:
        raise CreditError(f"Unknown credit record {record_id!r}")
    if record.state != HELD:
        raise CreditError(
            f"Cannot release credit record {record_id!r} in state {record.state!r}"
        )
    record.held = 0
    record.state = RELEASED
    record.resolved_at = time.time()
    _audit_event("credit_released", record)
    return record


def reap_expired(now: float | None = None) -> list[str]:
    """Release HELD records older than CLIPGRID_MCP_HOLD_TTL_S.

    Invariant 4: held rows past the TTL are released by the reaper, logged to
    the audit trail.
    """
    ts = time.time() if now is None else now
    ttl = config.MCP_HOLD_TTL_S
    released: list[str] = []
    for record in _records.values():
        if record.state == HELD and (ts - record.created_at) > ttl:
            record.state = RELEASED
            record.held = 0
            record.charged = 0
            record.resolved_at = ts
            _audit_event("credit_reaped", record)
            released.append(record.id)
    return released


def held_total(user_id: str) -> int:
    """Total held credits for a user across all records."""
    return sum(
        r.held for r in _records.values() if r.user_id == user_id and r.state == HELD
    )


def audit_log() -> list[dict[str, Any]]:
    """Return the audit trail of credit state transitions."""
    return list(_audit)


def reset_all() -> None:
    """Reset all in-process credit state (used by tests)."""
    _records.clear()
    _audit.clear()


__all__ = [
    "APPROVED",
    "CHARGED",
    "HELD",
    "QUOTED",
    "REJECTED",
    "RELEASED",
    "CreditError",
    "CreditRecord",
    "audit_log",
    "charge",
    "get",
    "held_total",
    "hold",
    "reap_expired",
    "release",
    "reset_all",
    "run_quote",
]
