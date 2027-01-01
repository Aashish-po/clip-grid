"""Subtitle sidecar cue windows match the serialized ASS caption timings."""

from __future__ import annotations

import re
import sys
from typing import TypedDict
from unittest.mock import patch

from app import render
from app.interop.subtitles import build_cues, render_srt, render_vtt


class WordEntry(TypedDict):
    w: str
    s: float
    e: float


def make_words() -> list[WordEntry]:
    return [
        {"w": "outside", "s": 2.2, "e": 2.3},
        {"w": "Hello", "s": 2.51, "e": 2.73},
        {"w": "there", "s": 2.79, "e": 3.03},
        {"w": "world!", "s": 3.09, "e": 3.31},
        {"w": "Next", "s": 4.1, "e": 4.32},
        {"w": "one?", "s": 4.39, "e": 4.61},
        {"w": "Final", "s": 5.35, "e": 5.58},
        {"w": "words", "s": 5.66, "e": 5.89},
        {"w": "done.", "s": 5.97, "e": 6.2},
    ]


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


def _parse_ass_cue_windows(text: str) -> list[tuple[float, float]]:
    pattern = re.compile(
        r"Dialogue: [12],(\d+:\d{2}:\d{2}\.\d{2}),"
        r"(\d+:\d{2}:\d{2}\.\d{2}),Cap,"
    )
    intervals = [
        tuple(_ass_seconds(value) for value in match) for match in pattern.findall(text)
    ]
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _ass_seconds(value: str) -> float:
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def test_subtitle_cue_windows_match_burned_in() -> None:
    class StubFont:
        @staticmethod
        def width(text: str, size: float) -> float:
            return len(text) * size * 0.5

        @staticmethod
        def cap_shift(_size: float) -> float:
            return 0.0

    words = make_words()
    start, end, per = 2.37, 7.125, 3
    with patch.object(render._Font, "get", staticmethod(lambda _name: StubFont())):
        ass = render.build_ass(
            words,
            start,
            end,
            hook="",
            style_name={"per": per},
            highlight=(),
            hook_y=0.0,
            cap_y=500.0,
        )
    expected = _parse_ass_cue_windows(ass)
    cues = build_cues(words, start, end, per)
    srt = render_srt(cues)
    vtt = render_vtt(cues)
    srt_windows = _parse_cues(srt, ",")
    vtt_windows = _parse_cues(vtt, ".")

    assert expected, "expected at least one cue window"
    assert [tuple(round(t, 2) for t in window) for window in srt_windows] == expected
    assert [tuple(round(t, 2) for t in window) for window in vtt_windows] == expected
    assert vtt.startswith("WEBVTT\n\n")

    assert len(expected) >= 3, f"expected multiple groups, got {expected}"
    print(
        f"PASS: {len(expected)} SRT/VTT cue windows match ASS timing at centisecond precision"
    )


def main() -> int:
    test_subtitle_cue_windows_match_burned_in()
    return 0


if __name__ == "__main__":
    sys.exit(main())
