"""Silence envelope : 20 ms RMS frames, 10 ms hop, in dBFS."""

from __future__ import annotations

import unittest

import numpy as np

from app.speech.envelope import LEVEL_FLOOR_DB, envelope_db, silent_runs
from app.speech.model import TranscriptWord
from app.speech.timemap import TimeMap


def tone(
    seconds: float, sr: int = 16000, amp: float = 0.3
) -> np.ndarray[tuple[int, ...], np.dtype[np.float32]]:
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(
    seconds: float, sr: int = 16000
) -> np.ndarray[tuple[int, ...], np.dtype[np.float32]]:
    return np.zeros(int(seconds * sr), dtype=np.float32)


class EnvelopeTests(unittest.TestCase):
    def test_frame_count_and_hop(self) -> None:
        env = envelope_db(silence(1.0), frame_ms=20, hop_ms=10)
        self.assertEqual(len(env), 99)  # 1 + (16000 - 320) // 160

    def test_loud_frame_is_higher_than_silence(self) -> None:
        loud = envelope_db(tone(0.5))
        quiet = envelope_db(silence(0.5))
        self.assertGreater(loud.mean(), quiet.mean() + 40)
        self.assertEqual(quiet.max(), LEVEL_FLOOR_DB)

    def test_silent_runs_found_with_relative_floor(self) -> None:
        audio = np.concatenate([tone(1.0), silence(0.5), tone(1.0)])
        env = envelope_db(audio)
        runs = silent_runs(env, hop_ms=10, silence_db=8.0)
        self.assertEqual(len(runs), 1)
        start, end = runs[0]
        self.assertAlmostEqual(start, 1.0, delta=0.05)
        self.assertAlmostEqual(end, 1.5, delta=0.05)

    def test_quiet_recording_still_detected(self) -> None:
        # a very quiet recording: fixed -45 dBFS would miss this silence
        audio = np.concatenate(
            [tone(1.0, amp=0.0008), silence(0.5), tone(1.0, amp=0.0008)]
        )
        env = envelope_db(audio)
        runs = silent_runs(env, hop_ms=10, silence_db=8.0)
        self.assertEqual(len(runs), 1)

    def test_no_runs_in_continuous_tone(self) -> None:
        env = envelope_db(tone(2.0))
        self.assertEqual(silent_runs(env, hop_ms=10), [])

    def test_uniform_audio_has_no_silence(self) -> None:
        # no dynamic range: p10 + 8 dB would sit above every frame, so the
        # threshold is capped below the median (ruling on the plan's formula)
        env = envelope_db(tone(2.0))
        self.assertGreater(float(np.median(env)), -20)
        self.assertEqual(silent_runs(env, hop_ms=10, silence_db=8.0), [])


if __name__ == "__main__":
    unittest.main()


class TimeMapTests(unittest.TestCase):
    def _tm(self) -> TimeMap:
        # drop [2,3) and [5,5.5) from a 10 s clip
        return TimeMap(
            pieces=[(0.0, 2.0), (3.0, 5.0), (5.5, 10.0)],
            src_duration=10.0,
        )

    def test_out_duration_is_sum_of_pieces(self) -> None:
        tm = self._tm()
        self.assertAlmostEqual(tm.out_duration, 2 + 2 + 4.5)
        self.assertAlmostEqual(tm.removed_s, 1.5)

    def test_inverse_on_kept_ranges(self) -> None:
        tm = self._tm()
        # interiors: exact round trip
        for t in (0.5, 1.3, 1.9, 3.1, 4.9, 5.6, 7.7, 9.9):
            self.assertAlmostEqual(tm.src_of(tm.out_of(t)), t, places=6)
        # joins collapse (two source times share one output time), so only the
        # output->source->output direction is unique there
        for u in (0.0, 2.0, 4.0, 8.5):
            self.assertAlmostEqual(tm.out_of(tm.src_of(u)), u, places=6)

    def test_monotone(self) -> None:
        tm = self._tm()
        outs = [tm.out_of(t) for t in [x / 10 for x in range(101)]]
        self.assertEqual(outs, sorted(outs))

    def test_dropped_range_maps_to_next_piece_start(self) -> None:
        tm = self._tm()
        self.assertAlmostEqual(tm.out_of(2.5), tm.out_of(3.0))

    def test_rejects_overlapping_or_unsorted(self) -> None:
        from app.speech.timemap import TimeMap

        with self.assertRaises(ValueError):
            TimeMap(pieces=[(1.0, 3.0), (2.0, 4.0)], src_duration=10.0)
        with self.assertRaises(ValueError):
            TimeMap(pieces=[(4.0, 5.0), (1.0, 2.0)], src_duration=10.0)
        with self.assertRaises(ValueError):
            TimeMap(pieces=[(1.0, 1.0)], src_duration=10.0)


