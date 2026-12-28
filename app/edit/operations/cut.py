"""Cut area operations: trim, silence removal, speed."""

from __future__ import annotations

from typing import Any

from .base import Operation

# Validation helpers ----------------------------------------------------------


def _valid_int_range(value: Any, lo: int, hi: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


def _get_meta(timeline: Any, key: str) -> Any:
    return dict(timeline.meta).get(key, {})


def _set_meta(timeline: Any, key: str, value: Any) -> Any:
    meta = dict(timeline.meta)
    meta[key] = value
    return timeline.evolve(meta=meta)


class SetTrim(Operation):
    name = "set_trim"
    area = "cut"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        if set(args) - {"start", "end"}:
            extra = sorted(set(args) - {"start", "end"})
            return False, "UNKNOWN_FIELD", f"unknown field(s): {extra}"
        if "start" not in args or "end" not in args:
            return False, "REQUIRED", "start and end are required"
        start, end = args["start"], args["end"]
        if not _valid_float_range(start, 0.0, 10_800.0):
            return False, "RANGE", f"start must be in 0..10800 (got {start!r})"
        if not _valid_float_range(end, 0.0, 10_800.0):
            return False, "RANGE", f"end must be in 0..10800 (got {end!r})"
        if end <= start:
            return False, "RANGE", "end must be after start"
        if not 3 <= end - start <= 180:
            return False, "RANGE", f"clip length {end - start} must be 3..180 seconds"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cut = timeline.layers.cut
        return timeline.evolve(
            layers={
                "cut": {
                    "id": cut.id,
                    "start": float(args["start"]),
                    "end": float(args["end"]),
                    "keep": list(cut.keep),
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Set clip trim [start, end] in seconds; 3 ≤ end−start ≤ 180."


class RemoveSilence(Operation):
    name = "remove_silence"
    area = "cut"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"min_gap_s", "pad_s"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        gap = args.get("min_gap_s", 0.6)
        pad = args.get("pad_s", 0.08)
        if not _valid_float_range(gap, 0.2, 2.0):
            return False, "RANGE", "min_gap_s must be 0.2..2.0"
        if not _valid_float_range(pad, 0.0, 0.3):
            return False, "RANGE", "pad_s must be 0..0.3"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cut = timeline.layers.cut
        gaps = sorted(tuple(g) for g in cut.keep)
        return timeline.evolve(
            layers={
                "cut": {
                    "id": cut.id,
                    "start": float(cut.start),
                    "end": float(cut.end),
                    "keep": gaps,
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Remove silence inside the clip (min_gap_s default 0.6 s, pad_s default 0.08 s)."


class SetSpeed(Operation):
    name = "set_speed"
    area = "cut"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"rate", "at", "span"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        rate = args.get("rate")
        if rate is None:
            return False, "REQUIRED", "rate is required"
        if not _valid_float_range(rate, 0.25, 4.0):
            return False, "RANGE", "rate must be 0.25..4.0"
        at = args.get("at")
        if at is not None and not _valid_float_range(at, 0.0, 10_800.0):
            return False, "RANGE", "at must be in 0..10800"
        span = args.get("span")
        if span is not None and not _valid_float_range(span, 0.2, 60.0):
            return False, "RANGE", "span must be 0.2..60"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cut = timeline.layers.cut
        speed = _get_meta(timeline, "speed")
        speed[cut.id] = {
            "rate": float(args["rate"]),
            "at": args.get("at"),
            "span": args.get("span"),
        }
        return _set_meta(timeline, "speed", speed)

    def _describe_aux(self) -> str:
        return "Set playback rate 0.25–4.0, optionally over at..span seconds."
