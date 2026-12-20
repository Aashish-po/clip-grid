"""Mastering: two-pass loudness, voice chain, ducking graph .

Pass 1 measures the whole programme (``MEASURE_ARGS``, JSON on stderr). Pass 2
applies one static gain with ``linear=true``, so identical source levels give
identical output levels and the gain does not breathe with the pauses. The
single-pass filter currently inline in ``render.py`` remains the ``off`` path.
"""

from __future__ import annotations

import json
import re

TARGET_LUFS = -14.0
TRUE_PEAK = -1.0
LRA = 11.0

MEASURE_ARGS: tuple[str, ...] = (
    "-v",
    "error",
    "-nostats",
    "-af",
    "loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json",
    "-f",
    "null",
    "-",
)

# EQ -> compression -> limiter -> loudnorm, per SP-07's ordering rationale.
_BROADCAST = (
    "highpass=f=75:poles=2,"
    "equalizer=f=250:t=q:w=1.0:g=-1.5,"
    "equalizer=f=3500:t=q:w=1.2:g=1.5,"
    "equalizer=f=6800:t=q:w=1.4:g=-2.0,"
    "acompressor=threshold=0.089:ratio=2.5:attack=8:release=180:knee=2.5:makeup=1.4,"
    "alimiter=limit=0.891:attack=5:release=50"
)


def parse_measure(stderr: str) -> dict[str, float]:
    """Pull the loudnorm JSON block out of ffmpeg's stderr."""
    match = re.search(r"\{[^{}]*\}", stderr, re.DOTALL)
    if not match:
        raise ValueError("no loudnorm JSON in ffmpeg output")
    data = json.loads(match.group(0))
    return {
        "measured_I": float(data["input_i"]),
        "measured_TP": float(data["input_tp"]),
        "measured_LRA": float(data["input_lra"]),
        "measured_thresh": float(data["input_thresh"]),
        "offset": float(data["target_offset"]),
    }


def apply_filter(
    measured: dict[str, float],
    target: float = TARGET_LUFS,
    tp: float = TRUE_PEAK,
    lra: float = LRA,
) -> str:
    return (
        f"loudnorm=I={target:g}:TP={tp:g}:LRA={lra:g}"
        f":measured_I={measured['measured_I']:g}"
        f":measured_TP={measured['measured_TP']:g}"
        f":measured_LRA={measured['measured_LRA']:g}"
        f":measured_thresh={measured['measured_thresh']:g}"
        f":offset={measured['offset']:g}"
        ":linear=true:print_format=summary"
    )


def chain(mode: str = "natural") -> str:
    """Voice chain before the loudness stage: off | natural | broadcast."""
    if mode == "off":
        return ""
    if mode == "natural":
        return "highpass=f=75:poles=2"
    if mode == "broadcast":
        return _BROADCAST
    raise ValueError(f"unknown voice chain {mode!r}")


# Duck depth -> (ratio, makeup). Larger ratio with the same key level ducks deeper;
# the table keeps the detector's threshold/release behaviour identical across depths.
_DUCK_RATIOS: tuple[tuple[float, int, float], ...] = (
    (6.0, 4, 1.0),
    (9.0, 8, 1.0),
    (12.0, 16, 1.0),
    (14.0, 20, 1.0),
)


def ducking_graph(
    bed_gain: float = 1.0, duck_db: float = 9.0, speech: str = "[0:a]"
) -> tuple[str, list[str]]:
    """SP-08 sidechain-ducking filter_complex and its ``-map`` arguments."""
    _, ratio, makeup = min(_DUCK_RATIOS, key=lambda r: abs(r[0] - duck_db))
    graph = (
        f"{speech}asplit=2[speech][key];"
        "[1:a]volume=" + f"{bed_gain:g}"
        ",aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[bed];"
        "[bed][key]sidechaincompress=threshold=0.03"
        f":ratio={ratio}:attack=20:release=350:makeup={makeup:g}:level_sc=1[ducked];"
        "[speech][ducked]amix=inputs=2:duration=first:dropout_transition=0"
        ":normalize=0[mix]"
    )
    return graph, ["0:v", "[mix]"]
