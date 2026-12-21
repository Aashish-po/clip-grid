"""Multimodal review gate (UN-06): two passes, and only two approvals promote a clip.

Pass 1 reads the contact sheets tile by tile and runs when a candidate window is found
(so a rejected window never renders). Pass 2 re-samples the clip's two boundaries at a
closer rate on the rendered file, right before the clip is promoted to done. The
frame-coverage floor is absolute: a reviewer that looked at 60% of the frames has not
approved the clip, it has approved the frames it happened to see, so coverage below the
floor can never return a pass.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .. import config

VERSION = 1
CLOSE_FRAMES = 7  # 7 frames at 2 s apart: +/-6 s around a boundary
BATCH_Q = """You are checking frames of a video, in contact sheets of {rows}x{cols} tiles.
Tile {first} is the top-left; tiles read left to right, then top to bottom.
For each tile answer one question: is this a frame worth building a short clip around?
(showing something or someone, not a black frame, not a transition, not a title card.)
Answer with a JSON array, one object per tile, in order:
[{{"index": {first}, "keep": true, "reason": "one short line"}}, ...]
Every tile needs an answer. If you cannot tell, say keep false and why."""

CLOSE_Q = """These frames are {step:g} seconds apart, around the {side} of a clip.
Is the speaker mid-utterance, is the subject on screen, is this a transition or black frame?
Answer with a JSON array, one object per frame, in order:
[{{"index": {first}, "keep": true, "reason": "one short line"}}, ...]
Every frame needs an answer."""


def blank_review() -> dict[str, Any]:
    """The review record before any pass has run."""
    return {
        "version": VERSION,
        "promoted": True,
        "closed": False,
        "coverage": 0.0,
        "reason": "",
        "limitations": [],
    }


def review_clip(
    clip: Path,
    job_dir: Path,
    *,
    duration: float,
    t0: float = 0.0,
    review: Callable[[Path, str], str | None] | None = None,
) -> dict[str, Any]:
    """Run both passes on one clip file (tests and direct callers).

    Returns {"promoted", "closed", "coverage", "reason", "limitations"}. With the flag off
    it promotes everything, which is exactly today's behaviour."""
    out = blank_review()
    if not config.VISION_REVIEW:
        out["reason"] = "Review is off: the clip proceeds un-reviewed."
        out["limitations"].append("review off")
        return out
    batch = pass_one(clip, job_dir, duration=duration, t0=t0, review=review)
    return close_pass(clip, job_dir, batch, t0=t0, duration=duration, review=review)


def pass_one(
    clip: Path,
    job_dir: Path,
    *,
    duration: float,
    t0: float = 0.0,
    review: Callable[[Path, str], str | None] | None = None,
) -> dict[str, Any]:
    """Pass 1: tile-by-tile sheet review plus the hard coverage gate.

    Returns the review record with `closed=False`; the close pass fills it in."""
    out = blank_review()
    if not config.VISION_REVIEW:
        out["reason"] = "Review is off: the clip proceeds un-reviewed."
        out["limitations"].append("review off")
        return out
    from . import frames

    evidence = frames.build(clip, job_dir, duration=duration, t0=t0)
    opened = 0
    kept_any = False
    for sheet in evidence["sheets"]:
        first = int(sheet["index"]) * frames.PER_SHEET
        sheet_path = Path(job_dir) / sheet["path"]
        said = (review or _ask)(
            sheet_path, BATCH_Q.format(rows=frames.ROWS, cols=frames.COLS, first=first)
        )
        verdicts = _parse(said, frames.PER_SHEET, first=first)
        opened += len(verdicts)
        kept_any = kept_any or any(v.get("keep") for v in verdicts.values())
    coverage = opened / evidence["sampled"] if evidence["sampled"] else 0.0
    out["coverage"] = round(coverage, 3)
    evidence["opened"] = opened
    evidence["coverage"] = round(coverage, 3)
    (Path(job_dir) / "frames.json").write_text(
        json.dumps(evidence, indent=1), encoding="utf-8"
    )
    if coverage < config.REVIEW_COVERAGE_MIN:
        # Absolute: whatever the model said, a partial look is not an approval.
        out["reason"] = (
            f"review coverage {coverage:.2f} below {config.REVIEW_COVERAGE_MIN:.2f}"
        )
        out["limitations"].append(out["reason"])
        out["promoted"] = False
        return out
    if not kept_any:
        out["promoted"] = False
        out["reason"] = "the reviewer kept no frame"
        return out
    out.update(
        promoted=True,
        closed=False,
        reason="pass 1 approved; close check pending",
    )
    return out


