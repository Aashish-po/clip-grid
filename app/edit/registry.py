"""Establish the operation vocabulary. Lookup, prose catalogue, safe application.

Validation is plain Python per operation (see `operations/base.py`): it returns
precise error codes and messages the repair round can feed back to the model,
which a 26-way discriminated pydantic union would not.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.edit.operations import ALL_OPERATIONS
from app.edit.operations.base import AppliedOp, Operation

_OPS: dict[str, Operation] = {cls().name: cls() for cls in ALL_OPERATIONS}
_AREAS = ("cut", "camera", "captions", "text", "audio", "visual", "structure")

# Bump-shaped hash over the vocabulary: cache keys and prompt hashes change with it.
OPS_VERSION = hashlib.sha256(
    "\n".join(f"{o.name}|{o.describe()}" for o in _OPS.values()).encode("utf-8")
).hexdigest()[:16]


def get(name: str) -> Operation | None:
    return _OPS.get(name)


def all() -> list[Operation]:
    return [_OPS[cls().name] for cls in ALL_OPERATIONS]


def names() -> list[str]:
    return [cls().name for cls in ALL_OPERATIONS]


def is_destructive(name: str) -> bool:
    op = _OPS.get(name)
    return bool(op and op.destructive)


def catalogue() -> str:
    """Prose listing of every operation, generated from describe(). Never hand-written."""
    out: list[str] = []
    for area in _AREAS:
        ops = [o for o in _OPS.values() if o.area == area]
        if not ops:
            continue
        out.append(f"{area.upper()}:")
        out.extend(f"  - {o.describe()}" for o in ops)
    return "\n".join(out)


def _intent_allows(op: Operation, user_message: str) -> tuple[bool, str | None]:
    """Destructive ops need explicit intent from the user's own message."""
    if not op.destructive:
        return True, None
    try:
        from app.edit.intents import intent_ok

        return (
            (True, None)
            if intent_ok(op.name, user_message)
            else (False, "INTENT_REQUIRED")
        )
    except ImportError:
        return False, "INTENT_REQUIRED"


#  which ops invalidate the base render (the cut/camera pass from 05 §4.6),
# and the per-area cost table for est_seconds. Values derive from the plan's
# stage-latency table; they are estimates, not measurements.
_BASE_INVALIDATING = frozenset(
    (
        "set_trim",
        "remove_silence",
        "set_speed",
        "set_frame_mode",
        "set_zoom",
        "recentre_at",
        "set_aspect",
        "restore_version",
    )
)
_EST_SECONDS = {
    "cut": 3.0,
    "camera": 3.0,
    "captions": 1.0,
    "text": 1.0,
    "audio": 2.0,
    "visual": 2.0,
    "structure": 0.5,
}


def base_invalidates(name: str) -> bool:
    return name in _BASE_INVALIDATING


def est_seconds(name: str) -> float:
    op = _OPS.get(name)
    return _EST_SECONDS.get(op.area, 1.0) if op else 0.0


def apply_ops(
    timeline: Any, ops: list[dict[str, Any]], *, user_message: str = ""
) -> tuple[Any, list[AppliedOp]]:
    """Apply a list of {"op": ..., "args": ...} in order.

    Partial application: a failing op is recorded and the rest still run.
    The timeline is chained only through successful ops, so a corrupt document
    can never be produced (every step goes through Timeline validation).
    """
    applied: list[AppliedOp] = []
    current = timeline
    for item in ops:
        if not isinstance(item, dict):
            applied.append(
                AppliedOp(
                    op="",
                    args={},
                    ok=False,
                    code="BAD_OP",
                    message="op must be an object",
                )
            )
            continue
        name = item.get("op")
        args = item.get("args") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            applied.append(
                AppliedOp(
                    op=str(name or ""),
                    args={},
                    ok=False,
                    code="BAD_OP",
                    message="op needs a string name and an object args",
                )
            )
            continue
        op = _OPS.get(name)
        if op is None:
            applied.append(
                AppliedOp(
                    op=name,
                    args=args,
                    ok=False,
                    code="UNKNOWN_OP",
                    message=f"unknown operation {name!r}",
                )
            )
            continue
        allowed, code = _intent_allows(op, user_message)
        if not allowed:
            applied.append(
                AppliedOp(
                    op=name,
                    args=args,
                    ok=False,
                    code=code,
                    message="this needs you to ask for it in your own message",
                )
            )
            continue
        result, current = op.apply_check(current, args)
        applied.append(result)
    return current, applied
