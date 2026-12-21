"""Candidate ordering: sort by score, floor, overlap rejection, stable ties."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

# A candidate is a plain dict with at least start, end and score (seconds, 0-100).
# Any other keys are passed through untouched.
Candidate = dict[str, Any]

DEFAULT_WEIGHTS: dict[str, float] = {
    "acoustic": 1.0,  # loudness term in fuse(); 1.0 = today's numbers exactly
    "llm": 1.0,  # content/chat term in fuse()
    "laughter_bonus": 0.5,  # added by fuse() when laughter is heard
    "floor": 40.0,  # config.CLIP_SCORE_FLOOR; a candidate below it is dropped
}

WEIGHTS_VERSION = 1


def weights(name: str = "default") -> dict[str, float]:
    """A named weight set. Only "default" exists; any other name is a mistake, not a silent fallback.

    CLIPGRID_SCORING_WEIGHTS holds the name. Changing any default needs an
    eval delta and a WEIGHTS_VERSION bump."""
    if name in ("", "default"):
        return dict(DEFAULT_WEIGHTS)
    raise ValueError(
        f"Unknown CLIPGRID_SCORING_WEIGHTS: {name!r} (only 'default' exists)"
    )


def _num(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _overlaps(s: float, e: float, others: Sequence[Mapping[str, Any]]) -> bool:
    return any(
        min(e, float(k["end"])) - max(s, float(k["start"])) > 0.3 * (e - s)
        for k in others
    )


def rank(
    candidates: Sequence[Mapping[str, Any]],
    *,
    weights: Mapping[str, float] | None = None,
    k: int | None = None,
) -> list[Candidate]:
    """Order candidates the way find_clips always has: highest score first, below the
    floor dropped, a candidate overlapping one already kept dropped, ties kept in
    input order (sorted() is stable). ``k`` caps the list; None means no cap, 0 means none.

    Each candidate needs ``start``, ``end`` and ``score``; other keys are kept."""
    w = dict(weights or DEFAULT_WEIGHTS)
    floor = _num(w.get("floor", DEFAULT_WEIGHTS["floor"]))
    if k is not None and k <= 0:
        return []
    out: list[Candidate] = []
    for c in sorted(candidates, key=lambda item: -_num(item.get("score"))):
        if _num(c.get("score")) < floor:
            continue
        s, e = _num(c.get("start")), _num(c.get("end"))
        if _overlaps(s, e, out):
            continue
        out.append({**c, "start": s, "end": e, "score": _num(c.get("score"))})
        if k is not None and len(out) >= k:
            break
    return out
