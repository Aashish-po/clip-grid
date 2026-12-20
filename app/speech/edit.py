"""Mezzanine edit builder (plan 03 / SP-04).

Builds the ffmpeg argv for the tight edit: per-piece ``trim``/``atrim`` plus
``concat`` on video and audio together (exact A/V sync), 6 ms audio fades at
each join to kill the concatenation click, near-lossless video and PCM audio.
It runs in ``data/tmp`` (short-path invariant) and hands its output to the
existing render path, so no render code changes.

Why a mezzanine at all: the render filtergraph travels as one argv element, and
the Windows ``cmd`` limit is ~8191 characters, which 24 pieces already exceed.
"""

from __future__ import annotations

from .timemap import TimeMap

FADE_S = 0.006  # 6 ms: rounds the step without being audible as a gap


def build_edit(tm: TimeMap, src: str, dst: str) -> list[str]:
    """ffmpeg argv editing ``src`` into ``dst`` following ``tm``."""
    if len(tm.pieces) == 1:
        a, b = tm.pieces[0]
        return [
            "ffmpeg",
            "-y",
            "-ss",
            f"{a}",
            "-t",
            f"{b - a}",
            "-i",
            src,
            "-c",
            "copy",
            dst,
        ]

    parts: list[str] = []
    for i, (a, b) in enumerate(tm.pieces):
        parts.append(
            f"[0:v]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{i}];"
            f"[0:a]atrim=start={a}:end={b},asetpts=PTS-STARTPTS,"
            f"afade=t=in:d={FADE_S},afade=t=out:st={max(0.0, b - a - FADE_S)}:d={FADE_S}[a{i}]"
        )
    pairs = "".join(f"[v{i}][a{i}]" for i in range(len(tm.pieces)))
    graph = ";".join(parts) + f";{pairs}concat=n={len(tm.pieces)}:v=1:a=1[outv][outa]"
    return [
        "ffmpeg",
        "-y",
        "-i",
        src,
        "-filter_complex",
        graph,
        "-map",
        "[outv]",
        "-map",
        "[outa]",
        "-c:v",
        "libx264",
        "-crf",
        "16",
        "-preset",
        "veryfast",
        "-c:a",
        "pcm_s16le",
        dst,
    ]
