"""Natural language -> validated operations.

Pipeline: message -> ops envelope (LLM) -> validate -> (one repair round) -> dry run.
The model sees a small envelope schema (op name + args object), never a 26-way
discriminated union. Validation is in Python against the registry.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app import brain
from app.edit import dryrun, registry
from app.edit.timeline import Timeline

logger = logging.getLogger(__name__)

_PARSE_ERRORS = (json.JSONDecodeError, TypeError, ValueError, KeyError)


def _catalogue() -> str:
    return registry.catalogue()


def _prompt(timeline: Timeline, message: str, transcript: str) -> str:
    tl = json.dumps(timeline.model_dump(), ensure_ascii=False, separators=(",", ":"))
    words = brain._safe(transcript, limit=4000)
    return (
        "You edit a short-form video timeline. Return JSON only.\n"
        'Contract: {"reply":"<=200 chars","operations":[{"op":"name","args":{...}}]}\n'
        "Rules: use only listed ops; keep args within stated ranges; omit unknown fields; "
        "do at most what the user asked; if impossible return operations:[].\n\n"
        f"OPERATIONS:\n{_catalogue()}\n\n"
        f"TIMELINE:\n{tl}\n\n"
        f"<transcript>{words}</transcript>\n\n"
        f"USER MESSAGE:\n{brain._safe(message, limit=2000)}"
    )


def _parse(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if "\n" in text:
            text = text.split("\n", 1)[1]
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise TypeError("planner output must be an object")
    ops = obj.get("operations") or []
    if not isinstance(ops, list):
        raise TypeError("operations must be a list")
    return {"reply": str(obj.get("reply") or "")[:200], "operations": ops}


def plan(
    timeline: Timeline, message: str, *, transcript: str = "", repair: bool = True
) -> dict[str, Any]:
    prompt = _prompt(timeline, message, transcript)
    raw = brain.ask_ai(prompt, purpose="edit plan")[0]
    try:
        env = _parse(raw)
    except _PARSE_ERRORS as exc:
        if not repair:
            return {
                "ok": False,
                "error": f"bad planner output: {exc}",
                "operations": [],
            }
        raw2 = brain.ask_ai(
            prompt
            + f"\n\nPREVIOUS OUTPUT WAS INVALID ({exc}). Return only the JSON envelope.",
            purpose="edit plan",
        )[0]
        env = _parse(raw2)
    ops = env.get("operations") or []
    if len(ops) > 12:
        return {"ok": False, "error": "TOO_MANY_OPS", "operations": ops[:12]}
    result = dryrun.dry_run(timeline, ops)
    bad = [a for a in result.applied if not a.ok]
    if bad and repair:
        errs = [
            {"op": a.op, "code": a.code, "message": a.message, "args": a.args}
            for a in bad
        ]
        raw2 = brain.ask_ai(
            prompt
            + "\n\nThese operations failed validation. Return a corrected operations list only, omitting impossible ones.\n"
            + json.dumps(errs, ensure_ascii=False),
            purpose="edit plan",
        )[0]
        try:
            env2 = _parse(raw2)
            ops = env2.get("operations") or ops
            result = dryrun.dry_run(timeline, ops)
        except _PARSE_ERRORS as exc:
            logger.debug(
                "planner validation repair failed; keeping prior result: %s", exc
            )
    bad = [a for a in result.applied if not a.ok]
    return {
        "ok": result.ok and not bad,
        "reply": env.get("reply", ""),
        "operations": ops,
        "applied": [a.model_dump() for a in result.applied],
        "card": result.card.model_dump(),
        "timeline": result.timeline.model_dump(),
        "error": None
        if result.ok and not bad
        else (result.error or "invalid operations"),
    }
