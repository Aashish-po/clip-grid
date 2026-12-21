"""Unit tests for app/understand/frames.py - contact sheets and their manifest.

The fixture (tests/fixtures/10s.mp4) is copied into a temp dir first, so nothing
writes next to the committed file.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from app import config
from app.understand import frames

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "10s.mp4"


def _needs_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class RateTests(unittest.TestCase):
    def test_rate_clamps_at_both_ends(self) -> None:
        """A short clip is capped at RATE_MAX; a long one floors at RATE_MIN."""
        self.assertEqual(frames.rate_for(10), 4.0)
        self.assertEqual(frames.rate_for(1), 4.0)
        self.assertEqual(frames.rate_for(1000), 0.5)
        self.assertEqual(frames.rate_for(0), 4.0)

    def test_rate_middle_is_frames_over_duration(self) -> None:
        self.assertAlmostEqual(frames.rate_for(50), 2.0)

    def test_span_is_twenty_frames(self) -> None:
        for rate in (0.5, 1.0, 2.0, 4.0):
            self.assertAlmostEqual(frames.span_for(rate) * rate, 20.0)

    def test_sheet_count_never_partial(self) -> None:
        """A 10 s clip at 4 fps has 40 frames: 2 full sheets, never a padded third."""
        self.assertEqual(frames.sheet_count(10, 4.0, 100), 2)
        self.assertEqual(frames.sheet_count(5, 4.0, 100), 1)

    def test_sheet_count_honours_max(self) -> None:
        self.assertEqual(frames.sheet_count(1000, 4.0, 100), config.FRAMES_MAX // 20)


@unittest.skipUnless(_needs_ffmpeg(), "ffmpeg/ffprobe not on PATH")
class BuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clip = self.tmp / "in" / "10s.mp4"
        self.clip.parent.mkdir()
        shutil.copyfile(FIXTURE, self.clip)
        self.job = self.tmp / "job"
        self.job.mkdir()
        self._fonts = config.FONTS_DIR
        config.FONTS_DIR = ROOT / "app" / "fonts"  # a checkout may have no data/ yet

    def tearDown(self) -> None:
        config.FONTS_DIR = self._fonts
        self._tmp.cleanup()

    def test_10s_clip_one_sheet_20_real_cells(self) -> None:
        """10 s -> rate 4.0, 1 sheet, 20 cells, every cell mean luma > 8."""
        ev = frames.build(self.clip, self.job, duration=10.0)
        self.assertEqual(ev["rate"], 4.0)
        self.assertEqual(ev["sampled"], 20)
        self.assertEqual(len(ev["sheets"]), 1)
        self.assertTrue(frames.cells_ok(self.job / ev["sheets"][0]["path"]))
        self.assertEqual(ev["opened"], 0)
        self.assertEqual(ev["coverage"], 0.0)

    def test_manifest_t_abs_is_start_plus_i_over_rate(self) -> None:
        ev = frames.build(self.clip, self.job, duration=10.0, t0=1.5)
        first = ev["sheets"][0]["frames"]
        for i, f in enumerate(first):
            self.assertEqual(f["index"], i)
            self.assertAlmostEqual(f["t_abs"], 1.5 + i / 4.0, places=3)
            self.assertAlmostEqual(f["t_in_sheet"], i / 4.0, places=3)
        self.assertTrue((self.job / "frames.json").is_file())

    def test_wrong_t_order_makes_black_cells(self) -> None:
        """Regression for trap 1: -t AFTER -i pads the tile grid with black cells."""
        out = self.tmp / "wrong.jpg"
        rate = 4.0
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-ss",
                "8",
                "-i",
                str(self.clip),
                "-t",
                f"{frames.span_for(rate):.3f}",
                "-vf",
                frames.filter_chain(rate),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(out),
            ],
            check=True,
        )
        self.assertFalse(frames.cells_ok(out))

    def test_from_clip_caches(self) -> None:
        """A second call with the same inputs reuses the stages record: no new ffmpeg run."""
        calls: list[str] = []
        real = frames.subprocess.run

        def counting(cmd, *a, **kw):
            calls.append(str(cmd[0]))
            return real(cmd, *a, **kw)

        config.FRAMES = True
        frames.subprocess.run = counting
        try:
            first = frames.from_clip(self.clip, self.job, duration=10.0)
            after_first = len(calls)
            second = frames.from_clip(self.clip, self.job, duration=10.0)
        finally:
            frames.subprocess.run = real
            config.FRAMES = False
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertGreater(after_first, 0)
        self.assertEqual(len(calls), after_first, "second call ran ffmpeg again")

    def test_disabled_runs_no_ffmpeg(self) -> None:
        """CLIPGRID_FRAMES=0 -> zero ffmpeg invocations (call counter)."""
        calls: list[object] = []
        real = subprocess.run

        def counting(*a, **kw):
            calls.append(a)
            return real(*a, **kw)

        subprocess.run = counting
        try:
            self.assertIsNone(frames.from_clip(self.clip, self.job, duration=10.0))
        finally:
            subprocess.run = real
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
