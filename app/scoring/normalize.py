"""Loudness normalization and sentence-boundary helpers for clip scoring."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import numpy.typing as npt

# seconds: ONE tolerance for "starts at a word", shared with MSR (CLIPGRID_SCORING_BOUNDARY_TOL)
BOUNDARY_TOL = 0.15


def loud_zscore(loud: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """Z-score-normalize a per-second loudness array.

    Returns an array of the same shape where each value is
    ``(x - mean) / std``. A flat signal (zero std) maps to zeros.
    """
    arr: npt.NDArray[np.float64] = np.asarray(loud, dtype=np.float64)
    if arr.size == 0:
        return arr
    mu = float(np.mean(arr))
    sd = float(np.std(arr))
    if sd < 1e-9:
        return np.zeros_like(arr, dtype=np.float64)
    return (arr - mu) / sd


def self_contained(
    s: float,
    e: float,
    words: Sequence[Mapping[str, Any]],
    tol: float = BOUNDARY_TOL,
) -> bool:
    """True if clip window ``[s, e]`` starts at a word start and ends at a word end.

    ``words`` is a list of dicts with ``"s"`` (start) and ``"e"`` (end) keys, in
    seconds. ``tol`` is how far a boundary may sit from the word edge and still
    count. A clip that starts or ends mid-word / mid-sentence is not
    self-contained. No words means nothing to check against, so True.
    """
    if not words:
        return True
    slack = (
        tol + 1e-9
    )  # a boundary exactly at the tolerance must pass despite float error
    starts_at_word = any(abs(float(w.get("s", 0.0)) - float(s)) <= slack for w in words)
    ends_at_word = any(abs(float(w.get("e", 0.0)) - float(e)) <= slack for w in words)
    return starts_at_word and ends_at_word
