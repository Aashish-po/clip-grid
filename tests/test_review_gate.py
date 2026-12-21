"""Unit tests for UN-06 (review gate) and UN-07 (quorum arbitration).

Runs with a stubbed reviewer; no AI key, no network. Frame-dependent tests use the
10 s fixture and are skipped when ffmpeg is not on PATH.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app import config
from app.understand import judges, vision

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "10s.mp4"


def _needs_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _answer(n: int, first: int = 0, keep: bool = True) -> str:
    return json.dumps(
        [{"index": first + i, "keep": keep, "reason": "ok"} for i in range(n)]
    )


class DisjointnessTests(unittest.TestCase):
    def test_transcript_judge_takes_no_other_channel(self) -> None:
        """Each judge sees one channel only: the transcript judge's inputs are its own."""
        import inspect

        params = set(inspect.signature(judges.judge_transcript).parameters)
        self.assertEqual(params, {"picked", "confidence"})
        audio_params = set(inspect.signature(judges.judge_audio).parameters)
        self.assertEqual(audio_params, {"events", "start", "end"})
        visual_params = set(inspect.signature(judges.judge_visual).parameters)
        self.assertEqual(visual_params, {"review"})

    def test_audio_sentinel_never_reaches_transcript_reason(self) -> None:
        sentinel = 0.987654
        events = {
            "per_second": [
                {"t": 1, "scores": {"laughter": sentinel}},
                {"t": 2, "scores": {"laughter": sentinel}},
            ]
        }
        audio = judges.judge_audio(events, 0.0, 10.0)
        transcript = judges.judge_transcript(True)
        self.assertIn("laughter", audio["reason"])
        self.assertNotIn(str(sentinel), json.dumps(transcript))
        self.assertNotIn("laughter", json.dumps(transcript))


class TruthTableTests(unittest.TestCase):
    """The 8 rows of plan 04 section 4.3, N = 3, q = 2."""

    ROWS: tuple[tuple[bool, bool, bool, bool], ...] = (
        # (transcript, audio, visual, promoted)
        (False, False, False, False),
        (False, False, True, False),
        (False, True, False, False),
        (False, True, True, True),
        (True, False, False, False),
        (True, False, True, True),
        (True, True, False, True),
        (True, True, True, True),
    )

    def test_all_eight_rows(self) -> None:
        for t, a, v, want in self.ROWS:
            verdicts = [
                {"channel": "transcript", "available": True, "pass": t},
                {"channel": "audio", "available": True, "pass": a},
                {"channel": "visual", "available": True, "pass": v},
            ]
            got = judges.arbitrate(verdicts, 2, 2)
            self.assertEqual(got["promoted"], want, (t, a, v, got))
            self.assertEqual(got["of"], 3)
            self.assertEqual(got["required"], 2)
            self.assertFalse(got["degraded"])

    def test_q1_any_yes_is_enough(self) -> None:
        verdicts = [
            {"channel": "transcript", "available": True, "pass": False},
            {"channel": "audio", "available": True, "pass": False},
            {"channel": "visual", "available": True, "pass": True},
        ]
        self.assertTrue(judges.arbitrate(verdicts, 1, 2)["promoted"])

    def test_fewer_channels_than_min_degrades_to_todays_decision(self) -> None:
        """An absent channel is not a no: with too few channels the arbiter does not vote."""
        verdicts = [
            {"channel": "transcript", "available": True, "pass": True},
            {"channel": "audio", "available": False, "pass": False},
            {"channel": "visual", "available": False, "pass": False},
        ]
        got = judges.arbitrate(verdicts, 2, 2)
        self.assertTrue(got["promoted"])
        self.assertTrue(got["degraded"])
        self.assertEqual(got["of"], 1)

    def test_transcript_plus_one_policy(self) -> None:
        visual_only = [
            {"channel": "transcript", "available": True, "pass": False},
            {"channel": "audio", "available": True, "pass": False},
            {"channel": "visual", "available": True, "pass": True},
        ]
        self.assertFalse(judges.arbitrate(visual_only, "transcript+1", 2)["promoted"])
        with_transcript = [
            {"channel": "transcript", "available": True, "pass": True},
            {"channel": "audio", "available": True, "pass": False},
            {"channel": "visual", "available": True, "pass": True},
        ]
        self.assertTrue(
            judges.arbitrate(with_transcript, "transcript+1", 2)["promoted"]
        )

    def test_missing_channel_absent_never_counts_as_no(self) -> None:
        verdicts = [
            {"channel": "transcript", "available": True, "pass": True},
            {"channel": "audio", "available": True, "pass": True},
            {"channel": "visual", "available": False, "pass": False},
        ]
        got = judges.arbitrate(verdicts, 2, 2)
        self.assertTrue(got["promoted"])
        self.assertEqual(got["of"], 2)
        self.assertFalse(got["degraded"])


