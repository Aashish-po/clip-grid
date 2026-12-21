"""Unit tests for app/scoring - fusion, normalization, ranking, and the package contract.

Branch-complete by hand (the coverage tool is not installed): every branch of
fuse, loud_zscore, self_contained and rank has at least one test.
"""

from __future__ import annotations

import ast
import importlib
import random
import sys
import unittest
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import scoring
from app.scoring import fusion, normalize

# the package exports the rank function under that name, so the module is fetched directly
rank_mod = importlib.import_module("app.scoring.rank")


def _old_fuse(
    lz: float, cz: float, has_speech: bool = False, laughter: bool = False
) -> float:
    """The pre-change body, kept verbatim so the default weights must reproduce it."""
    score = 0.0
    if has_speech:
        score += max(0.0, float(lz))
    score += max(0.0, float(cz))
    if laughter:
        score += 0.5
    return float(score)


class PackageContractTests(unittest.TestCase):
    def test_exports(self) -> None:
        """fuse, the normalize module and rank are importable from the package."""
        self.assertTrue(callable(scoring.fuse))
        self.assertIs(scoring.normalize, normalize)
        self.assertTrue(callable(scoring.rank))
        self.assertEqual(scoring.Candidate, dict[str, Any])
        self.assertTrue(callable(scoring.weights))

    def test_version_is_semver(self) -> None:
        parts = scoring.__version__.split(".")
        self.assertEqual(len(parts), 3)
        self.assertTrue(all(p.isdigit() for p in parts))

    def test_package_is_a_leaf(self) -> None:
        """No file in app/scoring imports anything from app.* (checked on the AST)."""
        root = Path(scoring.__file__).parent
        offenders: list[str] = []
        for path in root.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:  # relative import: from . / from .fusion
                        if node.level > 1:
                            offenders.append(
                                f"{path.name}: {'.' * node.level}{node.module}"
                            )
                        continue
                    names = [node.module or ""]
                else:
                    continue
                offenders += [
                    f"{path.name}: {n}" for n in names if n.split(".")[0] == "app"
                ]
        self.assertEqual(offenders, [])

    def test_weights_default_and_unknown(self) -> None:
        """'default' (and empty) give the named set; anything else is an error, not a fallback."""
        self.assertEqual(rank_mod.weights("default"), rank_mod.DEFAULT_WEIGHTS)
        self.assertEqual(rank_mod.weights(""), rank_mod.DEFAULT_WEIGHTS)
        with self.assertRaises(ValueError):
            rank_mod.weights("no-such-set")

    def test_weights_default_values(self) -> None:
        """The default set is the current literals: unit acoustic/LLM terms, 0.5 laughter, floor 40."""
        w = rank_mod.weights()
        self.assertEqual(w["acoustic"], 1.0)
        self.assertEqual(w["llm"], 1.0)
        self.assertEqual(w["laughter_bonus"], 0.5)
        self.assertEqual(w["floor"], 40.0)


class FuseTests(unittest.TestCase):
    def test_speech_gates_loudness(self) -> None:
        """The loudness term counts only with speech."""
        self.assertEqual(scoring.fuse(2.0, 0.0, False), 0.0)
        self.assertEqual(scoring.fuse(2.0, 0.0, True), 2.0)

    def test_negative_z_scores_are_rectified(self) -> None:
        """Only positive excursions are rewarded."""
        self.assertEqual(scoring.fuse(-3.0, -1.0, True), 0.0)

    def test_laughter_bonus(self) -> None:
        self.assertEqual(scoring.fuse(0.0, 0.0, laughter=True), 0.5)
        self.assertEqual(scoring.fuse(0.0, 0.0, laughter=False), 0.0)

    def test_weights_scale_the_terms(self) -> None:
        w = {"acoustic": 0.2, "llm": 0.8, "laughter_bonus": 1.0}
        self.assertAlmostEqual(
            scoring.fuse(5.0, 5.0, True, True, weights=w), 0.2 * 5 + 0.8 * 5 + 1.0
        )

    def test_partial_weights_merge_with_defaults(self) -> None:
        """A mapping with one key keeps the defaults for the rest."""
        self.assertEqual(scoring.fuse(2.0, 2.0, True, False, weights={"llm": 0.5}), 3.0)

    def test_fusion_default_weights_match_the_literals(self) -> None:
        self.assertEqual(fusion.DEFAULT_WEIGHTS["laughter_bonus"], 0.5)


class EquivalenceTests(unittest.TestCase):
    def test_default_weights_reproduce_the_old_body_on_100_inputs(self) -> None:
        """100 synthetic inputs: the weighted fuse with 'default' equals the old function exactly."""
        rng = random.Random(4)
        w = rank_mod.weights("default")
        for _ in range(100):
            lz = rng.uniform(-4, 4)
            cz = rng.uniform(-4, 4)
            speech = rng.random() < 0.5
            laugh = rng.random() < 0.5
            self.assertEqual(
                scoring.fuse(lz, cz, speech, laugh, weights=w),
                _old_fuse(lz, cz, speech, laugh),
            )

    def test_rank_reproduces_the_old_ordering_on_100_inputs(self) -> None:
        """100 synthetic candidate lists: rank() equals the old inline loop exactly."""
        rng = random.Random(8)

        def old_rank(cands: list[dict[str, float]]) -> list[dict[str, float]]:
            clips: list[dict[str, float]] = []
            for c in sorted(cands, key=lambda item: -float(item.get("score"))):
                if float(c.get("score")) < 40:
                    continue
                s, e = float(c["start"]), float(c["end"])
                if any(
                    min(e, float(k["end"])) - max(s, float(k["start"])) > 0.3 * (e - s)
                    for k in clips
                ):
                    continue
                clips.append(c)
                if len(clips) >= 6:
                    break
            return clips

        for _ in range(100):
            n = rng.randint(0, 14)
            cands = [
                {
                    "start": float(rng.randint(0, 80)),
                    "end": float(rng.randint(81, 120)),
                    "score": float(rng.choice([10, 39, 40, 55, 55, 70, 99])),
                }
                for _ in range(n)
            ]
            self.assertEqual(
                [(c["start"], c["end"], c["score"]) for c in scoring.rank(cands, k=6)],
                [(c["start"], c["end"], c["score"]) for c in old_rank(cands)],
            )


