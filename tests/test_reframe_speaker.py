"""Active-speaker inference state machine."""

from __future__ import annotations

import unittest

from app.reframe.speaker import BoxMean, SpeakerSelector, mouth_score


class SpeakerTests(unittest.TestCase):
    def _run(
        self,
        sel: SpeakerSelector,
        steps: list[tuple[float, dict[str, float], bool]],
    ) -> str | None:
        """steps: (t, scores, audio_cue) -> last selected id."""
        out = None
        for t, scores, cue in steps:
            out = sel.update(t, scores, audio_cue=cue)
        return out

    def test_acquires_leader(self) -> None:
        sel = SpeakerSelector()
        self.assertEqual(sel.update(0.0, {"a": 0.5, "b": 0.1}), "a")

    def test_stays_on_incumbent_below_ratio(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.5, "b": 0.1})
        out = self._run(
            sel, [(t / 10, {"a": 0.5, "b": 0.55}, False) for t in range(1, 30)]
        )
        self.assertEqual(out, "a")

    def test_switches_after_sustained_challenge(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.5, "b": 0.1})
        steps = [(t / 10, {"a": 0.3, "b": 0.9}, False) for t in range(1, 15)]
        self.assertEqual(self._run(sel, steps), "b")

    def test_short_blip_does_not_switch(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.5, "b": 0.1})
        steps = [(0.1, {"a": 0.3, "b": 0.9}, False), (0.2, {"a": 0.3, "b": 0.9}, False)]
        steps += [(t / 10, {"a": 0.5, "b": 0.1}, False) for t in range(3, 15)]
        self.assertEqual(self._run(sel, steps), "a")

    def test_audio_cue_relaxes_threshold_and_sustain(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.5, "b": 0.1})
        # 1.1x ratio, sustained 0.2 s: not enough without a cue, enough with one
        steps = [(t / 10, {"a": 0.5, "b": 0.56}, False) for t in range(1, 25)]
        self.assertEqual(self._run(sel, steps), "a")
        sel2 = SpeakerSelector()
        sel2.update(0.0, {"a": 0.5, "b": 0.1})
        steps = [(t / 10, {"a": 0.5, "b": 0.56}, True) for t in range(1, 25)]
        self.assertEqual(self._run(sel2, steps), "b")

    def test_hold_down_after_switch(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.5, "b": 0.1})
        self._run(sel, [(t / 10, {"a": 0.3, "b": 0.9}, False) for t in range(1, 15)])
        # the switch happened at t=1.0; a now dominates but is held until 2.5
        out = self._run(
            sel, [(t / 10, {"a": 0.9, "b": 0.1}, False) for t in range(15, 25)]
        )
        self.assertEqual(out, "b")
        # after the 1.5 s hold-down it switches back
        out = self._run(
            sel, [(t / 10, {"a": 0.9, "b": 0.1}, False) for t in range(25, 30)]
        )
        self.assertEqual(out, "a")

    def test_absolute_margin_blocks_tiny_scores(self) -> None:
        sel = SpeakerSelector()
        sel.update(0.0, {"a": 0.001, "b": 0.0})
        # 0.00135x ratio pass but +0.003 absolute margin fails
        steps = [(t / 10, {"a": 0.001, "b": 0.0014}, False) for t in range(1, 25)]
        self.assertEqual(self._run(sel, steps), "a")

    def test_mouth_score_subtracts_reference(self) -> None:
        self.assertAlmostEqual(mouth_score(0.10, 0.05), 0.10 - 0.8 * 0.05)
        # global motion (both patches move) is mostly cancelled
        self.assertLess(mouth_score(0.10, 0.10), 0.03)

    def test_box_mean_window(self) -> None:
        bm = BoxMean(fps=10, seconds=0.6)
        vals = [bm.push(v) for v in range(1, 9)]
        self.assertEqual(len(vals), 8)
        self.assertAlmostEqual(vals[-1], sum(range(3, 9)) / 6)


if __name__ == "__main__":
    unittest.main()
