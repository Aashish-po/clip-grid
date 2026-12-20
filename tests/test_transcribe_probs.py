"""Per-word confidence : p attached when the runtime exposes it."""

from __future__ import annotations

import unittest

from app.transcribe import _words


class WordProbTests(unittest.TestCase):
    def test_no_probs_gives_none(self) -> None:
        out = _words(["▁hello", "▁world"], [0.0, 1.0], 0, 32000)
        self.assertEqual([w["p"] for w in out], [None, None])
        self.assertEqual([w["w"] for w in out], ["hello", "world"])

    def test_probs_attached_per_word(self) -> None:
        out = _words(["▁hello", "▁world"], [0.0, 1.0], 0, 32000, probs=[0.9, 0.4])
        self.assertAlmostEqual(out[0]["p"], 0.9)
        self.assertAlmostEqual(out[1]["p"], 0.4)

    def test_multi_token_word_takes_min(self) -> None:
        # "hi" split as "h" + "i" inside one word: the weakest token wins
        out = _words(["▁h", "i"], [0.0, 0.1], 0, 32000, probs=[0.9, 0.3])
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0]["p"], 0.3)

    def test_short_probs_list_does_not_crash(self) -> None:
        out = _words(["▁a", "▁b"], [0.0, 1.0], 0, 32000, probs=[0.5])
        self.assertAlmostEqual(out[0]["p"], 0.5)
        # unknown confidence is None; consumers treat None as 1.0
        self.assertIsNone(out[1]["p"])


if __name__ == "__main__":
    unittest.main()
