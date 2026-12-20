"""RMS envelope and silence runs.

20 ms frames, 10 ms hop, in dBFS. A frame is silent when it is below
``max(clip_floor + silence_db, -45 dBFS)`` where ``clip_floor`` is the 10th
percentile of the clip's frame levels: a relative floor is what makes this work
on quiet vlogs and loud gameplay alike.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from numpy.typing import NDArray

Wave = NDArray[np.floating[Any]]
Level = NDArray[np.float64]

LEVEL_FLOOR_DB = -90.0
FIXED_SILENCE_DBFS = -45.0


def envelope_db(
    audio: Wave, sr: int = 16000, frame_ms: int = 20, hop_ms: int = 10
) -> Level:
    """Per-frame RMS in dBFS, floored at LEVEL_FLOOR_DB."""
    frame = max(1, sr * frame_ms // 1000)
    hop = max(1, sr * hop_ms // 1000)
    if len(audio) < frame:
        audio = np.pad(audio, (0, frame - len(audio)))
    n = 1 + (len(audio) - frame) // hop
    idx = np.arange(frame)[None, :] + hop * np.arange(n)[:, None]
    rms = np.sqrt((audio[idx].astype(np.float64) ** 2).mean(axis=1))
    db: Level = np.maximum(20 * np.log10(np.maximum(rms, 1e-12)), LEVEL_FLOOR_DB)
    return db


def silent_runs(
    env: Level, hop_ms: int = 10, silence_db: float = 8.0
) -> list[tuple[float, float]]:
    """(start, end) seconds of contiguous silent frames."""
    if len(env) == 0:
        return []
    # Relative floor, capped below the median: on uniform audio (constant game
    # mix) p10 + 8 dB sits above every frame and would call the whole clip silent.
    floor = min(
        max(float(np.percentile(env, 10)) + silence_db, FIXED_SILENCE_DBFS),
        float(np.median(env)) - silence_db,
    )
    silent = env < floor
    runs: list[tuple[float, float]] = []
    hop = hop_ms / 1000
    i = 0
    while i < len(silent):
        if silent[i]:
            j = i
            while j + 1 < len(silent) and silent[j + 1]:
                j += 1
            runs.append((i * hop, (j + 1) * hop))
            i = j + 1
        else:
            i += 1
    return runs
