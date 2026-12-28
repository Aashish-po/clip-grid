"""Visual area operations: aspect, LUT, grade, transitions."""

from __future__ import annotations

from typing import Any

from app.edit.timeline import EffectsLayer, Timeline, _lid

from .base import Operation

_ASPECTS = ("9:16", "1:1", "4:5", "16:9")
_TRANSITIONS = ("cut", "flash", "dip", "zoom")


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


def _fx(timeline: Timeline) -> EffectsLayer:
    fx = timeline.layers.fx
    if fx is None:
        return EffectsLayer(id=_lid("fx", timeline.timeline_id))
    return fx


def _with_fx(timeline: Timeline, fx: EffectsLayer) -> Timeline:
    return timeline.evolve(
        layers={
            "fx": {
                "id": fx.id,
                "lut": fx.lut,
                "brightness": fx.brightness,
                "contrast": fx.contrast,
                "saturation": fx.saturation,
                "transitions": list(fx.transitions),
                "speed": fx.speed,
            }
        }
    )


class SetAspect(Operation):
    name = "set_aspect"
    area = "visual"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"aspect"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if args.get("aspect") not in _ASPECTS:
            return False, "RANGE", f"aspect must be one of {', '.join(_ASPECTS)}"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        return timeline.evolve(aspect=args["aspect"])

    def _describe_aux(self) -> str:
        return "Set output aspect ratio: 9:16, 1:1, 4:5 or 16:9."


class SetLut(Operation):
    name = "set_lut"
    area = "visual"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"id"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        lut = args.get("id")
        if lut is not None and not isinstance(lut, str):
            return False, "RANGE", "id must be a string or null"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        return _with_fx(
            timeline, _fx(timeline).model_copy(update={"lut": args.get("id") or None})
        )

    def _describe_aux(self) -> str:
        return "Set the colour LUT by id, or null to remove it."


class SetGrade(Operation):
    name = "set_grade"
    area = "visual"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"brightness", "contrast", "saturation"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if "brightness" in args and not _valid_float_range(
            args["brightness"], -0.3, 0.3
        ):
            return False, "RANGE", "brightness must be -0.3..0.3"
        if "contrast" in args and not _valid_float_range(args["contrast"], 0.5, 1.5):
            return False, "RANGE", "contrast must be 0.5..1.5"
        if "saturation" in args and not _valid_float_range(
            args["saturation"], 0.0, 2.0
        ):
            return False, "RANGE", "saturation must be 0..2"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        fx = _fx(timeline)
        update: dict[str, Any] = {
            k: float(args[k])
            for k in ("brightness", "contrast", "saturation")
            if k in args
        }
        return _with_fx(timeline, fx.model_copy(update=update))

    def _describe_aux(self) -> str:
        return "Set colour grade: brightness -0.3..0.3, contrast 0.5..1.5, saturation 0..2."


class AddTransition(Operation):
    name = "add_transition"
    area = "visual"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"kind", "t"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if args.get("kind") not in _TRANSITIONS:
            return False, "RANGE", f"kind must be one of {', '.join(_TRANSITIONS)}"
        if not _valid_float_range(args.get("t"), 0.0, 10_800.0):
            return False, "RANGE", "t must be in 0..10800"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        fx = _fx(timeline)
        transitions = list(fx.transitions)
        transitions.append(f"{args['kind']}@{float(args['t']):g}")
        return _with_fx(timeline, fx.model_copy(update={"transitions": transitions}))

    def _describe_aux(self) -> str:
        return 'Add a transition at time t: "cut", "flash", "dip" or "zoom".'
