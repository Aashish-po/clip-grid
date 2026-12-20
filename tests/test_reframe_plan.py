"""Camera plan assembly and confidence."""

from __future__ import annotations

import unittest

from app.reframe.plan import FRAME_KEYS, CameraPlan, confidence, static_plan


def _detection_rate(hits: int, total: int) -> float:
    return hits / total if total else 0.0


class PlanTests(unittest.TestCase):
    def test_confidence_is_bounded(self) -> None:
        self.assertEqual(
            confidence(detection_rate=0.0, mean_track_len=0.0, separation=0.0), 0.0
        )
        self.assertLessEqual(
            confidence(detection_rate=1.0, mean_track_len=99.0, separation=9.0), 1.0
        )

    def test_confidence_rises_with_signals(self) -> None:
        low = confidence(detection_rate=0.3, mean_track_len=5.0, separation=0.2)
        high = confidence(detection_rate=0.9, mean_track_len=40.0, separation=2.0)
        self.assertLess(low, high)

    def test_below_threshold_is_static(self) -> None:
        plan = CameraPlan(
            version=1,
            fps=30.0,
            n_frames=3,
            source_w=1920,
            source_h=1080,
            detector="yunet",
            confidence=0.4,
            cuts=[],
            speakers=[],
            frames=[],
            limitations=[],
        ).finalize()
        self.assertEqual(plan["limitations"], ["low confidence: static fallback"])
        self.assertTrue(all(f["mode"] == "static" for f in plan["frames"]))
        self.assertEqual(len(plan["frames"]), 3)

    def test_no_faces_is_static_but_valid(self) -> None:
        plan = static_plan(
            fps=30.0, n_frames=2, source_w=1080, source_h=1920, reason="no faces"
        )
        self.assertEqual(plan["confidence"], 0.0)
        self.assertEqual(plan["frames"][0]["mode"], "static")
        self.assertEqual(plan["frames"][0]["zoom"], 1.0)
        self.assertIn("no faces", plan["limitations"])

    def test_frame_keys_match_schema(self) -> None:
        plan = static_plan(
            fps=30.0, n_frames=1, source_w=1080, source_h=1920, reason="x"
        )
        self.assertLessEqual(set(plan["frames"][0]), set(FRAME_KEYS))

    def test_detection_rate_helper(self) -> None:
        self.assertEqual(_detection_rate(3, 4), 0.75)
        self.assertEqual(_detection_rate(0, 0), 0.0)


if __name__ == "__main__":
    unittest.main()
