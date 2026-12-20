"""Shot-cut detection on 640 px analysis frames .

Scores each frame pair by grey-thumbnail MAD plus HSV histogram correlation and
flags a cut when both disagree. Dissolves and whips are missed by design: MAD is
gradual there. See the plan for the golden-set targets.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

Frame = NDArray[np.uint8]

THUMB = (64, 36)
HIST_BINS = 8


def _grey_thumb(frame: Frame) -> NDArray[np.float64]:
    h, w = frame.shape[:2]
    small = frame[: h // THUMB[1] * THUMB[1], : w // THUMB[0] * THUMB[0]]
    small = small.reshape(THUMB[1], h // THUMB[1], THUMB[0], w // THUMB[0], -1).mean(
        axis=(1, 3)
    )
    out: NDArray[np.float64] = small[..., :3].mean(axis=2)
    return out


def _hsv_hist(frame: Frame) -> NDArray[np.float64]:
    # Hue/saturation of a subsample, vectorised: per-pixel rgb_to_hsv in a loop
    # made the suite take minutes on full frames.
    rgb = frame[::4, ::4, :3].astype(np.float32) / 255.0
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx, mn = rgb.max(axis=-1), rgb.min(axis=-1)
    delta = mx - mn
    h = np.zeros_like(mx)
    nz = delta > 0
    r_max = nz & (mx == r)
    g_max = nz & (mx == g) & ~r_max
    b_max = nz & ~r_max & ~g_max
    h[r_max] = ((g - b)[r_max] / delta[r_max]) % 6
    h[g_max] = ((b - r)[g_max] / delta[g_max]) + 2
    h[b_max] = ((r - g)[b_max] / delta[b_max]) + 4
    h = h / 6.0
    s = np.where(mx > 0, delta / np.where(mx > 0, mx, 1), 0)
    hist, _ = np.histogramdd(
        np.stack([h.ravel(), s.ravel()], axis=1),
        bins=(HIST_BINS, HIST_BINS),
        range=((0, 1), (0, 1)),
    )
    flat: NDArray[np.float64] = hist.ravel().astype(np.float64)
    norm = float(np.linalg.norm(flat))
    return flat / norm if norm else flat


def score(a: Frame, b: Frame) -> tuple[float, float]:
    """(thumbnail MAD, HSV histogram correlation) between two frames."""
    mad = float(np.abs(_grey_thumb(a) - _grey_thumb(b)).mean() / 255.0)
    corr = float(_hsv_hist(a) @ _hsv_hist(b))
    return mad, corr


def is_cut(
    mad: float, corr: float, median15: float = 0.0, min_shot: bool = True
) -> bool:
    """The plan's cut rule; ``median15`` is the rolling median MAD of recent frames."""
    if not min_shot:
        return False
    return (mad > max(0.09, 3.5 * median15) and corr < 0.85) or (
        corr < 0.5 and mad > 0.05
    )


def detect(frames: list[Frame], fps: float, min_shot_s: float = 0.35) -> list[float]:
    """Cut times in seconds for a list of equally spaced frames."""
    cuts: list[float] = []
    mads: list[float] = []
    last_cut = -min_shot_s
    for i in range(1, len(frames)):
        mad, corr = score(frames[i - 1], frames[i])
        window = mads[-15:]
        median15 = float(np.median(window)) if window else 0.0
        t = i / fps
        if is_cut(mad, corr, median15, min_shot=t - last_cut >= min_shot_s):
            cuts.append(round(t, 3))
            last_cut = t
        mads.append(mad)
    return cuts
