"""Metric definitions from plan 04 §4.3, as pure functions.

Notation: golden set G, video v, labelled positives P_v (label in must_clip /
acceptable), returned clips c_1..c_n ordered by final score, |c| = clip duration.

    hit(c, p)  =  overlap(c, p) / |c| >= 0.50  AND  overlap(c, p) / |p| >= 0.25

Both sides are required: a long clip that swallows a moment is one hit, not
three, and a sliver inside a moment is not a hit.

    precision_at_k(v) = |{ i <= k : hit(c_i, p) for some p in P_v }| / min(k, n_v)
    P@k               = (1 / |G|) * sum over v of precision_at_k(v)

    recall_at_k(v)    = |{ p in P_v : hit(c_i, p) for some i <= k }| / |P_v|
    R@k               = (1 / |{v : |P_v| > 0}|) * sum over those v of recall_at_k(v)

A video with no returned clips scores 0 for precision (min(k, 0) would divide by
zero); a video with no labelled positives scores 0 too, and stays in |G|.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

POSITIVE_LABELS = ("must_clip", "acceptable")
BOUNDARY_TOL = 0.15  # seconds, one definition shared with self_contained (UN-09)
GAP_MIN = 0.12  # a boundary needs this much silence, or a sentence end


def overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def hit(clip: tuple[float, float], positive: tuple[float, float]) -> bool:
    """The two-sided hit of §4.3."""
    o = overlap(clip, positive)
    clip_len = clip[1] - clip[0]
    pos_len = positive[1] - positive[0]
    if clip_len <= 0 or pos_len <= 0:
        return False
    return o / clip_len >= 0.50 and o / pos_len >= 0.25


def _positives(
    entries: Sequence[Mapping[str, Any]], video: str
) -> list[tuple[float, float]]:
    return [
        (float(e["start"]), float(e["end"]))
        for e in entries
        if e["video"] == video and e["label"] in POSITIVE_LABELS
    ]


def _clips(
    returned: Mapping[str, Sequence[Mapping[str, Any]]], video: str
) -> list[tuple[float, float]]:
    return [(float(c["start"]), float(c["end"])) for c in returned.get(video, [])]


def precision_at_k(
    returned: Mapping[str, Sequence[Mapping[str, Any]]],
    entries: Sequence[Mapping[str, Any]],
    k: int,
) -> float:
    """Macro-average of per-video precision@k over every video in the golden set.

    A video with no labelled positives can never hit, so it scores 0 and still
    counts in |G|, exactly as §4.3's sum over v says. A video with no returned
    clips scores 0 rather than dividing by zero: returning nothing is not
    perfect precision.
    """
    videos = list(dict.fromkeys(e["video"] for e in entries))
    if not videos:
        return 0.0
    total = 0.0
    for v in videos:
        clips = _clips(returned, v)[:k]
        pos = _positives(entries, v)
        hits = sum(1 for c in clips if any(hit(c, p) for p in pos))
        total += hits / min(k, len(clips)) if clips else 0.0
    return total / len(videos)


def recall_at_k(
    returned: Mapping[str, Sequence[Mapping[str, Any]]],
    entries: Sequence[Mapping[str, Any]],
    k: int,
) -> float:
    """Macro-average of per-video recall@k over videos that have positives."""
    videos = [
        v for v in dict.fromkeys(e["video"] for e in entries) if _positives(entries, v)
    ]
    if not videos:
        return 0.0
    total = 0.0
    for v in videos:
        clips = _clips(returned, v)[:k]
        pos = _positives(entries, v)
        found = sum(1 for p in pos if any(hit(c, p) for c in clips))
        total += found / len(pos)
    return total / len(videos)


def boundary_clean(t: float, words: Sequence[Mapping[str, Any]]) -> bool:
    """§4.3: at a word edge, and either a real gap there or a sentence ends there."""
    for i, w in enumerate(words):
        s, e = float(w["s"]), float(w["e"])
        if abs(t - e) <= BOUNDARY_TOL:
            gap = float(words[i + 1]["s"]) - e if i + 1 < len(words) else float("inf")
            if gap >= GAP_MIN or str(w["w"])[-1:] in ".?!\u0964\u061f":
                return True
        if abs(t - s) <= BOUNDARY_TOL:
            before = words[i - 1] if i > 0 else None
            gap = s - float(before["e"]) if before is not None else float("inf")
            ends = before is not None and str(before["w"])[-1:] in ".?!\u0964\u061f"
            if gap >= GAP_MIN or ends:
                return True
    return False


def mid_sentence_rate(
    clips: Sequence[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
) -> float:
    """dirty_boundaries / (2 * total_clips); a clip contributes its start and end."""
    if not clips:
        return 0.0
    dirty = 0
    for c in clips:
        dirty += 0 if boundary_clean(float(c["start"]), words) else 1
        dirty += 0 if boundary_clean(float(c["end"]), words) else 1
    return dirty / (2 * len(clips))


def tokens_per_video_hour(total_tokens: float, video_seconds: float) -> float:
    return total_tokens / (video_seconds / 3600.0) if video_seconds > 0 else 0.0


def seconds_per_video_hour(wall_seconds: float, video_seconds: float) -> float:
    return wall_seconds / (video_seconds / 3600.0) if video_seconds > 0 else 0.0


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile (p in 0..100); no interpolation, so it is trivial to audit."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, int(-(-len(ordered) * p // 100)))  # ceil
    return float(ordered[min(rank, len(ordered)) - 1])


def latency(values: Sequence[float]) -> dict[str, float]:
    return {
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "max": float(max(values)) if values else 0.0,
    }
