"""Text area operations: hook, title, hashtags, overlays."""

from __future__ import annotations

from typing import Any

from app.edit.timeline import TextLayer, _lid

from .base import Operation


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


def _existing(timeline: Any, role: str) -> Any | None:
    return next((t for t in timeline.layers.txt if t.role == role), None)


def _replace_or_append(txt: list[Any], layer: Any) -> list[Any]:
    for i, t in enumerate(txt):
        if t.id == layer.id and t.role == layer.role:
            txt[i] = layer
            return txt
    txt.append(layer)
    return txt


class SetHook(Operation):
    name = "set_hook"
    area = "text"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"text"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        text = args.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 60:
            return False, "RANGE", "text must be 1–60 chars"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        txt = list(timeline.layers.txt)
        hook_id = next((t.id for t in txt if t.role == "hook"), None)
        if hook_id:
            txt = [
                t.model_copy(update={"text": str(args["text"])[:60]})
                if t.id == hook_id
                else t
                for t in txt
            ]
        else:
            txt.append(
                TextLayer(
                    id=_lid(
                        "txt",
                        f"{timeline.timeline_id}:{timeline.digest()[:8]}:{len(txt)}",
                    ),
                    text=str(args["text"])[:60],
                    role="hook",
                    y=12.0,
                )
            )
        return timeline.evolve(layers={"txt": txt})

    def _describe_aux(self) -> str:
        return "Set the hook line (1–60 chars)."


class SetTitle(Operation):
    name = "set_title"
    area = "text"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"text"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        text = args.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 100:
            return False, "RANGE", "text must be 1–100 chars"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        txt = list(timeline.layers.txt)
        title_id = next((t.id for t in txt if t.role == "title"), None)
        if title_id:
            txt = [
                t.model_copy(update={"text": str(args["text"])[:100]})
                if t.id == title_id
                else t
                for t in txt
            ]
        else:
            txt.append(
                TextLayer(
                    id=_lid(
                        "txt",
                        f"{timeline.timeline_id}:{timeline.digest()[:8]}:{len(txt)}",
                    ),
                    text=str(args["text"])[:100],
                    role="title",
                    y=6.0,
                )
            )
        return timeline.evolve(layers={"txt": txt})

    def _describe_aux(self) -> str:
        return "Set the title line (1–100 chars)."


class SetHashtags(Operation):
    name = "set_hashtags"
    area = "text"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"tags"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        tags = args.get("tags")
        if not isinstance(tags, list) or len(tags) > 8:
            return False, "RANGE", "tags must be a list of 0–8 items"
        for tag in tags:
            if not isinstance(tag, str) or len(tag.lstrip("#")) > 30:
                return False, "RANGE", "each tag must be ≤ 30 chars"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cleaned = [str(t).lstrip("#")[:30] for t in args["tags"]][:8]
        return timeline.evolve(hashtags=cleaned)

    def _describe_aux(self) -> str:
        return "Set hashtags: 0–8 tags, each ≤ 30 chars (leading '#' stripped)."


class AddText(Operation):
    name = "add_text"
    area = "text"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"text", "t0", "t1", "y", "role"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        text = args.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 80:
            return False, "RANGE", "text must be 1–80 chars"
        if not _valid_float_range(args.get("t0", 0.0), 0.0, 10_800.0):
            return False, "RANGE", "t0 must be in 0..10800"
        if not _valid_float_range(args.get("t1", 0.0), 0.0, 10_800.0):
            return False, "RANGE", "t1 must be in 0..10800"
        if not _valid_float_range(args.get("y", 50.0), 0.0, 100.0):
            return False, "RANGE", "y must be 0..100"
        if args.get("role") not in ("hook", "title", "cta"):
            return False, "RANGE", 'role must be one of "hook", "title", "cta"'
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        txt = list(timeline.layers.txt)
        txt.append(
            TextLayer(
                id=_lid(
                    "txt", f"{timeline.timeline_id}:{timeline.digest()[:8]}:{len(txt)}"
                ),
                text=str(args["text"])[:80],
                role=args["role"],
                y=float(args.get("y", 50.0)),
            )
        )
        return timeline.evolve(layers={"txt": txt})

    def _describe_aux(self) -> str:
        return "Add a text overlay: text 1–80 chars, shown during [t0, t1] at y (0–100%), role hook/title/cta."
