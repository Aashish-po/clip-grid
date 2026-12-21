"""Unit tests for app/understand/audio_events.py - YAMNet events, hysteresis, determinism.

Model-dependent tests are skipped with a clear message when the YAMNet
file is not downloaded (python -m app.fetch_model yamnet).
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import numpy as np

from app import fetch_model
from app.understand import audio_events as ae

ROOT = Path(__file__).resolve().parent.parent


def _model() -> bool:
    return fetch_model.yamnet_ready()


class ClassMapTests(unittest.TestCase):
    def test_class_map_has_six_valid_indices(self) -> None:
        """The committed map resolves exactly the six targets to indices in 0..520."""
        data = json.loads(
            (ROOT / "tests" / "fixtures" / "yamnet_class_map.json").read_text(
                encoding="utf-8"
            )
        )
        got = ae.class_indices()
        self.assertEqual(set(got), set(ae.TARGETS))
        for name, idx in got.items():
            self.assertIsInstance(idx, int)
            self.assertTrue(0 <= idx < 521, f"{name}={idx}")
        self.assertEqual(data["classes"]["laughter"], got["laughter"])


class HysteresisTests(unittest.TestCase):
    def test_two_consecutive_seconds_start(self) -> None:
        """One crossing is noise; the event starts on the second consecutive second."""
        self.assertEqual(ae.event_runs([0.9, 0.0, 0.0], 0.30, 0.25), [])
        self.assertEqual(ae.event_runs([0.9, 0.9, 0.0], 0.30, 0.25), [(0, 2)])
        self.assertEqual(ae.event_runs([0.9, 0.9, 0.9], 0.30, 0.25), [(0, 3)])

    def test_single_second_below_offset_ends(self) -> None:
        series = [0.4, 0.4, 0.4, 0.1, 0.4, 0.4]
        self.assertEqual(ae.event_runs(series, 0.30, 0.25), [(0, 3), (4, 6)])

    def test_between_offset_and_onset_holds(self) -> None:
        """0.27 is neither low enough to end nor high enough to start: the event holds."""
        series = [0.4, 0.4, 0.27, 0.27, 0.1]
        self.assertEqual(ae.event_runs(series, 0.30, 0.25), [(0, 4)])

    def test_alternating_flicker_never_starts(self) -> None:
        series = [0.9, 0.0] * 10
        self.assertEqual(ae.event_runs(series, 0.30, 0.25), [])

    def test_run_at_end_is_closed(self) -> None:
        self.assertEqual(ae.event_runs([0.0, 0.5, 0.5], 0.30, 0.25), [(1, 3)])

    def test_gate_zeroes_outside_events(self) -> None:
        gated = ae.gate([0.9, 0.9, 0.1], 0.30, 0.25)
        self.assertEqual(gated, [0.9, 0.9, 0.0])

    def test_no_run_shorter_than_two_seconds(self) -> None:
        for series in ([0.5, 0.5, 0.0], [0.0, 0.5, 0.5], [0.5, 0.5]):
            for a, b in ae.event_runs(series, 0.30, 0.25):
                self.assertGreaterEqual(b - a, 2)


class AggregationTests(unittest.TestCase):
    def test_per_second_is_max_over_frame_centres(self) -> None:
        """Frame i's centre is (i*hop + win/2)/sr: frame 0 lands in second 0, frame 2 in second 1."""
        scores = np.zeros((4, 521), dtype=np.float32)
        scores[0, 13] = 0.2
        scores[1, 13] = 0.7  # centre 0.78 s -> second 0
        scores[2, 13] = 0.4  # centre 1.26 s -> second 1
        got = ae.per_second_max(scores, ae.class_indices(), 2)
        self.assertAlmostEqual(got[0]["laughter"], 0.7, places=6)
        self.assertAlmostEqual(got[1]["laughter"], 0.4, places=6)
        self.assertEqual(set(got[0]), set(ae.TARGETS))

    def test_empty_audio_has_no_seconds(self) -> None:
        ev = ae.detect(np.zeros(0, dtype=np.float32))
        self.assertEqual(ev["per_second"], [])
        self.assertEqual(ev["model"], "yamnet")
        self.assertEqual(ev["version"], ae.VERSION)


@unittest.skipUnless(
    _model(), "YAMNet not downloaded: python -m app.fetch_model yamnet"
)
class ModelTests(unittest.TestCase):
    def test_silence_gives_near_zero_for_all_six(self) -> None:
        ev = ae.detect(np.zeros(16000 * 3, dtype=np.float32))
        self.assertEqual(len(ev["per_second"]), 3)
        for row in ev["per_second"]:
            self.assertEqual(set(row["scores"]), set(ae.TARGETS))
            for name, score in row["scores"].items():
                self.assertLess(score, 0.01, f"{name} on silence: {score}")

    def test_deterministic_to_six_dp(self) -> None:
        rng = np.random.default_rng(7)
        audio = rng.standard_normal(16000 * 4).astype(np.float32) * 0.1
        first, second = ae.detect(audio), ae.detect(audio)
        for a, b in zip(first["per_second"], second["per_second"]):
            for name in ae.TARGETS:
                self.assertEqual(
                    round(a["scores"][name], 6), round(b["scores"][name], 6)
                )

    def test_scores_in_unit_range(self) -> None:
        ev = ae.detect(np.zeros(16000, dtype=np.float32))
        for row in ev["per_second"]:
            for score in row["scores"].values():
                self.assertTrue(0.0 <= score <= 1.0)

    def test_chunked_run_matches_one_run(self) -> None:
        """The CHUNK_S split must not change a single frame score."""
        rng = np.random.default_rng(2)
        audio = rng.standard_normal(16000 * 12).astype(np.float32) * 0.1
        whole = ae.frame_scores(audio)
        old = ae.CHUNK_S
        ae.CHUNK_S = 4
        try:
            chunked = ae.frame_scores(audio)
        finally:
            ae.CHUNK_S = old
        self.assertEqual(whole.shape, chunked.shape)
        self.assertTrue(np.allclose(whole, chunked, atol=1e-6))


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
