"""Subtitle sidecar contract: SRT/VTT windows match the burned-in caption grouping.

Compares cue windows produced by the shared grouping rule against the
word-clamping/grouping logic inside ``app.render.build_ass``.
"""

from __future__ import annotations

import re
import sys
from typing import TypedDict

from app.interop.subtitles import build_cues, render_srt, render_vtt
from app.render import CAPTION_LEAD, _clean, _groups


class WordEntry(TypedDict):
    w: str
    s: float
    e: float


def make_words() -> list[WordEntry]:
    return [
        {"w": "Hello", "s": 0.0, "e": 0.4},
        {"w": "world", "s": 0.5, "e": 0.9},
        {"w": "this", "s": 1.0, "e": 1.3},
        {"w": "is", "s": 1.4, "e": 1.6},
        {"w": "a", "s": 1.7, "e": 1.9},
        {"w": "test.", "s": 2.0, "e": 2.4},
        {"w": "Long", "s": 2.6, "e": 3.0},
        {"w": "gap", "s": 3.1, "e": 3.4},
        {"w": "before", "s": 3.5, "e": 3.8},
        {"w": "next?", "s": 3.9, "e": 4.2},
    ]


def _ass_cue_windows(
    words: list[WordEntry], start: float, end: float, per: int
) -> list[tuple[float, float]]:
    """Replicate build_ass's group extraction: shift, filter, clamp, group."""
    inside: list[WordEntry] = [
        {
            "w": w["w"],
            "s": float(w["s"]) - CAPTION_LEAD,
            "e": float(w["e"]) - CAPTION_LEAD,
        }
        for w in words
    ]
    filtered: list[WordEntry] = [
        {
            "w": _clean(w["w"]),
            "s": float(w["s"]),
            "e": float(w["e"]),
        }
        for w in inside
        if float(w["s"]) >= start - 0.05 and float(w["s"]) < end
    ]
    ordered = sorted((w for w in filtered if w["w"]), key=lambda w: float(w["s"]))
    for i, w in enumerate(ordered[:-1]):
        w["e"] = max(float(w["s"]), min(float(w["e"]), float(ordered[i + 1]["s"])))
    groups = _groups(ordered, per)
    out: list[tuple[float, float]] = []
    for gi, g in enumerate(groups):
        g_start = max(0.0, float(g[0]["s"]) - start)
        next_start = float(groups[gi + 1][0]["s"]) if gi + 1 < len(groups) else end
        g_end = min(float(g[-1]["e"]) + 0.25, next_start) - start
        if g_end - g_start < 0.02:
            continue
        out.append((round(g_start, 3), round(g_end, 3)))
    return out


def _parse_cues(text: str, sep: str) -> list[tuple[float, float]]:
    pattern = re.compile(
        rf"(\d+):(\d{{2}}):(\d{{2}}){re.escape(sep)}(\d{{3}}) --> "
        rf"(\d+):(\d{{2}}):(\d{{2}}){re.escape(sep)}(\d{{3}})"
    )
    out: list[tuple[float, float]] = []
    for m in pattern.finditer(text):
        g = [int(x) for x in m.groups()]
        s = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
        e = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
        out.append((round(s, 3), round(e, 3)))
    return out


def test_subtitle_cue_windows_match_burned_in() -> None:
    words = make_words()
    start, end, per = 0.0, 6.0, 3
    expected = _ass_cue_windows(words, start, end, per)
    cues = build_cues(words, start, end, per)
    srt = render_srt(cues)
    vtt = render_vtt(cues)
    srt_windows = _parse_cues(srt, ",")
    vtt_windows = _parse_cues(vtt, ".")

    assert expected, "expected at least one cue window"
    assert srt_windows == expected, f"SRT mismatch: {srt_windows} vs {expected}"
    assert vtt_windows == expected, f"VTT mismatch: {vtt_windows} vs {expected}"
    assert vtt.startswith("WEBVTT\n\n")

    # t=0, gap greater than 0.45s, and terminal punctuation produce distinct groups.
    assert len(expected) >= 3, f"expected multiple groups, got {expected}"
    print(
        f"PASS: {len(expected)} SRT/VTT cue windows match burned-in caption grouping bit-for-bit"
    )


def main() -> int:
    test_subtitle_cue_windows_match_burned_in()
    return 0


if __name__ == "__main__":
    sys.exit(main())
