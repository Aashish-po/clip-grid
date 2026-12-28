"""Orchestration: apply ops or a message, commit a version, undo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.edit import dryrun, store
from app.edit.store import SRC_KINDS, SourceKind
from app.edit.timeline import Timeline, from_clip, to_render_spec

# Services the server wires in.
_jobs_mod: Any = None


def _parse_source(raw: str) -> SourceKind:
    if raw in SRC_KINDS:
        return raw  # type: ignore[return-value]
    raise ValueError(f"invalid version source: {raw!r}")


def _jobs() -> Any:
    global _jobs_mod
    if _jobs_mod is None:
        from app import jobs as _j

        _jobs_mod = _j
    return _jobs_mod


def clip_dir(job: dict[str, Any], clip_id: str) -> Path:
    return Path(job["dir"]) / "clips" / clip_id


def timeline_for(job: dict[str, Any], clip: dict[str, Any]) -> Timeline:
    d = clip_dir(job, str(clip["id"]))
    v = store.current(d)
    if v is not None:
        return v.timeline
    return from_clip(clip)


def commit(
    job: dict[str, Any],
    clip: dict[str, Any],
    timeline: Timeline,
    applied: list[Any],
    *,
    source: str = "user",
    render: store.RenderRef | None = None,
) -> store.Version:
    d = clip_dir(job, str(clip["id"]))
    return store.new_version(
        d, timeline, applied, source=_parse_source(source), render=render
    )


def apply_ops(
    job: dict[str, Any],
    clip: dict[str, Any],
    ops: list[dict[str, Any]],
    *,
    user_message: str = "",
    source: str = "user",
) -> dict[str, Any]:
    before = timeline_for(job, clip)
    result = dryrun.dry_run(before, ops)
    if not result.ok:
        return {
            "ok": False,
            "error": result.error or "invalid timeline",
            "card": result.card.model_dump(),
        }
    version = commit(job, clip, result.timeline, result.applied, source=source)
    # keep the legacy clip dict in sync for the existing renderer/queue
    spec = to_render_spec(result.timeline)
    clip.update(spec)
    clip["version"] = version.version
    return {
        "ok": True,
        "version": version.version,
        "timeline": result.timeline.model_dump(),
        "applied": [a.model_dump() for a in result.applied],
        "card": result.card.model_dump(),
    }


def undo(job: dict[str, Any], clip: dict[str, Any]) -> dict[str, Any]:
    d = clip_dir(job, str(clip["id"]))
    cur = store.current(d)
    if cur is None or cur.parent is None:
        return {"ok": False, "error": "NOTHING_TO_UNDO"}
    target = cur.parent
    try:
        prev = store.read(d, target)
    except KeyError as exc:
        return {"ok": False, "error": str(exc)}
    return _restore(job, clip, prev, source="undo")


def _restore(
    job: dict[str, Any],
    clip: dict[str, Any],
    target: store.Version,
    *,
    source: SourceKind,
) -> dict[str, Any]:
    d = clip_dir(job, str(clip["id"]))
    v = store.new_version(d, target.timeline, [], source=source)
    spec = to_render_spec(target.timeline)
    clip.update(spec)
    clip["version"] = v.version
    return {
        "ok": True,
        "version": v.version,
        "timeline": target.timeline.model_dump(),
        "restored": target.version,
    }


def versions(job: dict[str, Any], clip: dict[str, Any]) -> list[dict[str, Any]]:
    return store.list_versions(clip_dir(job, str(clip["id"])))
