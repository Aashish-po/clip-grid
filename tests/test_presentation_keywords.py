"""Tests for app/presentation/keywords.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.presentation import keywords


def _word(w: str, s: float = 0.0, e: float | None = None) -> dict[str, Any]:
    return {"w": w, "s": s, "e": e if e is not None else s + 1.0}


class KeywordsTests(unittest.TestCase):
    def test_digit_is_keyword(self) -> None:
        words = [{"w": "100", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertIn("100", kw)

    def test_trailing_exclam_is_keyword(self) -> None:
        words = [{"w": "wow!", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertIn("wow", kw)

    def test_trailing_question_is_keyword(self) -> None:
        words = [{"w": "really?", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertIn("really", kw)

    def test_minus4_nonstopword_is_keyword(self) -> None:
        words = [{"w": "funny", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertIn("funny", kw)

    def test_stopword_not_keyword(self) -> None:
        words = [{"w": "the", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertNotIn("the", kw)

    def test_stopword_minus4_ignored(self) -> None:
        # "that" has 4 letters and is a stopword → not selected
        words = [{"w": "that", "s": 0.0, "e": 1.0}]
        kw = keywords.keywords(words)
        self.assertNotIn("that", kw)

    def test_empty_input(self) -> None:
        self.assertEqual(keywords.keywords([]), set())

    def test_cap_60_percent(self) -> None:
        # 6 words → max 3 highlighted (6 * 0.6 = 3.6 → 3)
        words = [
            _word(w, 0.0, 1.0)
            for w in ["biggest", "loud", "funny", "laugh", "hey", "now"]
        ]
        kw = keywords.keywords(words)
        self.assertLessEqual(len(kw), 3)
        # The 3 longest should be selected
        self.assertEqual(kw, {"biggest", "funny", "laugh"})

    def test_61_percent_over_cap(self) -> None:
        # 5 words → max 3 (5 * 0.6 = 3.0 → 3)
        words = [_word(w, 0.0, 1.0) for w in ["big", "loud", "fun", "hey", "now"]]
        kw = keywords.keywords(words)
        self.assertLessEqual(len(kw), 3)

    def test_7_words_6_pct(self) -> None:
        # 7 words → max 4 (7 * 0.6 = 4.2 → 4)
        words = [
            _word(w, 0.0, 1.0)
            for w in ["big", "loud", "fun", "laugh", "hey", "now", "wow"]
        ]
        kw = keywords.keywords(words)
        self.assertLessEqual(len(kw), 4)


if __name__ == "__main__":
    unittest.main()
