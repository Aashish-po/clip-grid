"""Tests for app/presentation/grouping.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.presentation import grouping


def _word(w: str, s: float, e: float | None = None) -> dict[str, Any]:
    return {"w": w, "s": s, "e": e if e is not None else s + 0.4}


class GroupingTests(unittest.TestCase):
    def test_word_mode(self) -> None:
        words = [_word("one", 0.0), _word("two", 0.5), _word("three", 1.0)]
        g = grouping.group(words, mode="word")
        self.assertEqual(len(g), 3)
        self.assertEqual(
            [[str(x["w"]) for x in grp] for grp in g], [["one"], ["two"], ["three"]]
        )

    def test_phrase_mode_breaks_on_max_words(self) -> None:
        words = [
            _word("one", 0.0),
            _word("two", 0.5),
            _word("three", 1.0),
            _word("four", 1.5),
        ]
        g = grouping.group(words, mode="phrase", max_words=2)
        self.assertEqual(len(g), 2)
        self.assertEqual(len(g[0]), 2)
        self.assertEqual(len(g[1]), 2)

    def test_phrase_mode_breaks_on_max_chars(self) -> None:
        words = [_word("supercalifragilistic", 0.0), _word("expialidocious", 0.5)]
        g = grouping.group(words, mode="phrase", max_chars=10)
        self.assertEqual(len(g), 2)

    def test_phrase_mode_breaks_on_gap(self) -> None:
        words = [
            _word("one", 0.0, 0.2),
            _word("two", 0.5, 0.7),
            _word("three", 1.3, 1.5),
        ]
        g = grouping.group(words, mode="phrase", gap_s=0.5)
        self.assertEqual(len(g), 2)

    def test_phrase_mode_breaks_on_terminal(self) -> None:
        words = [_word("hello", 0.0), _word("world.", 0.5), _word("next", 1.0)]
        g = grouping.group(words, mode="phrase")
        self.assertEqual(len(g), 2)

    def test_orphan_guard_carries_and(self) -> None:
        words = [
            _word("one", 0.0),
            _word("two", 0.5),
            _word("three", 1.0),
            _word("and", 1.5),
        ]
        g = grouping.group(words, mode="phrase", max_words=3, max_chars=16, gap_s=0.5)
        # "and" is a function word; it should carry into the previous group
        # because the group already satisfies size rules (3 words) and 3+1 chars <= 16+6
        self.assertEqual(len(g), 1)
        self.assertEqual([str(x["w"]) for x in g[0]], ["one", "two", "three", "and"])

    def test_orphan_guard_does_not_bust_chars(self) -> None:
        # "and" pushes chars past 16+6 (20 + 3 = 23 > 22), so a new group opens
        words = [_word("superlongwordtwentyx", 0.0), _word("and", 0.5)]
        g = grouping.group(words, mode="phrase", max_words=1, max_chars=16, gap_s=0.5)
        self.assertEqual(len(g), 2)

    def test_sentence_mode_only_terminal_or_long_gap(self) -> None:
        words = [_word("one", 0.0), _word("two.", 0.5), _word("three", 1.5)]
        g = grouping.group(words, mode="sentence", gap_s=0.5)
        self.assertEqual(len(g), 2)

    def test_sentence_mode_long_gap(self) -> None:
        # sentence mode breaks on a gap > 0.8 s (or any terminal punctuation)
        words = [
            _word("one", 0.0, 0.4),
            _word("two", 0.5, 0.9),
            _word("three", 2.0, 2.4),
        ]
        g = grouping.group(words, mode="sentence", gap_s=0.5)
        self.assertEqual(len(g), 2)

    def test_invalid_mode_raises(self) -> None:
        with self.assertRaises(ValueError):
            grouping.group([_word("x", 0.0)], mode="banana")

    def test_empty_input(self) -> None:
        self.assertEqual(grouping.group([], mode="phrase"), [])


if __name__ == "__main__":
    unittest.main()
