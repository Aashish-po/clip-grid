"""Signal fusion for clip scoring."""

from __future__ import annotations

from collections.abc import Mapping

from .rank import DEFAULT_WEIGHTS


def fuse(
    lz: float,
    cz: float,
    has_speech: bool = False,
    laughter: bool = False,
    *,
    weights: Mapping[str, float] | None = None,
) -> float:
    """Fuse a loudness z-score and a content/chat z-score into a single clip score.

    ``lz`` and ``cz`` are z-scores (can be negative). Only positive excursions
    are rewarded. ``has_speech`` gates the loudness term; ``laughter`` adds the
    ``laughter_bonus`` weight. ``weights`` overrides the named set (keys
    ``acoustic``, ``llm``, ``laughter_bonus``). Returns a float >= 0.
    """
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    score = 0.0
    if has_speech:
        score += float(w["acoustic"]) * max(0.0, float(lz))
    score += float(w["llm"]) * max(0.0, float(cz))
    if laughter:
        score += float(w["laughter_bonus"])
    return float(score)