class CutPlannerTests(unittest.TestCase):
    def _words(self) -> list[TranscriptWord]:
        from app.speech.model import words

        return words(
            [
                {"w": "first.", "s": 0.5, "e": 1.0},
                {"w": "gap", "s": 1.1, "e": 1.4},
                {"w": "inside", "s": 3.0, "e": 3.4},
                {"w": "second.", "s": 3.5, "e": 4.0},
                {"w": "last", "s": 8.0, "e": 8.5},
            ]
        )

    def test_shortens_silences_and_keeps_tail(self) -> None:
        from app.speech.plan_edit import plan

        tm = plan(self._words(), src_duration=12.0)
        # words all kept; only silence dropped
        kept = sum(b - a for a, b in tm.pieces)
        self.assertAlmostEqual(tm.out_duration, kept)
        self.assertGreater(tm.removed_s, 0)
        # the clip end keeps 2.5 s after the last word
        self.assertAlmostEqual(tm.pieces[-1][1], 8.5 + 2.5)

    def test_zero_joins_inside_a_word(self):
        from app.speech.plan_edit import plan

        ws = self._words()
        tm = plan(ws, src_duration=12.0)
        for a, b in tm.pieces:
            for w in ws:
                for edge in (a, b):
                    inside = w["s"] + 0.01 < edge < w["e"] - 0.01
                    self.assertFalse(inside, f"join {edge} inside word {w}")

    def test_sentence_gap_keeps_half_second(self):
        from app.speech.plan_edit import plan, synthetic_env

        # gap between "second." (ends 4.0) and "last" (starts 8.0), as silence
        env = synthetic_env([(4.0, 8.0)], duration=12.0)
        tm = plan(self._words(), src_duration=12.0, env=env)
        edges = [b for _a, b in tm.pieces if b <= 8.0]
        self.assertAlmostEqual(max(edges), 4.0 + 0.5, delta=0.06)

    def test_tiny_removal_is_passthrough(self):
        from app.speech.model import words
        from app.speech.plan_edit import plan

        ws = words([{"w": "a", "s": 0.0, "e": 1.0}, {"w": "b", "s": 1.05, "e": 2.0}])
        tm = plan(ws, src_duration=2.0, min_removal=0.02)
        self.assertEqual(tm.pieces, [(0.0, 2.0)])

    def test_cut_params_are_configurable(self):
        from app.speech.plan_edit import plan

        tm = plan(self._words(), src_duration=12.0, pad_end=0.2, tail=1.0)
        self.assertAlmostEqual(tm.pieces[-1][1], 8.5 + 1.0)


class FillerTests(unittest.TestCase):
    def _plan_fillers(
        self, raw: list[dict[str, object]], **kw: object
    ) -> tuple[TimeMap, list[TranscriptWord]]:
        from app.speech.model import words
        from app.speech.plan_edit import plan_fillers

        return plan_fillers(
            words(raw),  # type: ignore[arg-type]
            src_duration=kw.pop("src_duration", 10.0),  # type: ignore[arg-type]
            **kw,  # type: ignore[arg-type]
        )

    def _raw(self) -> list[dict[str, object]]:
        return [
            {"w": "Hello", "s": 0.0, "e": 0.4},
            {"w": "um", "s": 0.55, "e": 0.8},
            {"w": "this", "s": 0.9, "e": 1.2},
            {"w": "like", "s": 1.3, "e": 1.5},
            {"w": "works", "s": 1.6, "e": 2.0},
            {"w": "uh", "s": 2.2, "e": 2.4},
            {"w": "great.", "s": 2.6, "e": 3.0},
        ]

    def test_removes_safe_fillers_only(self) -> None:
        tm, marked = self._plan_fillers(self._raw(), fillers={"um", "uh"})
        removed = [w["w"] for w in marked if w.get("k") == "filler"]
        self.assertEqual(removed, ["um", "uh"])
        self.assertGreater(tm.removed_s, 0)

    def test_lexical_like_is_never_removed(self) -> None:
        _tm, marked = self._plan_fillers(self._raw(), fillers={"um", "uh", "like"})
        kept = [w["w"] for w in marked if w.get("k") != "filler"]
        self.assertIn("like", kept)

    def test_never_first_or_last_word(self) -> None:
        raw = [{"w": "um", "s": 0.0, "e": 0.3}, {"w": "yes", "s": 0.4, "e": 0.8}]
        _tm, marked = self._plan_fillers(raw, fillers={"um"})
        self.assertNotEqual(marked[0].get("k"), "filler")

    def test_no_two_removals_within_0_4s(self) -> None:
        raw = [
            {"w": "a", "s": 0.0, "e": 0.4},
            {"w": "um", "s": 0.55, "e": 0.75},
            {"w": "uh", "s": 0.9, "e": 1.05},
            {"w": "b", "s": 1.35, "e": 1.8},
        ]
        _tm, marked = self._plan_fillers(raw, fillers={"um", "uh"})
        removed = [w for w in marked if w.get("k") == "filler"]
        self.assertEqual(len(removed), 1)

    def test_needs_silence_on_one_side(self) -> None:
        # glued on both sides (< 0.12 s each): removing it would be a stutter
        raw = [
            {"w": "a", "s": 0.0, "e": 1.0},
            {"w": "um", "s": 1.05, "e": 1.5},
            {"w": "b", "s": 1.55, "e": 2.0},
            {"w": "c", "s": 2.5, "e": 3.0},
        ]
        _tm, marked = self._plan_fillers(raw, fillers={"um"})
        self.assertNotEqual(marked[1].get("k"), "filler")

    def test_disabled_returns_all_speech(self) -> None:
        tm, marked = self._plan_fillers(self._raw(), fillers=set())
        self.assertEqual(tm.pieces, [(0.0, 10.0)])
        self.assertTrue(all(w.get("k") != "filler" for w in marked))
