"""Mezzanine edit builder: pieces -> ffmpeg argv."""

from __future__ import annotations

import unittest

from app.speech.edit import build_edit
from app.speech.timemap import TimeMap


def _tm(pieces: list[tuple[float, float]], dur: float = 60.0) -> TimeMap:
    return TimeMap(pieces=pieces, src_duration=dur)


class EditTests(unittest.TestCase):
    def test_single_piece_is_a_copy(self) -> None:
        argv = build_edit(_tm([(0.0, 60.0)]), "in.mp4", "out.mp4")
        self.assertIn("-c", argv)
        self.assertEqual(argv[argv.index("-c") + 1], "copy")

    def test_multi_piece_trims_and_concats_both_streams(self) -> None:
        argv = build_edit(_tm([(0.0, 10.0), (12.0, 20.0)]), "in.mp4", "out.mp4")
        graph = argv[argv.index("-filter_complex") + 1]
        self.assertIn("trim=start=0.0:end=10.0", graph)
        self.assertIn("atrim=start=0.0:end=10.0", graph)
        self.assertIn("trim=start=12.0:end=20.0", graph)
        self.assertIn("concat=n=2:v=1:a=1", graph)

    def test_fades_at_48k_are_288_samples(self) -> None:
        # 6 ms at 48 kHz; afade needs the duration, not the sample count
        argv = build_edit(_tm([(0.0, 5.0), (10.0, 15.0)]), "in.mp4", "out.mp4")
        graph = argv[argv.index("-filter_complex") + 1]
        self.assertEqual(graph.count("afade=t=in:d=0.006"), 2)
        self.assertEqual(graph.count("afade=t=out:st="), 2)
        self.assertEqual(graph.count(":d=0.006"), 4)

    def test_no_video_fade(self) -> None:
        argv = build_edit(_tm([(0.0, 5.0), (10.0, 15.0)]), "in.mp4", "out.mp4")
        graph = argv[argv.index("-filter_complex") + 1]
        self.assertNotIn(
            "[0:v]", graph.split("afade")[1]
        )  # fades only on the audio chain

    def test_near_lossless_encode_settings(self) -> None:
        argv = build_edit(_tm([(0.0, 5.0), (10.0, 15.0)]), "in.mp4", "out.mp4")
        joined = " ".join(argv)
        self.assertIn("libx264", joined)
        self.assertIn("-crf 16", joined)
        self.assertIn("pcm_s16le", joined)

    def test_always_short_tmp_path(self) -> None:
        argv = build_edit(_tm([(0.0, 5.0), (10.0, 15.0)]), "in.mp4", "out.mp4")
        self.assertEqual(argv[argv.index("-i") + 1], "in.mp4")
        self.assertEqual(argv[-1], "out.mp4")

    def test_40_piece_plan_stays_under_windows_argv_limit(self) -> None:
        pieces = [(i * 2.0, i * 2.0 + 1.5) for i in range(40)]
        argv = build_edit(_tm(pieces, dur=80.0), "in.mp4", "out.mp4")
        self.assertLess(len(argv[argv.index("-filter_complex") + 1]), 8000)


if __name__ == "__main__":
    unittest.main()
