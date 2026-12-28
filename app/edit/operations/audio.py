"""Audio area operations."""

from __future__ import annotations

from typing import Any

from app.edit.timeline import AudioLayer, Timeline, _lid

from .base import Operation


def _valid_float_range(value: Any, lo: float, hi: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and lo <= float(value) <= hi
    )


def _audio(timeline: Timeline) -> AudioLayer:
    aud = timeline.layers.aud
    if aud is not None:
        return aud
    return AudioLayer(id=_lid("aud", timeline.timeline_id))


def _with_audio(timeline: Timeline, aud: AudioLayer) -> Timeline:
    layer = {
        "id": aud.id,
        "music": aud.music,
        "gain_db": aud.gain_db,
        "duck": aud.duck,
        "target_lufs": aud.target_lufs,
        "muted": [tuple(m) for m in aud.muted],
    }
    return timeline.evolve(layers={"aud": layer})


class SetLoudness(Operation):
    name = "set_loudness"
    area = "audio"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"target_lufs"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if not _valid_float_range(args.get("target_lufs"), -24.0, -9.0):
            return False, "RANGE", "target_lufs must be -24.0..-9.0"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        aud = _audio(timeline)
        return _with_audio(
            timeline,
            aud.model_copy(update={"target_lufs": float(args["target_lufs"])}),
        )

    def _describe_aux(self) -> str:
        return "Set target loudness in LUFS, -24.0 to -9.0 (default -14.0)."


class AddMusic(Operation):
    name = "add_music"
    area = "audio"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"asset", "gain_db", "duck"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        asset = args.get("asset")
        if not isinstance(asset, str) or not asset.strip():
            return False, "REQUIRED", "asset is required"
        if not _valid_float_range(args.get("gain_db", -18.0), -30.0, 0.0):
            return False, "RANGE", "gain_db must be -30..0"
        duck = args.get("duck", True)
        if not isinstance(duck, bool):
            return False, "RANGE", "duck must be a bool"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        aud = _audio(timeline).model_copy(
            update={
                "music": str(args["asset"]).strip(),
                "gain_db": float(args.get("gain_db", -18.0)),
                "duck": bool(args.get("duck", True)),
            }
        )
        return _with_audio(timeline, aud)

    def _describe_aux(self) -> str:
        return "Add a music bed: asset name, gain_db -30..0 (default -18), duck speech by default."


class MuteSpan(Operation):
    name = "mute_span"
    area = "audio"
    destructive = False

    def validate(self, args: dict[str, Any]) -> tuple[bool, str | None, str | None]:
        unknown = set(args) - {"t0", "t1"}
        if unknown:
            return False, "UNKNOWN_FIELD", f"unknown field(s): {sorted(unknown)}"
        if not _valid_float_range(args.get("t0"), 0.0, 10_800.0):
            return False, "RANGE", "t0 must be in 0..10800"
        if not _valid_float_range(args.get("t1"), 0.0, 10_800.0):
            return False, "RANGE", "t1 must be in 0..10800"
        if float(args["t1"]) <= float(args["t0"]):
            return False, "RANGE", "t1 must be after t0"
        return True, None, None

    def apply(self, timeline: Timeline, args: dict[str, Any]) -> Timeline:
        aud = _audio(timeline)
        muted: list[tuple[float, float]] = [(float(a), float(b)) for a, b in aud.muted]
        muted.append((float(args["t0"]), float(args["t1"])))
        return _with_audio(timeline, aud.model_copy(update={"muted": muted}))

    def _describe_aux(self) -> str:
        return "Mute the clip audio during [t0, t1] seconds."
