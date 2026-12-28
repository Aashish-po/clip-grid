"""Camera area operations."""

from __future__ import annotations

from typing import Any

from .base import Operation

_PERCENT_LO = 0.0
_PERCENT_HI = 100.0


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


class SetFrameMode(Operation):
    name = "set_frame_mode"
    area = "camera"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"mode"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        mode = args.get("mode")
        if mode not in ("static", "plan"):
            return False, "RANGE", 'mode must be one of "static" or "plan"'
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cam = timeline.layers.cam
        plan_key = args["mode"] if args["mode"] == "plan" else None
        return timeline.evolve(
            layers={
                "cam": {
                    "id": cam.id,
                    "mode": args["mode"],
                    "plan_key": plan_key,
                    "zoom": cam.zoom,
                }
            }
        )

    def _describe_aux(self) -> str:
        return 'Set camera framing mode: "static" (fixed frame) or "plan" (tracked reframe).'


class SetZoom(Operation):
    name = "set_zoom"
    area = "camera"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"zoom"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        zoom = args.get("zoom")
        if not _valid_float_range(zoom, 1.0, 1.4):
            return False, "RANGE", "zoom must be 1.0..1.4"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cam = timeline.layers.cam
        return timeline.evolve(
            layers={
                "cam": {
                    "id": cam.id,
                    "mode": cam.mode,
                    "plan_key": cam.plan_key,
                    "zoom": float(args["zoom"]),
                }
            }
        )

    def _describe_aux(self) -> str:
        return "Set camera zoom factor 1.0–1.4."


class RecentreAt(Operation):
    name = "recentre_at"
    area = "camera"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"t", "cx", "cy"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if not _valid_float_range(args.get("t", 0.0), 0.0, 10_800.0):
            return False, "RANGE", "t must be in 0..10800"
        if not _valid_float_range(args.get("cx", 0.5), 0.0, 1.0):
            return False, "RANGE", "cx must be 0..1"
        if not _valid_float_range(args.get("cy", 0.5), 0.0, 1.0):
            return False, "RANGE", "cy must be 0..1"
        return True, None, None

    def apply(self, timeline: Any, args: dict[str, Any]) -> Any:
        cam = timeline.layers.cam
        return timeline.evolve(
            layers={
                "cam": {
                    "id": cam.id,
                    "mode": cam.mode,
                    "plan_key": cam.plan_key,
                    "zoom": cam.zoom,
                }
            },
            meta={
                **dict(timeline.meta),
                "centre": {
                    cam.id: {
                        "t": float(args["t"]),
                        "cx": float(args["cx"]),
                        "cy": float(args["cy"]),
                    }
                },
            },
        )

    def _describe_aux(self) -> str:
        return "Re-centre camera at time t to frame position cx, cy (0–1 each)."
