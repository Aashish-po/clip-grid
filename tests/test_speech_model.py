"""The word contract ."""

from __future__ import annotations

import json
import unittest

from app import brain
from app.speech.model import (
    MAX_WORD_S,
    ends_sentence,
    from_raw,
    sentences,
    to_raw,
    words,
)


def _raw(n: int = 200) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for i in range(n):
        s = round(i * 0.31, 2)
        out.append({"w": f"w{i}", "s": s, "e": round(s + 0.2, 2)})
    return out


class WordContractTests(unittest.TestCase):
    def test_every_word_has_the_contract_keys(self) -> None:
        for w in words([{"w": "hello", "s": 1.0, "e": 1.12}]):
            self.assertEqual(set(w), {"w", "s", "e", "p"})
            self.assertIsNone(w["p"])

    def test_clamp(self) -> None:
        # floor: a minimum audible width
        tiny = words([{"w": "a", "s": 0.0, "e": 0.01}])[0]
        self.assertGreaterEqual(tiny["e"] - tiny["s"], 0.08)
        # a long word is not truncated (the pipeline allows e - s > 0.6) ...
        self.assertEqual(words([{"w": "a", "s": 0.0, "e": 5.0}])[0]["e"], 5.0)
        # ... but it never overlaps the next word
        pair = words([{"w": "a", "s": 0.0, "e": 5.0}, {"w": "b", "s": 2.0, "e": 2.5}])
        self.assertEqual(pair[0]["e"], 2.0)
        self.assertEqual(MAX_WORD_S, 0.6)  # documented nominal, not a hard cap

    def test_monotonic_without_resorting(self) -> None:
        out = words(
            [
                {"w": "b", "s": 2.0, "e": 2.2},
                {"w": "a", "s": 1.0, "e": 1.2},
            ]
        )
        self.assertEqual([w["w"] for w in out], ["b", "a"])
        self.assertGreaterEqual(out[1]["s"], out[0]["s"])

    def test_errors_name_the_entry(self) -> None:
        for bad in (
            [{"s": 0.0, "e": 1.0}],
            [{"w": "x", "s": "nope", "e": 1.0}],
            [{"w": "x", "s": 1.0, "e": 1.0}],
        ):
            with self.assertRaises(ValueError) as ctx:
                words(bad)
            self.assertIn("word 0", str(ctx.exception))

    def test_probability_bounds(self) -> None:
        self.assertEqual(words([{"w": "a", "s": 0, "e": 1, "p": 2.0}])[0]["p"], 1.0)
        p = words([{"w": "a", "s": 0, "e": 1, "p": 0.4}])[0]["p"]
        self.assertEqual(p, 0.4)

    def test_round_trip_lossless(self) -> None:
        original = words(_raw(500))
        self.assertEqual(words(to_raw(original)), original)
        self.assertEqual(json.loads(json.dumps(to_raw(original))), to_raw(original))

    def test_sentences_match_brain_definition(self) -> None:
        raw = [
            {"w": "Hello", "s": 0.0, "e": 0.3},
            {"w": "there.", "s": 0.35, "e": 0.6},
            {"w": "And", "s": 2.0, "e": 2.2},
            {"w": "again.", "s": 2.3, "e": 2.5},
        ]
        ws = words(raw)
        groups = sentences(ws)
        brain_ends = brain.sentence_ends(raw)
        self.assertEqual([g["end"] for g in groups], brain_ends)
        self.assertTrue(all(g["ends_sentence"] for g in groups))

    def test_sentence_terminators(self) -> None:
        for t in (".", "?", "!", "।", "؟"):
            self.assertTrue(ends_sentence({"w": "x" + t}))
        self.assertFalse(ends_sentence({"w": "x,"}))

    def test_from_raw_is_the_json_boundary(self) -> None:
        raw = _raw(10)
        self.assertEqual(from_raw(raw), words(raw))


if __name__ == "__main__":
    unittest.main()
