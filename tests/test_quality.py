"""Unit tests for app/quality.py - Ad break and static screen detection."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app import quality


class QualityTests(unittest.TestCase):
    def test_motion_map_returns_empty_on_error(self) -> None:
        """motion_map() returns empty list when ffmpeg fails."""
        with patch("app.quality.subprocess.run", side_effect=FileNotFoundError()):
            result = quality.motion_map("/fake/path.mp4")
        self.assertEqual(result, [])

    def test_motion_map_parses_pts_and_yavg(self) -> None:
        """motion_map() parses pts_time and YAVG from ffmpeg output."""
        mock_proc = MagicMock()
        mock_proc.stdout = (
            "pts_time:0.0\n"
            "lavfi.signalstats.YAVG=10.5\n"
            "pts_time:2.0\n"
            "lavfi.signalstats.YAVG=12.3\n"
            "pts_time:4.0\n"
            "lavfi.signalstats.YAVG=8.7\n"
        )
        with patch("app.quality.subprocess.run", return_value=mock_proc):
            result = quality.motion_map("/fake/path.mp4", bucket=2.0)

        # First frame is dropped (blended against black)
        # So we get (2.0, 12.3) and (4.0, 8.7) -> bucket 1 and 2
        self.assertEqual(len(result), 2)
        self.assertAlmostEqual(result[0][0], 2.0)
        self.assertAlmostEqual(result[0][1], 12.3)
        self.assertAlmostEqual(result[1][0], 4.0)
        self.assertAlmostEqual(result[1][1], 8.7)

    def test_motion_map_single_frame_dropped(self) -> None:
        """motion_map() drops first frame only if more than one frame exists."""
        mock_proc = MagicMock()
        mock_proc.stdout = "pts_time:0.0\nlavfi.signalstats.YAVG=10.5\n"
        with patch("app.quality.subprocess.run", return_value=mock_proc):
            result = quality.motion_map("/fake/path.mp4")
        # With only one frame, it is NOT dropped (need at least 2 frames to drop first)
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0][0], 0.0)
        self.assertAlmostEqual(result[0][1], 10.5)

    def test_motion_map_buckets_frames(self) -> None:
        """motion_map() buckets frames by time."""
        mock_proc = MagicMock()
        # Multiple frames in same 2-second bucket
        mock_proc.stdout = (
            "pts_time:0.0\n"
            "lavfi.signalstats.YAVG=10.0\n"
            "pts_time:0.5\n"
            "lavfi.signalstats.YAVG=12.0\n"
            "pts_time:1.5\n"
            "lavfi.signalstats.YAVG=8.0\n"
            "pts_time:2.5\n"
            "lavfi.signalstats.YAVG=15.0\n"
        )
        with patch("app.quality.subprocess.run", return_value=mock_proc):
            result = quality.motion_map("/fake/path.mp4", bucket=2.0)

        # First frame dropped, remaining: 0.5, 1.5 (bucket 0), 2.5 (bucket 1)
        # Bucket 0 average: (12.0 + 8.0) / 2 = 10.0
        # Bucket 1: 15.0
        self.assertEqual(len(result), 2)
        self.assertAlmostEqual(result[0][1], 10.0)
        self.assertAlmostEqual(result[1][1], 15.0)

    def test_motion_map_empty_output(self) -> None:
        """motion_map() returns empty list for empty ffmpeg output."""
        mock_proc = MagicMock()
        mock_proc.stdout = ""
        with patch("app.quality.subprocess.run", return_value=mock_proc):
            result = quality.motion_map("/fake/path.mp4")
        self.assertEqual(result, [])

    def test_static_ranges_detects_low_motion(self) -> None:
        """static_ranges() detects ranges below threshold."""
        pairs = [
            (0.0, 10.0),  # motion
            (2.0, 0.1),  # static starts
            (4.0, 0.1),  # static continues
            (6.0, 0.1),  # static continues
            (8.0, 10.0),  # motion resumes
            (10.0, 10.0),  # motion
        ]
        with (
            patch("app.quality.motion_map", return_value=pairs),
            patch("app.quality.config.STATIC_THRESHOLD", 0.5),
            patch("app.quality.config.STATIC_MIN_SECONDS", 2.0),
        ):
            result = quality.static_ranges("/fake/path.mp4")

        # Static from 2.0 to 8.0 (6 seconds >= 2 min)
        # When static ends before video end, bucket is NOT added to end time
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0][0], 2.0)
        self.assertAlmostEqual(result[0][1], 8.0)

    def test_static_ranges_ignores_short_static(self) -> None:
        """static_ranges() ignores static stretches shorter than min_seconds."""
        pairs = [
            (0.0, 10.0),
            (2.0, 0.1),  # static starts
            (3.0, 10.0),  # motion resumes (only 1 second static)
        ]
        with (
            patch("app.quality.motion_map", return_value=pairs),
            patch("app.quality.config.STATIC_THRESHOLD", 0.5),
            patch("app.quality.config.STATIC_MIN_SECONDS", 2.0),
        ):
            result = quality.static_ranges("/fake/path.mp4")

        self.assertEqual(result, [])

    def test_static_ranges_handles_static_at_end(self) -> None:
        """static_ranges() handles static stretch at end of video."""
        pairs = [
            (0.0, 10.0),
            (8.0, 0.1),  # static starts near end
            (10.0, 0.1),  # static continues to end
        ]
        with (
            patch("app.quality.motion_map", return_value=pairs),
            patch("app.quality.config.STATIC_THRESHOLD", 0.5),
            patch("app.quality.config.STATIC_MIN_SECONDS", 2.0),
        ):
            result = quality.static_ranges("/fake/path.mp4")

        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0][0], 8.0)
        self.assertAlmostEqual(result[0][1], 10.0 + 2.0)  # bucket added

    def test_static_ranges_uses_config_defaults(self) -> None:
        """static_ranges() uses config defaults when not overridden."""
        pairs = [(0.0, 10.0), (2.0, 0.1), (4.0, 0.1), (6.0, 10.0)]
        with patch("app.quality.motion_map", return_value=pairs):
            # Just verify it doesn't crash with defaults
            result = quality.static_ranges("/fake/path.mp4")
        # Result depends on config values, just check it's a list
        self.assertIsInstance(result, list)

    def test_static_ranges_custom_threshold(self) -> None:
        """static_ranges() uses custom threshold when provided."""
        pairs = [
            (0.0, 10.0),
            (2.0, 0.5),  # exactly at default threshold
            (4.0, 10.0),
        ]
        with (
            patch("app.quality.motion_map", return_value=pairs),
            patch("app.quality.config.STATIC_THRESHOLD", 0.5),
            patch("app.quality.config.STATIC_MIN_SECONDS", 1.0),
        ):
            # Default threshold 0.5: 0.5 is NOT < 0.5, so no static
            result = quality.static_ranges("/fake/path.mp4", threshold=0.5)
            self.assertEqual(result, [])

            # Custom threshold 1.0: 0.5 < 1.0, so static detected
            result = quality.static_ranges("/fake/path.mp4", threshold=1.0)
            self.assertEqual(len(result), 1)

    def test_static_overlap_no_overlap(self) -> None:
        """static_overlap() returns 0 when clip doesn't overlap static ranges."""
        ranges = [(10.0, 20.0), (30.0, 40.0)]
        result = quality.static_overlap(0.0, 5.0, ranges)
        self.assertEqual(result, 0.0)

    def test_static_overlap_partial_overlap(self) -> None:
        """static_overlap() returns partial overlap duration."""
        ranges = [(10.0, 20.0)]
        # Clip from 15.0 to 25.0 overlaps 15.0-20.0 = 5 seconds
        result = quality.static_overlap(15.0, 25.0, ranges)
        self.assertEqual(result, 5.0)

    def test_static_overlap_full_overlap(self) -> None:
        """static_overlap() returns full clip duration when fully inside static."""
        ranges = [(10.0, 20.0)]
        # Clip from 12.0 to 18.0 fully inside static
        result = quality.static_overlap(12.0, 18.0, ranges)
        self.assertEqual(result, 6.0)

    def test_static_overlap_multiple_ranges(self) -> None:
        """static_overlap() sums overlap across multiple ranges."""
        ranges = [(10.0, 15.0), (20.0, 25.0)]
        # Clip from 12.0 to 22.0 overlaps 12-15 (3s) and 20-22 (2s) = 5s
        result = quality.static_overlap(12.0, 22.0, ranges)
        self.assertEqual(result, 5.0)

    def test_static_overlap_edge_cases(self) -> None:
        """static_overlap() handles edge cases."""
        ranges = [(10.0, 20.0)]
        # Clip exactly at boundary
        self.assertEqual(quality.static_overlap(10.0, 20.0, ranges), 10.0)
        # Clip just touching
        self.assertEqual(quality.static_overlap(20.0, 30.0, ranges), 0.0)
        # Empty ranges
        self.assertEqual(quality.static_overlap(0.0, 10.0, []), 0.0)

    def test_pts_regex(self) -> None:
        """_PTS regex extracts timestamp."""
        match = quality._PTS.search("pts_time:12.345")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(1), "12.345")

    def test_yavg_regex(self) -> None:
        """_YAVG regex extracts YAVG value."""
        match = quality._YAVG.search("lavfi.signalstats.YAVG=42.5")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(1), "42.5")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
