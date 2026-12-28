"""Deterministic dry run  and the ChangeCard.

Pure: no ffmpeg, no disk, no ctx.bump(). Applies the whole op list in memory and
returns the resulting timeline, per-op results, a deterministic diff card, a
base-invalidation flag and a cost estimate.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.edit import registry
from app.edit.operations.base import AppliedOp
from app.edit.timeline import Timeline


class Change(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    area: str
    layer_id: str | None = None
    before: Any = None
    after: Any = None
    human: str = ""


class ChangeCard(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    summary: str
    changes: list[Change] = []
    rejected: list[AppliedOp] = []
    base_invalidated: bool = False
    est_seconds: float = 0.0


@dataclass(frozen=True)
class DryResult:
    ok: bool
    timeline: Timeline
    applied: list[AppliedOp]
    card: ChangeCard
    base_invalidated: bool
    est_seconds: float
    elapsed_ms: float = 0.0
    error: str | None = None


def _diff(before: Timeline, after: Timeline, applied: list[AppliedOp]) -> list[Change]:
    changes: list[Change] = []
    if before.aspect != after.aspect:
        changes.append(
            Change(
                area="visual",
                before=before.aspect,
                after=after.aspect,
                human=f"aspect {before.aspect} → {after.aspect}",
            )
        )
    if before.hashtags != after.hashtags:
        changes.append(
            Change(
                area="text",
                before=before.hashtags,
                after=after.hashtags,
                human="hashtags updated",
            )
        )
    bc, ac = before.layers.cut, after.layers.cut
    if (bc.start, bc.end) != (ac.start, ac.end):
        changes.append(
            Change(
                area="cut",
                layer_id=ac.id,
                before=[bc.start, bc.end],
                after=[ac.start, ac.end],
                human=f"trim {ac.start:.2f}–{ac.end:.2f}s",
            )
        )
    if before.layers.cap != after.layers.cap:
        changes.append(Change(area="captions", human="captions changed"))
    if before.layers.cam != after.layers.cam:
        changes.append(Change(area="camera", human="camera changed"))
    if before.layers.txt != after.layers.txt:
        changes.append(Change(area="text", human="text overlays changed"))
    if before.layers.aud != after.layers.aud:
        changes.append(Change(area="audio", human="audio changed"))
    if before.layers.fx != after.layers.fx:
        changes.append(Change(area="visual", human="colour/effects changed"))
    return changes


def _summary(applied: list[AppliedOp], changes: list[Change]) -> str:
    ok_names = [a.op for a in applied if a.ok]
    if not ok_names:
        return "No changes."
    if len(changes) == 1:
        return f"{len(ok_names)} op(s): {changes[0].human}"
    return f"{len(ok_names)} op(s) across {len({c.area for c in changes})} area(s)"


def dry_run(timeline: Timeline, ops: list[dict[str, Any]]) -> DryResult:
    start = time.perf_counter()
    new_timeline, applied = registry.apply_ops(timeline, ops)

    rejected = [a for a in applied if not a.ok]
    base_invalidated = any(registry.base_invalidates(a.op) for a in applied if a.ok)
    est = sum(registry.est_seconds(a.op) for a in applied if a.ok)

    error: str | None = None
    ok = True
    # Always re-validate the result: a corrupt document never commits.
    try:
        new_timeline = Timeline.model_validate(new_timeline.model_dump())
    except Exception as exc:  # noqa: BLE001 - surface any validation failure
        ok = False
        error = str(exc)
    changes = _diff(timeline, new_timeline, applied)
    card = ChangeCard(
        summary=_summary(applied, changes),
        changes=changes,
        rejected=rejected,
        base_invalidated=base_invalidated,
        est_seconds=est,
    )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return DryResult(
        ok=ok,
        timeline=new_timeline,
        applied=applied,
        card=card,
        base_invalidated=base_invalidated,
        est_seconds=est,
        elapsed_ms=elapsed_ms,
        error=error,
    )


__all__ = ["Change", "ChangeCard", "DryResult", "dry_run"]