class LoudZscoreTests(unittest.TestCase):
    def test_empty(self) -> None:
        out = normalize.loud_zscore([])
        self.assertEqual(out.size, 0)

    def test_flat_signal_is_zero(self) -> None:
        out = normalize.loud_zscore([3.0, 3.0, 3.0])
        np.testing.assert_array_equal(out, np.zeros(3))

    def test_normal_signal(self) -> None:
        out = normalize.loud_zscore([1.0, 2.0, 3.0, 4.0])
        self.assertAlmostEqual(float(np.mean(out)), 0.0, places=9)
        self.assertAlmostEqual(float(np.std(out)), 1.0, places=9)


WORDS = [
    {"s": 0.0, "e": 1.0, "w": "one"},
    {"s": 1.05, "e": 2.0, "w": "two"},
    {"s": 5.0, "e": 6.0, "w": "three"},
]


class SelfContainedTests(unittest.TestCase):
    def test_no_words_passes(self) -> None:
        self.assertTrue(normalize.self_contained(1.0, 2.0, []))

    def test_exact_edges(self) -> None:
        self.assertTrue(normalize.self_contained(0.0, 2.0, WORDS))
        self.assertTrue(normalize.self_contained(5.0, 6.0, WORDS))

    def test_start_not_on_a_word_start(self) -> None:
        self.assertFalse(normalize.self_contained(0.5, 2.0, WORDS))

    def test_end_not_on_a_word_end(self) -> None:
        self.assertFalse(normalize.self_contained(0.0, 4.0, WORDS))

    def test_tolerance_is_0_15_by_default(self) -> None:
        """0.15 passes, just over it fails - the old 0.5 tolerance would have passed both."""
        self.assertTrue(normalize.self_contained(0.15, 2.0, WORDS))
        self.assertFalse(normalize.self_contained(0.16, 2.0, WORDS))
        self.assertTrue(normalize.self_contained(0.0, 2.15, WORDS))
        self.assertFalse(normalize.self_contained(0.0, 2.16, WORDS))

    def test_explicit_tolerance(self) -> None:
        self.assertTrue(normalize.self_contained(0.4, 2.0, WORDS, tol=0.5))
        self.assertFalse(normalize.self_contained(0.4, 2.0, WORDS, tol=0.15))


class RankTests(unittest.TestCase):
    def test_empty(self) -> None:
        self.assertEqual(scoring.rank([]), [])

    def test_k_zero_returns_nothing(self) -> None:
        self.assertEqual(scoring.rank([{"start": 0, "end": 10, "score": 90}], k=0), [])

    def test_k_greater_than_n(self) -> None:
        cands = [
            {"start": 0, "end": 10, "score": 90},
            {"start": 20, "end": 30, "score": 80},
        ]
        self.assertEqual(len(scoring.rank(cands, k=99)), 2)

    def test_floor_drops_low_scores(self) -> None:
        cands = [
            {"start": 0, "end": 10, "score": 39},
            {"start": 20, "end": 30, "score": 40},
        ]
        self.assertEqual([c["score"] for c in scoring.rank(cands)], [40])

    def test_floor_from_weights(self) -> None:
        cands = [{"start": 0, "end": 10, "score": 50}]
        self.assertEqual(scoring.rank(cands, weights={"floor": 60}), [])
        self.assertEqual(len(scoring.rank(cands, weights={"floor": 50})), 1)

    def test_overlap_rejection(self) -> None:
        """A lower candidate mostly inside a kept one is dropped; a sliver is kept."""
        cands = [
            {"start": 0, "end": 10, "score": 90},
            {"start": 2, "end": 8, "score": 80},  # fully inside -> dropped
            {"start": 9.9, "end": 20, "score": 70},  # 0.1 overlap -> kept
        ]
        out = scoring.rank(cands)
        self.assertEqual([c["score"] for c in out], [90, 70])

    def test_ties_keep_input_order(self) -> None:
        cands = [
            {"start": 0, "end": 5, "score": 50, "id": "a"},
            {"start": 10, "end": 15, "score": 50, "id": "b"},
            {"start": 20, "end": 25, "score": 50, "id": "c"},
        ]
        self.assertEqual([c["id"] for c in scoring.rank(cands)], ["a", "b", "c"])

    def test_sorted_by_score_desc(self) -> None:
        cands = [
            {"start": 0, "end": 5, "score": 40},
            {"start": 10, "end": 15, "score": 90},
            {"start": 20, "end": 25, "score": 60},
        ]
        self.assertEqual([c["score"] for c in scoring.rank(cands)], [90, 60, 40])

    def test_k_caps(self) -> None:
        cands = [{"start": i * 10, "end": i * 10 + 5, "score": 90} for i in range(5)]
        self.assertEqual(len(scoring.rank(cands, k=2)), 2)

    def test_bad_numbers_fall_back(self) -> None:
        """Missing or non-numeric fields read as 0 instead of raising."""
        out = scoring.rank([{"start": "x", "end": None, "score": "80", "keep": True}])
        self.assertEqual(out, [{"start": 0.0, "end": 0.0, "score": 80.0, "keep": True}])
        self.assertEqual(
            scoring.rank([{"start": 0, "end": 5, "score": float("nan")}]), []
        )


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
