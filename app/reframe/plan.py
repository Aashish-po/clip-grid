"""CameraPlan assembly, confidence and static fallback .

The plan is normalised 0..1 in source coordinates so other aspect ratios can
re-project it without re-running analysis. A plan with ``confidence`` below
``CONFIDENCE_MIN`` is forced to static frames: the clip is never blocked and
never renders blank, it just uses the creator's configured layout.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

CONFIDENCE_MIN = 0.5

Mode = Literal["face", "group", "object", "static"]


class FramePlan(TypedDict, total=False):
    mode: Mode
    cx: float
    cy: float
    zoom: float
    cx2: float
    cy2: float


FRAME_KEYS: tuple[str, ...] = ("mode", "cx", "cy", "zoom", "cx2", "cy2")


class CameraPlan(dict[str, Any]):
    """A dict with the plan's documented keys; see the plan file for the schema."""

    version: int
    fps: float
    n_frames: int
    source_w: int
    source_h: int
    detector: str
    confidence: float
    cuts: list[float]
    speakers: list[dict[str, object]]
    frames: list[FramePlan]
    limitations: list[str]

    def __init__(self, **fields: object) -> None:
        super().__init__(**fields)
        self.__dict__.update(fields)

    def finalize(self) -> CameraPlan:
        """Force static fallback below the confidence floor; pad frames to n_frames."""
        static: FramePlan = {"mode": "static", "cx": 0.5, "cy": 0.5, "zoom": 1.0}
        if self.confidence < CONFIDENCE_MIN:
            self["frames"] = [static for _ in range(self.n_frames)]
            note = "low confidence: static fallback"
            if note not in self["limitations"]:
                self["limitations"].append(note)
        elif len(self["frames"]) < self.n_frames:
            self["frames"] += [
                static for _ in range(self.n_frames - len(self["frames"]))
            ]
        self.__dict__.update(self)
        return self


def confidence(
    detection_rate: float, mean_track_len: float, separation: float
) -> float:
    """Product of the three signals, each squashed to 0..1.

    Detection rate is the share of frames with a face; track length rewards
    stable identity; separation is how clearly the mouth signal distinguishes
    speakers (0 = none).
    """
    if detection_rate <= 0:
        return 0.0
    length = min(1.0, mean_track_len / 30.0)
    sep = min(1.0, separation / 1.0)
    return round(max(0.0, min(1.0, detection_rate * length * sep)), 4)


def static_plan(
    fps: float,
    n_frames: int,
    source_w: int,
    source_h: int,
    reason: str,
    version: int = 1,
) -> CameraPlan:
    plan = CameraPlan(
        version=version,
        fps=fps,
        n_frames=n_frames,
        source_w=source_w,
        source_h=source_h,
        detector="none",
        confidence=0.0,
        cuts=[],
        speakers=[],
        frames=[],
        limitations=[reason],
    )
    return plan.finalize()
