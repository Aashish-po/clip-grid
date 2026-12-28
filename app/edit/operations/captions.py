"""Captions area operations."""

from __future__ import annotations

import re
from typing import Any

from .base import Operation

_HEX_RE = re.compile(r"^[0-9A-F]{6}$")
_MODES = ("word", "phrase", "sentence")


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


class SetCaptionStyle(Operation):
    name = "set_caption_style"
    area = "captions"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"style_id"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        style_id = args.get("style_id")
        if not isinstance(style_id, str) or not style_id:
            return False, "REQUIRED", "style_id is required"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cap = timeline.layers.cap
        if cap is None:
            return timeline
        return timeline.evolve(
            layers={
                "cap": {
                    "id": cap.id,
                    "style_id": str(args["style_id"]),
                    "mode": cap.mode,
                    "enabled": cap.enabled,
                    "offset_s": cap.offset_s,
                    "y": cap.y,
                    "hidden": [tuple(h) for h in cap.hidden],
                    "highlight_words": list(cap.highlight_words),
                    "highlight_colour": cap.highlight_colour,
                }
            }
        )

    def _describe_aux(self) -> str:
        return 'Set caption style id (must exist in the style catalogue — e.g. "bounce", "hype", "clean").'


class SetCaptionMode(Operation):
    name = "set_caption_mode"
    area = "captions"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"mode"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        mode = args.get("mode")
        if mode not in _MODES:
            return False, "RANGE", f"mode must be one of {', '.join(_MODES)}"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cap = timeline.layers.cap
        if cap is None:
            return timeline
        return timeline.evolve(
            layers={
                "cap": {
                    "id": cap.id,
                    "style_id": cap.style_id,
                    "mode": args["mode"],
                    "enabled": cap.enabled,
                    "offset_s": cap.offset_s,
                    "y": cap.y,
                    "hidden": [tuple(h) for h in cap.hidden],
                    "highlight_words": list(cap.highlight_words),
                    "highlight_colour": cap.highlight_colour,
                }
            }
        )

    def _describe_aux(self) -> str:
        return 'Set caption grouping mode: "word", "phrase", or "sentence".'


class SetCaptionPosition(Operation):
    name = "set_caption_position"
    area = "captions"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"y"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        y = args.get("y")
        if not _valid_float_range(y, 0.0, 100.0):
            return False, "RANGE", "y must be 0..100"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cap = timeline.layers.cap
        if cap is None:
            return timeline
        return timeline.evolve(
            layers={
                "cap": {
                    "id": cap.id,
                    "style_id": cap.style_id,
                    "mode": cap.mode,
                    "enabled": cap.enabled,
                    "offset_s": cap.offset_s,
                    "y": float(args["y"]),
                    "hidden": [tuple(h) for h in cap.hidden],
                    "highlight_words": list(cap.highlight_words),
                    "highlight_colour": cap.highlight_colour,
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Set caption vertical position as a percent of frame height 0–100."


class HideCaptionSpan(Operation):
    name = "hide_caption_span"
    area = "captions"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"t0", "t1"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if not _valid_float_range(args.get("t0", 0.0), 0.0, 10_800.0):
            return False, "RANGE", "t0 must be in 0..10800"
        if not _valid_float_range(args.get("t1", 0.0), 0.0, 10_800.0):
            return False, "RANGE", "t1 must be in 0..10800"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cap = timeline.layers.cap
        if cap is None:
            return timeline
        hidden = [tuple(h) for h in cap.hidden]
        hidden.append((float(args["t0"]), float(args["t1"])))
        return timeline.evolve(
            layers={
                "cap": {
                    "id": cap.id,
                    "style_id": cap.style_id,
                    "mode": cap.mode,
                    "enabled": cap.enabled,
                    "offset_s": cap.offset_s,
                    "y": cap.y,
                    "hidden": hidden,
                    "highlight_words": list(cap.highlight_words),
                    "highlight_colour": cap.highlight_colour,
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Hide captions during [t0, t1] seconds."


class HighlightWords(Operation):
    name = "highlight_words"
    area = "captions"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"words", "colour"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        words = args.get("words")
        if not isinstance(words, list) or len(words) > 20:
            return False, "RANGE", "words must be a list of at most 20 items"
        for w in words:
            if not isinstance(w, str) or len(w) > 40:
                return False, "RANGE", "each word must be ≤ 40 chars"
        colour = args.get("colour")
        if colour is not None and (
            not isinstance(colour, str) or not _HEX_RE.match(colour)
        ):
            return (
                False,
                "RANGE",
                "colour must be uppercase 6-hex (e.g. FFFF00) or null",
            )
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cap = timeline.layers.cap
        if cap is None:
            return timeline
        return timeline.evolve(
            layers={
                "cap": {
                    "id": cap.id,
                    "style_id": cap.style_id,
                    "mode": cap.mode,
                    "enabled": cap.enabled,
                    "offset_s": cap.offset_s,
                    "y": cap.y,
                    "hidden": [tuple(h) for h in cap.hidden],
                    "highlight_words": list(dict.fromkeys(args["words"])),
                    "highlight_colour": args.get("colour"),
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Highlight up to 20 words (≤40 chars each) with an optional uppercase 6-hex colour."
