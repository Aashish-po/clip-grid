"""The tight-edit cut planner .

Turns silent runs into a piece list: shorten pauses to a pad, never cut inside a
word, never remove a word, keep a tail after the last word, and pass the clip
through untouched when less than ``min_removal`` would be dropped.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from .envelope import Level, silent_runs
from .model import TranscriptWord
from .timemap import TimeMap

MIN_REMOVAL = 0.02


def _spans(runs: list[tuple[float, float]], pad: float) -> list[tuple[float, float]]:
    """What to KEEP inside each silent run: the pad at the run's start."""
    keep = []
    for a, b in runs:
        if b - a > pad + 0.02:  # only runs longer than the pad are shortened
            keep.append((a, a + pad))
    return keep


def plan(
    words: Sequence[TranscriptWord],
    src_duration: float,
    env: Level | None = None,
    hop_ms: int = 10,
    pad_sentence: float = 0.30,
    pad_end: float = 0.50,
    tail: float = 2.50,
    min_keep: float = 0.18,
    min_removal: float = MIN_REMOVAL,
    silence_db: float = 8.0,
) -> TimeMap:
    """Build the kept-piece list from word times and (optionally) an RMS envelope."""
    if not words:
        return TimeMap(pieces=[(0.0, src_duration)], src_duration=src_duration)

    # Where a silence sits decides its pad: inside a sentence or at a boundary.
    sentence_ends = [w["e"] for w in words if str(w["w"])[-1:] in ".?!।؟"]

    def pad_for(a: float, b: float) -> float:
        boundary = any(a - 0.01 <= e <= b + 0.01 for e in sentence_ends)
        return pad_end if boundary else pad_sentence

    runs: list[tuple[float, float]] = []
    if env is not None:
        runs = [
            (a, b)
            for a, b in silent_runs(env, hop_ms=hop_ms, silence_db=silence_db)
            if b - a >= min_keep + 2 * hop_ms / 1000
        ]

    # Word spans protect against cutting inside a word; sort defensively.
    spans = sorted((w["s"], w["e"]) for w in words)

    def snap_out(t: float) -> float:
        for s, e in spans:
            if s + 0.01 < t < e - 0.01:
                return e
        return t

    keep: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in runs:
        pad = pad_for(a, b)
        cut_a = min(a + pad, b)
        cut_a = snap_out(cut_a)
        if cut_a > cursor:
            keep.append((cursor, cut_a))
        cursor = max(cursor, b, cut_a)  # drop the rest of the run, never re-add it

    # Tail: keep up to last word + tail, then drop the rest.
    last_end = max(w["e"] for w in words)
    end = min(src_duration, last_end + tail)
    if end > cursor:
        keep.append((cursor, end))
    elif not keep:
        keep.append((0.0, end))

    # Merge touching pieces so the map has no zero-length gaps.
    merged: list[tuple[float, float]] = []
    for a, b in keep:
        if merged and abs(merged[-1][1] - a) < 1e-9:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))

    tm = TimeMap(pieces=merged, src_duration=src_duration)
    if tm.removed_s / max(src_duration, 1e-9) < min_removal:
        return TimeMap(pieces=[(0.0, src_duration)], src_duration=src_duration)
    return tm


def synthetic_env(
    runs: list[tuple[float, float]], duration: float, hop_ms: int = 10
) -> Level:
    """A dB envelope with the given silent runs, for tests and callers without audio."""
    n = int(duration / (hop_ms / 1000))
    env = np.full(n, -20.0)
    for a, b in runs:
        env[int(a / (hop_ms / 1000)) : min(n, int(b / (hop_ms / 1000)))] = -70.0
    return env


LEXICAL_TRAPS = {
    "like",
    "so",
    "right",
    "well",
    "actually",
    "basically",
    "you",
    "know",
    "i",
    "mean",
}


def _clean(text: str) -> str:
    return text.lower().strip(".,!?;:\"'()[]")


def plan_fillers(
    words: Sequence[TranscriptWord],
    src_duration: float,
    fillers: set[str],
    min_gap: float = 0.12,
    min_spacing: float = 0.4,
) -> tuple[TimeMap, list[TranscriptWord]]:
    """Drop safe filler words and map the rest; returns (TimeMap, marked words).

    Guards: whole-word match only, never a lexical trap, never the first or last
    word, silence >= ``min_gap`` on at least one side, and no two removals within
    ``min_spacing`` seconds. The input words come back with ``k: "filler"`` on
    what was taken so the UI can show it.
    """
    marked: list[TranscriptWord] = [dict(w) for w in words]  # type: ignore[misc]
    if not fillers or len(words) < 3:
        return TimeMap(pieces=[(0.0, src_duration)], src_duration=src_duration), marked

    drops: list[tuple[float, float]] = []
    last_drop_s = -1e9
    for i in range(1, len(words) - 1):
        w = words[i]
        token = _clean(w["w"])
        if token not in fillers or token in LEXICAL_TRAPS:
            continue
        before = w["s"] - words[i - 1]["e"]
        after = words[i + 1]["s"] - w["e"]
        if max(before, after) < min_gap:
            continue
        if w["s"] - last_drop_s < min_spacing:
            continue
        drops.append((max(0.0, w["s"] - 0.05), w["e"] + 0.05))
        last_drop_s = w["s"]
        marked[i] = {**w, "k": "filler"}

    pieces: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in drops:
        if a > cursor:
            pieces.append((cursor, a))
        cursor = max(cursor, b)
    if cursor < src_duration:
        pieces.append((cursor, src_duration))
    return TimeMap(pieces=pieces, src_duration=src_duration), marked
