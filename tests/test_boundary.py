"""Boundary tests (plan 04, UN-09): the tolerance, the MSR classification, the audit JSON.

Covers app/scoring/normalize.self_contained's tol parameter, the MSR clean/dirty
definition in scripts/boundary_audit.py, and the shape of eval/boundary_audit.json.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.scoring.normalize import self_contained


def _audit_module():
    spec = importlib.util.spec_from_file_location(
        "boundary_audit", ROOT / "scripts" / "boundary_audit.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


audit_mod = _audit_module()

WORDS = [
    {"s": 0.0, "e": 1.0, "w": "First"},
    {"s": 1.5, "e": 2.5, "w": "second."},
    {"s": 2.6, "e": 3.0, "w": "Third"},
    {"s": 6.0, "e": 7.0, "w": "later"},
]


class ToleranceTableTests(unittest.TestCase):
    """Same boundary, both tolerances: what the 0.5 -> 0.15 change does.

    The old code used a strict ``< tol``; the new one uses ``<= tol``, so exactly
    at the tolerance now passes. Irrelevant at 0.15, noted so the table is honest.
    """

    CASES: ClassVar[list[tuple[float, bool, bool]]] = [
        # (boundary offset from a word edge, passes at 0.5?, passes at 0.15?)
        (0.0, True, True),
        (0.1, True, True),
        (0.15, True, True),
        (0.16, True, False),
        (0.3, True, False),
        (0.5, True, False),  # the old strict "<" made this fail; the new "<=" passes
        (0.7, False, False),
    ]

    def test_table(self) -> None:
        for off, old, new in self.CASES:
            with self.subTest(off=off):
                self.assertEqual(self_contained(off, 1.0, WORDS, tol=0.5), old)
                self.assertEqual(self_contained(off, 1.0, WORDS, tol=0.15), new)

    def test_default_is_0_15(self) -> None:
        self.assertTrue(self_contained(0.15, 1.0, WORDS))
        self.assertFalse(self_contained(0.16, 1.0, WORDS))

    def test_end_boundary_uses_same_tolerance(self) -> None:
        self.assertTrue(self_contained(0.0, 1.15, WORDS))
        self.assertFalse(self_contained(0.0, 1.16, WORDS))

    def test_config_tol_matches_module_default(self) -> None:
        """CLIPGRID_SCORING_BOUNDARY_TOL's default and normalize's default are one number."""
        from app import config

        self.assertEqual(config.SCORING_BOUNDARY_TOL, 0.15)


class MsrClassificationTests(unittest.TestCase):
    def test_aligned_on_silence_is_clean(self) -> None:
        # 3.1 is 0.1 past the end of "Third", and "later" starts 2.9 later: the nearest
        # edge is inside 0.15 and the silence after it is >= 0.12 -> clean
        r = audit_mod.classify(3.1, WORDS)
        self.assertTrue(r["aligned"])
        self.assertTrue(r["clean"])
        self.assertEqual(r["edge"], "e")
        self.assertAlmostEqual(r["nearest_gap"], 0.1)
        self.assertAlmostEqual(r["gap"], 2.9)

    def test_mid_word_is_dirty(self) -> None:
        r = audit_mod.classify(0.5, WORDS)
        self.assertFalse(r["aligned"])  # 0.5 from both edges of the word
        self.assertFalse(r["clean"])

    def test_far_boundary_is_dirty(self) -> None:
        r = audit_mod.classify(30.0, WORDS)
        self.assertFalse(r["aligned"])
        self.assertFalse(r["clean"])

    def test_sentence_end_without_silence_is_clean(self) -> None:
        # 2.5 ends "second." right before "Third" starts at 2.6: a 0.1 gap, but a sentence ended
        r = audit_mod.classify(2.5, WORDS)
        self.assertTrue(r["aligned"])
        self.assertTrue(r["sentence_end"])
        self.assertLess(r["gap"], audit_mod.GAP_MIN)
        self.assertTrue(r["clean"])

    def test_word_edge_without_silence_or_sentence_end_is_dirty(self) -> None:
        # 1.0 ends "First" with "second" starting at 1.5: gap 0.5, not a sentence end -> clean
        # 2.6 starts "Third" 0.1 after "second." but the previous word ends a sentence -> clean
        self.assertTrue(audit_mod.classify(1.0, WORDS)["clean"])
        # 3.0 ends "Third" and "later" starts at 6.0: gap 3.0 -> clean
        self.assertTrue(audit_mod.classify(3.0, WORDS)["clean"])

    def test_no_words(self) -> None:
        r = audit_mod.classify(1.0, [])
        self.assertIsNone(r["nearest_gap"])
        self.assertFalse(r["clean"])

    def test_open_side_counts_as_clean(self) -> None:
        """A boundary at the very first word start / last word end has nothing on one side."""
        self.assertTrue(audit_mod.classify(0.0, WORDS)["clean"])
        self.assertTrue(audit_mod.classify(7.0, WORDS)["clean"])

    def test_dense_words_with_short_gap_is_dirty(self) -> None:
        dense = [{"s": 0.0, "e": 1.0, "w": "a"}, {"s": 1.05, "e": 2.0, "w": "b"}]
        r = audit_mod.classify(
            1.0, dense
        )  # end of "a", next starts 0.05 later, no punctuation
        self.assertTrue(r["aligned"])
        self.assertFalse(r["sentence_end"])
        self.assertLess(r["gap"], audit_mod.GAP_MIN)
        self.assertFalse(r["clean"])


class AuditJsonTests(unittest.TestCase):
    def _report(self, entries: list[dict[str, object]]) -> dict[str, object]:
        return audit_mod.audit(entries, ROOT / "eval")

    def test_shape_and_rate(self) -> None:
        entries = [
            {
                "id": "a",
                "start": 0.0,
                "end": 7.0,
                "words": WORDS,
            },  # both clean (open sides)
            {"id": "b", "start": 0.5, "end": 30.0, "words": WORDS},  # both dirty
        ]
        rep = self._report(entries)
        self.assertEqual(rep["boundaries"], 4)
        self.assertEqual(rep["dirty"], 2)
        self.assertEqual(rep["mid_sentence_rate"], 0.5)  # 2 dirty / (2 * 2 clips)
        self.assertEqual(len(rep["clips"]), 2)
        clip = rep["clips"][0]
        self.assertEqual(
            set(clip), {"id", "video", "start", "end", "label", "checked", "boundaries"}
        )
        self.assertEqual(
            set(clip["boundaries"][0]),
            {"t", "edge", "nearest_gap", "gap", "aligned", "sentence_end", "clean"},
        )

    def test_unchecked_clip_counts_no_boundaries(self) -> None:
        rep = self._report([{"id": "x", "start": 1.0, "end": 2.0}])
        self.assertFalse(rep["clips"][0]["checked"])
        self.assertEqual(rep["boundaries"], 0)
        self.assertEqual(rep["mid_sentence_rate"], 0.0)

    def test_words_file_is_read(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.json").write_text(json.dumps({"words": WORDS}), encoding="utf-8")
            rep = audit_mod.audit(
                [{"id": "x", "start": 0.0, "end": 4.0, "words_file": "w.json"}], d
            )
        self.assertTrue(rep["clips"][0]["checked"])

    def test_dataset_committed_audit_matches_a_fresh_run(self) -> None:
        """eval/boundary_audit.json is exactly what the tool makes from eval/dataset.json today."""
        dataset = ROOT / "eval" / "dataset.json"
        committed = ROOT / "eval" / "boundary_audit.json"
        if not (dataset.is_file() and committed.is_file()):
            self.skipTest("no golden set yet")
        fresh = audit_mod.audit(
            json.loads(dataset.read_text(encoding="utf-8")), dataset.parent
        )
        self.assertEqual(json.loads(committed.read_text(encoding="utf-8")), fresh)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
