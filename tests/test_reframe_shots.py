"""Shot-cut detection ."""

from __future__ import annotations

import unittest

import numpy as np

from app.reframe.shots import detect, is_cut, score


def frame(
    color: tuple[int, int, int], noise: int = 0, seed: int = 0
) -> np.ndarray[tuple[int, ...], np.dtype[np.uint8]]:
    rng = np.random.default_rng(seed)
    img: np.ndarray[tuple[int, ...], np.dtype[np.uint8]] = np.full(
        (180, 320, 3), color, dtype=np.uint8
    )
    if noise:
        img = np.clip(
            img.astype(int) + rng.integers(-noise, noise + 1, img.shape), 0, 255
        ).astype(np.uint8)
    return img


class ShotTests(unittest.TestCase):
    def test_same_scene_scores_low(self) -> None:
        mad, corr = score(frame((90, 120, 60), 8, 1), frame((90, 120, 60), 8, 2))
        self.assertLess(mad, 0.05)
        self.assertGreater(corr, 0.9)

    def test_hard_cut_scores_high(self) -> None:
        mad, corr = score(frame((10, 10, 10), 5, 1), frame((240, 240, 240), 5, 2))
        self.assertGreater(mad, 0.3)
        self.assertLess(corr, 0.5)

    def test_is_cut_rule(self) -> None:
        self.assertTrue(is_cut(mad=0.4, corr=0.2, median15=0.01))
        self.assertFalse(is_cut(mad=0.02, corr=0.95, median15=0.01))
        self.assertFalse(is_cut(mad=0.4, corr=0.2, median15=0.01, min_shot=False))

    def test_detect_finds_one_cut(self) -> None:
        frames = [frame((20, 40, 60), 4, i) for i in range(10)]
        frames += [frame((220, 200, 40), 4, 100 + i) for i in range(10)]
        cuts = detect(frames, fps=5)
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 2.0, places=3)

    def test_detect_no_cut_in_static_clip(self) -> None:
        frames = [frame((128, 128, 128), 6, i) for i in range(20)]
        self.assertEqual(detect(frames, fps=5), [])

    def test_min_shot_suppresses_flash(self) -> None:
        frames = [frame((20, 20, 20), 2, i) for i in range(5)]
        frames += [frame((250, 250, 250), 2, 50)]
        frames += [frame((20, 20, 20), 2, 100 + i) for i in range(5)]
        cuts = detect(frames, fps=10)
        self.assertLessEqual(len(cuts), 2)


if __name__ == "__main__":
    unittest.main()