class AudioJudgeTests(unittest.TestCase):
    def test_no_events_is_absent(self) -> None:
        got = judges.judge_audio(None, 0.0, 10.0)
        self.assertFalse(got["available"])
        self.assertFalse(got["pass"])

    def test_two_seconds_of_laughter_passes(self) -> None:
        events = {
            "per_second": [
                {"t": 1, "scores": {"laughter": 0.4}},
                {"t": 2, "scores": {"laughter": 0.4}},
                {"t": 3, "scores": {"laughter": 0.0}},
            ]
        }
        self.assertTrue(judges.judge_audio(events, 0.0, 10.0)["pass"])
        self.assertFalse(judges.judge_audio(events, 3.0, 10.0)["pass"])

    def test_single_second_does_not_pass(self) -> None:
        events = {"per_second": [{"t": 1, "scores": {"laughter": 0.9}}]}
        self.assertFalse(judges.judge_audio(events, 0.0, 10.0)["pass"])

    def test_music_alone_is_a_bed_not_an_event(self) -> None:
        events = {"per_second": [{"t": t, "scores": {"music": 0.9}} for t in range(5)]}
        self.assertFalse(judges.judge_audio(events, 0.0, 10.0)["pass"])


class VisualJudgeTests(unittest.TestCase):
    def test_no_review_is_absent(self) -> None:
        self.assertFalse(judges.judge_visual(None)["available"])

    def test_needs_both_passes_and_coverage(self) -> None:
        self.assertTrue(
            judges.judge_visual({"promoted": True, "closed": True, "coverage": 0.95})[
                "pass"
            ]
        )
        self.assertFalse(
            judges.judge_visual({"promoted": True, "closed": False, "coverage": 0.95})[
                "pass"
            ]
        )


class VisionFlagTests(unittest.TestCase):
    def test_flag_off_promotes_without_ffmpeg(self) -> None:
        old = config.VISION_REVIEW
        config.VISION_REVIEW = False
        try:
            got = vision.review_clip(Path("missing.mp4"), Path("."), duration=10.0)
        finally:
            config.VISION_REVIEW = old
        self.assertTrue(got["promoted"])
        self.assertIn("review off", got["limitations"])

    def test_flag_off_makes_zero_provider_calls(self) -> None:
        """CLIPGRID_VISION_REVIEW=0 -> no ai.see call and no frame build (counter assertion)."""
        from unittest.mock import patch

        from app import ai

        old = config.VISION_REVIEW
        config.VISION_REVIEW = False
        calls: list[str] = []

        def counting(*a: Any, **kw: Any) -> Any:
            calls.append("see")
            return "", 0, 0

        try:
            with patch.object(ai, "see", side_effect=counting):
                got = vision.fire_review(Path("missing.mp4"), Path("."), duration=10.0)
        finally:
            config.VISION_REVIEW = old
        self.assertTrue(got["promoted"])
        self.assertEqual(calls, [])

    def test_cost_is_recorded_as_review_purpose(self) -> None:
        """A reviewer call's tokens land in usage under purpose `review`."""
        from unittest.mock import patch

        from app import ai, usage

        recorded: list[tuple[int, int, str]] = []

        def fake_see(prompt: str, image: bytes, timeout: float | None = None):
            return _answer(20 if "contact sheets" in prompt else 7), 100, 50

        def fake_record(sent: int, wrote: int, purpose: str) -> None:
            recorded.append((sent, wrote, purpose))

        old = config.VISION_REVIEW
        config.VISION_REVIEW = False
        try:
            with (
                patch.object(ai, "see", side_effect=fake_see),
                patch.object(usage, "record", side_effect=fake_record),
            ):
                # review_clip with flag off makes no calls; the reviewer path is exercised
                # through _ask directly so the purpose is asserted without a model
                vision._ask(Path(__file__), "question")
        finally:
            config.VISION_REVIEW = old
        self.assertEqual(recorded, [(100, 50, "review")])


