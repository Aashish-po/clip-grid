"""Multi-channel quorum arbitration (UN-07).

Each judge sees one channel only: the transcript judge gets the model's pick, the
audio judge gets AudioEvents, the visual judge gets the review verdict. The arbiter is a
pure function; a channel that raised or timed out is ABSENT (available=False), never a "no",
because an outage must not silently become a rejection.

Default CLIPGRID_QUORUM=1 reproduces today's behaviour: any single yes is enough.
With fewer available channels than CLIPGRID_QUORUM_MIN_CHANNELS the arbiter does not vote:
promoted=True, degraded=True and the existing pipeline decision stands.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

CHANNELS = ("transcript", "audio", "visual")


def arbitrate(
    verdicts: Sequence[Mapping[str, Any]], q: int | str, min_channels: int
) -> dict[str, Any]:
    """{promoted, yes, of, required, degraded, verdicts}. `q` is an int or "transcript+1"."""
    available = [v for v in verdicts if v.get("available", True)]
    yes_channels = [v.get("channel") for v in available if bool(v.get("pass"))]
    of = len(available)
    degraded = of < int(min_channels)
    if degraded:
        required, promoted = 0, True
    elif str(q).strip().lower() == "transcript+1":
        required = 2
        promoted = "transcript" in yes_channels and len(yes_channels) >= 2
    else:
        required = min(max(1, int(q)), of)
        promoted = len(yes_channels) >= required
    return {
        "promoted": promoted,
        "yes": len(yes_channels),
        "of": of,
        "required": required,
        "degraded": degraded,
        "verdicts": [dict(v) for v in verdicts],
    }


def judge_transcript(picked: bool, confidence: float = 1.0) -> dict[str, Any]:
    """The transcript channel: the model picked the moment (or the local scorer did)."""
    return {
        "channel": "transcript",
        "available": True,
        "pass": bool(picked),
        "confidence": max(0.0, min(1.0, float(confidence))),
        "reason": "picked by the model" if picked else "not picked",
        "cost_tokens": 0,
    }


def judge_audio(
    events: Mapping[str, Any] | None, start: float, end: float
) -> dict[str, Any]:
    """The audio channel: a pass when a target class is >= 0.35 for >= 2 s inside [start, end)."""
    if not events:
        return {
            "channel": "audio",
            "available": False,
            "pass": False,
            "confidence": 0.0,
            "reason": "no audio events",
            "cost_tokens": 0,
        }
    hits: list[str] = []
    for row in events.get("per_second") or []:
        t = float(row.get("t", -1))
        if not (start <= t < end):
            continue
        for name, value in (row.get("scores") or {}).items():
            if name != "music" and float(value) >= 0.35:
                hits.append(name)
    counts = {name: hits.count(name) for name in set(hits)}
    held = sorted(name for name, c in counts.items() if c >= 2)
    return {
        "channel": "audio",
        "available": True,
        "pass": bool(held),
        "confidence": 1.0 if held else 0.0,
        "reason": "event: " + ", ".join(held) if held else "no target event held 2 s",
        "cost_tokens": 0,
    }


def judge_visual(review: Mapping[str, Any] | None) -> dict[str, Any]:
    """The visual channel: both review passes approved and the coverage floor held."""
    if not review:
        return {
            "channel": "visual",
            "available": False,
            "pass": False,
            "confidence": 0.0,
            "reason": "no review",
            "cost_tokens": 0,
        }
    ok = bool(review.get("promoted")) and bool(review.get("closed"))
    return {
        "channel": "visual",
        "available": True,
        "pass": ok,
        "confidence": float(review.get("coverage", 0.0)),
        "reason": str(review.get("reason") or ""),
        "cost_tokens": 0,
    }