def close_pass(
    clip: Path,
    job_dir: Path,
    batch: Mapping[str, Any] | None,
    *,
    t0: float = 0.0,
    duration: float = 0.0,
    review: Callable[[Path, str], str | None] | None = None,
) -> dict[str, Any]:
    """Pass 2: re-sample both boundaries of a pass-1 survivor at CLIPGRID_REVIEW_CLOSE_RATE.

    Only two approvals promote: a pass-1 rejection stays rejected, and a failed close
    check turns a pass-1 approval into a rejection with a readable reason."""
    out = dict(batch) if batch else blank_review()
    if not config.VISION_REVIEW:
        return out
    if not out.get("promoted"):
        out["closed"] = False
        return out
    if int(out.get("version", VERSION)) != VERSION:
        out.update(promoted=False, closed=False, reason="review record is outdated")
        return out
    closed = _close(clip, Path(job_dir), t0, duration, review or _ask)
    out.update(closed=True, promoted=closed)
    out["reason"] = (
        "both passes approved" if closed else "the close check on a boundary failed"
    )
    return out


def _close(
    clip: Path,
    job_dir: Path,
    t0: float,
    duration: float,
    review: Callable[[Path, str], str | None],
) -> bool:
    from . import frames

    rate = max(config.REVIEW_CLOSE_RATE, 0.1)
    span = CLOSE_FRAMES / rate
    for side, start in (
        ("start", t0),
        ("end", t0 + max(0.0, duration - span)),
    ):
        work = job_dir / f"close_{side}.jpg"
        cmd = frames.command(clip, work, max(0.0, start), rate)
        # One row of seven cells instead of the 4x5 grid; same chain otherwise.
        chain_at = cmd.index("-vf") + 1
        cmd[chain_at] = re.sub(r"tile=\d+x\d+", f"tile={CLOSE_FRAMES}x1", cmd[chain_at])
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        except (subprocess.SubprocessError, OSError):
            return False
        verdicts = _parse(
            review(work, CLOSE_Q.format(side=side, first=0, step=1 / rate)),
            CLOSE_FRAMES,
        )
        if len(verdicts) < CLOSE_FRAMES or not all(
            v.get("keep") for v in verdicts.values()
        ):
            return False
        work.unlink(missing_ok=True)
    return True


def _ask(image: Path, question: str) -> str | None:
    """One picture to the AI: the answer as text. Counts its tokens as review cost."""
    from .. import ai, usage

    try:
        text, sent, wrote = ai.see(question, image.read_bytes(), timeout=120)
    except Exception:  # noqa: BLE001 - a failed look leaves the tiles unopened, never a pass
        return None
    if sent or wrote:
        usage.record(sent, wrote, "review")
    return text


def fire_review(
    clip: Path,
    job_dir: Path,
    *,
    duration: float,
    t0: float = 0.0,
) -> dict[str, Any]:
    """Both passes using the real AI reviewer (the pipeline's entry point)."""
    return review_clip(clip, job_dir, duration=duration, t0=t0, review=_ask)


def _parse(
    said: str | None, expected: int, first: int = 0
) -> dict[int, dict[str, Any]]:
    """Tile index -> verdict. Anything unparseable or out of range is treated as unopened.

    `first` is the tile index of the first cell in this image, so a sheet's local indices
    map to the global frame index; indices outside [first, first+expected) are ignored."""
    if not said:
        return {}
    m = re.search(r"\[.*\]", said, re.DOTALL)
    if not m:
        return {}
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(items, list):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        try:
            i = int(item.get("index", -1))
        except (TypeError, ValueError):
            continue
        if first <= i < first + expected and i not in out:
            out[i] = {
                "keep": bool(item.get("keep")),
                "reason": str(item.get("reason", ""))[:120],
            }
    return out