@unittest.skipUnless(_needs_ffmpeg(), "ffmpeg/ffprobe not on PATH")
class GateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clip = self.tmp / "in" / "10s.mp4"
        self.clip.parent.mkdir()
        shutil.copyfile(FIXTURE, self.clip)
        self.job = self.tmp / "job"
        self.job.mkdir()
        self._old = (config.VISION_REVIEW, config.FONTS_DIR)
        config.VISION_REVIEW = True
        config.FONTS_DIR = ROOT / "app" / "fonts"

    def tearDown(self) -> None:
        config.VISION_REVIEW, config.FONTS_DIR = self._old
        self._tmp.cleanup()

    def _reviewer(self, wanted: int, keep: bool = True) -> Any:
        calls: list[int] = []

        def review(path: Path, question: str) -> str:
            calls.append(len(calls))
            # pass 1 sheets have 20 tiles; close pass reads 7 frames
            n = 20 if "contact sheets" in question else 7
            return _answer(n, first=0, keep=keep)

        review.calls = calls  # type: ignore[attr-defined]
        return review

    def test_full_coverage_two_passes_promote(self) -> None:
        got = vision.review_clip(
            self.clip, self.job, duration=10.0, review=self._reviewer(20)
        )
        self.assertTrue(got["promoted"])
        self.assertTrue(got["closed"])
        self.assertEqual(got["coverage"], 1.0)

    def test_17_of_20_verdicts_cannot_pass(self) -> None:
        """The load-bearing adversarial case: approve everything, but only see 17 of 20."""

        def partial(path: Path, question: str) -> str:
            n = 17 if "contact sheets" in question else 7
            return _answer(n, keep=True)

        got = vision.review_clip(self.clip, self.job, duration=10.0, review=partial)
        self.assertFalse(got["promoted"])
        self.assertLess(got["coverage"], 0.9)

    def test_malformed_json_counts_as_unopened(self) -> None:
        got = vision.review_clip(
            self.clip, self.job, duration=10.0, review=lambda p, q: "not json at all"
        )
        self.assertFalse(got["promoted"])
        self.assertEqual(got["coverage"], 0.0)

    def test_empty_answer_counts_as_unopened(self) -> None:
        got = vision.review_clip(
            self.clip, self.job, duration=10.0, review=lambda p, q: None
        )
        self.assertFalse(got["promoted"])
        self.assertEqual(got["coverage"], 0.0)

    def test_pass_one_rejection_stays_rejected(self) -> None:
        got = vision.review_clip(
            self.clip,
            self.job,
            duration=10.0,
            review=lambda p, q: _answer(20 if "contact sheets" in q else 7, keep=False),
        )
        self.assertFalse(got["promoted"])
        self.assertFalse(got["closed"])

    def test_close_pass_failure_rejects(self) -> None:
        def fail_close(path: Path, question: str) -> str:
            if "contact sheets" in question:
                return _answer(20, keep=True)
            return _answer(7, keep=False)

        got = vision.review_clip(self.clip, self.job, duration=10.0, review=fail_close)
        self.assertFalse(got["promoted"])
        self.assertTrue(got["closed"])

    def test_sheets_are_under_the_job_dir_and_manifest_matches(self) -> None:
        vision.review_clip(
            self.clip, self.job, duration=10.0, review=self._reviewer(20)
        )
        manifest = json.loads((self.job / "frames.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sampled"], 20)
        self.assertEqual(manifest["opened"], 20)
        self.assertEqual(manifest["coverage"], 1.0)
        for sheet in manifest["sheets"]:
            self.assertTrue((self.job / sheet["path"]).is_file())

    def test_parse_ignores_out_of_range_and_duplicates(self) -> None:
        said = json.dumps(
            [
                {"index": 0, "keep": True, "reason": "a"},
                {"index": 0, "keep": False, "reason": "dup"},
                {"index": 99, "keep": True, "reason": "out of range"},
                {"index": "x", "keep": True, "reason": "bad"},
            ]
        )
        got = vision._parse(said, 20)
        self.assertEqual(list(got), [0])
        self.assertTrue(got[0]["keep"])


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
