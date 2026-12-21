"""Metric arithmetic, golden-set validation, kappa, determinism and --strict (plan 04).

Every expected number below is worked out by hand in a comment next to the
assertion. Run: python tests/test_eval_metrics.py
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, ClassVar

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.understand import metrics as M
from app.understand.model import (
    cohen_kappa,
    dataset_sha256,
    validate_dataset,
    validate_starter,
)


def _load_eval() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(
        "eval_script", ROOT / "scripts" / "eval.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("could not load scripts/eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _clip(video: str, start: float, end: float) -> dict[str, Any]:
    return {"video": video, "start": start, "end": end}


def _entry(
    i: str, video: str, start: float, end: float, label: str = "must_clip"
) -> dict[str, Any]:
    return {
        "id": i,
        "video": video,
        "vertical": "vlog",
        "start": start,
        "end": end,
        "label": label,
        "why": "test",
        "annotator": "T",
        "rubric_version": 1,
    }


# Three videos, one labelled positive each: A (10, 20), B (100, 110), C (200, 210).
THREE = [
    _entry("a", "A", 10.0, 20.0),
    _entry("b", "B", 100.0, 110.0),
    _entry("c", "C", 200.0, 210.0),
]


class HitTests(unittest.TestCase):
    def test_both_sides_required(self) -> None:
        # (10, 20) vs (10, 20): overlap 10, /|c| = 1.0 >= 0.5, /|p| = 1.0 >= 0.25 -> hit
        self.assertTrue(M.hit((10.0, 20.0), (10.0, 20.0)))
        # (100, 102) vs (100, 110): overlap 2, /|c| = 1.0 (pass), /|p| = 0.2 (fail) -> no hit
        self.assertFalse(M.hit((100.0, 102.0), (100.0, 110.0)))
        # (95, 111) vs (100, 110): overlap 10, /|c| = 10/16 = 0.625 (pass), /|p| = 1.0 -> hit
        self.assertTrue(M.hit((95.0, 111.0), (100.0, 110.0)))
        # (95, 130) vs (100, 110): overlap 10, /|c| = 10/35 = 0.286 (fail) -> no hit
        self.assertFalse(M.hit((95.0, 130.0), (100.0, 110.0)))


class PrecisionRecallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.returned = {
            "A": [_clip("A", 10.0, 20.0)],  # hits A's positive
            "B": [
                _clip("B", 100.0, 102.0)
            ],  # 2 s sliver inside B's 10 s positive: no hit
            # C returns nothing
        }

    def test_precision_at_1(self) -> None:
        # A: 1 hit / min(1, 1) = 1.0; B: 0 / 1 = 0; C: no clips -> 0. (1 + 0 + 0) / 3 = 1/3
        self.assertAlmostEqual(
            M.precision_at_k(self.returned, THREE, 1), 1 / 3, places=6
        )

    def test_precision_penalises_missing_clips(self) -> None:
        # k=3: A hits 1 of min(3, 1) = 1 -> 1.0; B 0; C 0. Denominator stays k for none returned.
        self.assertAlmostEqual(
            M.precision_at_k(self.returned, THREE, 3), 1 / 3, places=6
        )

    def test_recall_at_1(self) -> None:
        # A: 1 of 1 positive found; B: 0 of 1; C: 0 of 1. (1 + 0 + 0) / 3 = 1/3
        self.assertAlmostEqual(M.recall_at_k(self.returned, THREE, 1), 1 / 3, places=6)

    def test_long_clip_counts_once_for_precision(self) -> None:
        # One clip (10, 25) covers positives (10, 20) and (22, 25):
        #   p1: overlap 10, /|c| = 10/15 = 0.667 pass, /|p| = 1.0 pass -> hit
        #   p2: overlap 3,  /|c| = 3/15 = 0.2 fail -> no hit
        # precision@1 = 1 hit / 1 clip = 1.0; recall@1 = 1 of 2 positives = 0.5
        entries = [_entry("x", "A", 10.0, 20.0), _entry("y", "A", 22.0, 25.0)]
        returned = {"A": [_clip("A", 10.0, 25.0)]}
        self.assertAlmostEqual(M.precision_at_k(returned, entries, 1), 1.0)
        self.assertAlmostEqual(M.recall_at_k(returned, entries, 1), 0.5)

    def test_empty_set_is_zero_not_error(self) -> None:
        self.assertEqual(M.precision_at_k({}, [], 3), 0.0)
        self.assertEqual(M.recall_at_k({}, [], 3), 0.0)


class BoundaryTests(unittest.TestCase):
    WORDS: ClassVar[list[dict[str, Any]]] = [
        {"s": 0.0, "e": 1.0, "w": "hello."},
        {"s": 1.5, "e": 3.0, "w": "world"},
    ]

    def test_clean_boundaries(self) -> None:
        # start 1.0: 0.0 from word0 end, gap 1.5 - 1.0 = 0.5 >= 0.12 -> clean
        # end 3.0: exactly word1 end, no next word -> clean
        self.assertEqual(
            M.mid_sentence_rate([{"start": 1.0, "end": 3.0}], self.WORDS), 0.0
        )

    def test_dirty_boundary(self) -> None:
        # start 1.1: 0.1 from word0 end -> near, gap 0.5 -> clean
        # end 2.0: nearest edges are 1.5 (0.5 away) and 3.0 (1.0 away) -> not near -> dirty
        # MSR = dirty 1 / (2 * 1 clip) = 0.5
        self.assertEqual(
            M.mid_sentence_rate([{"start": 1.1, "end": 2.0}], self.WORDS), 0.5
        )

    def test_near_edge_without_gap_is_dirty(self) -> None:
        # words touch (gap 0) and "go" has no sentence mark:
        #   end 1.0 is 0.0 from "go" end but gap 0 < 0.12 -> dirty
        words = [{"s": 0.0, "e": 1.0, "w": "go"}, {"s": 1.0, "e": 2.0, "w": "on"}]
        self.assertFalse(M.boundary_clean(1.0, words))

    def test_no_clips_is_zero(self) -> None:
        self.assertEqual(M.mid_sentence_rate([], self.WORDS), 0.0)


class RateTests(unittest.TestCase):
    def test_tokens_per_video_hour(self) -> None:
        # 1800 tokens over 1800 s = 0.5 h -> 3600 tokens/h
        self.assertEqual(M.tokens_per_video_hour(1800, 1800), 3600)

    def test_seconds_per_video_hour(self) -> None:
        # 90 s wall clock over 0.5 h of video -> 180 s per video hour
        self.assertEqual(M.seconds_per_video_hour(90, 1800), 180)

    def test_zero_video_seconds(self) -> None:
        self.assertEqual(M.tokens_per_video_hour(5, 0), 0.0)
        self.assertEqual(M.seconds_per_video_hour(5, 0), 0.0)

    def test_latency_percentiles(self) -> None:
        # 20 values 1..20: nearest rank p50 = ceil(20*0.5) = 10th -> 10;
        # p95 = ceil(19) = 19th -> 19; max 20.
        values = list(range(1, 21))
        self.assertEqual(M.latency(values), {"p50": 10.0, "p95": 19.0, "max": 20.0})


class KappaTests(unittest.TestCase):
    def test_hand_computed(self) -> None:
        # first  = [a, a, b, b]; second = [a, b, b, b]; n = 4
        # po = 3 agree / 4 = 0.75
        # p1 = {a: .5, b: .5}; p2 = {a: .25, b: .75}
        # pe = .5*.25 + .5*.75 = 0.5
        # kappa = (0.75 - 0.5) / (1 - 0.5) = 0.5
        self.assertAlmostEqual(
            cohen_kappa(["a", "a", "b", "b"], ["a", "b", "b", "b"]), 0.5
        )

    def test_perfect_agreement(self) -> None:
        self.assertEqual(cohen_kappa(["x", "y"], ["x", "y"]), 1.0)

    def test_pe_one_disagreement(self) -> None:
        # one rater used a single class and the other did not agree: pe == 1, po < 1 -> 0.0
        self.assertEqual(cohen_kappa(["a", "a"], ["a", "b"]), 0.0)

    def test_length_mismatch(self) -> None:
        with self.assertRaises(ValueError):
            cohen_kappa(["a"], ["a", "b"])


class DatasetValidationTests(unittest.TestCase):
    def test_committed_dataset_is_a_valid_starter(self) -> None:
        entries = json.loads(
            (ROOT / "eval" / "dataset.json").read_text(encoding="utf-8")
        )
        # 12 entries, the starter floor is 10: no errors at all.
        self.assertEqual(validate_starter(entries), [])
        # the committed set is intentionally below the full-set floor
        self.assertTrue(validate_dataset(entries))
        self.assertTrue(
            any("the full golden set needs 50" in e for e in validate_dataset(entries))
        )

    def test_end_before_start(self) -> None:
        errors = validate_starter([_entry("a", "A", 5.0, 5.0)])
        self.assertTrue(any("end 5.0 <= start 5.0" in e for e in errors))

    def test_unknown_vertical(self) -> None:
        bad = _entry("a", "A", 0.0, 1.0)
        bad["vertical"] = "cooking"
        self.assertTrue(any("unknown vertical" in e for e in validate_starter([bad])))

    def test_duplicate_id(self) -> None:
        errors = validate_starter(
            [_entry("a", "A", 0.0, 1.0), _entry("a", "A", 2.0, 3.0)]
        )
        self.assertTrue(any("duplicate id" in e for e in errors))

    def test_overlapping_labels_disagree(self) -> None:
        errors = validate_starter(
            [
                _entry("a", "A", 0.0, 5.0, "must_clip"),
                _entry("b", "A", 3.0, 8.0, "must_not"),
            ]
        )
        self.assertTrue(any("overlaps entry 0" in e for e in errors))

    def test_same_window_different_vertical_is_allowed(self) -> None:
        # one video can be judged as a podcast moment and as a gameplay moment
        other = _entry("b", "A", 0.0, 5.0, "must_not")
        other["vertical"] = "gameplay"
        errors = validate_starter([_entry("a", "A", 0.0, 5.0), other])
        # only the count floor complains, never the overlap rule
        self.assertFalse(any("overlaps" in e for e in errors), errors)

    def test_full_set_floor_is_fifty(self) -> None:
        # 50 one-second windows 2 s apart, verticals cycling so same-vertical
        # windows are 8 s apart and never overlap.
        verticals = ["podcast", "gameplay", "vlog", "talking_head"]
        entries = []
        for i in range(50):
            e = _entry(f"g{i}", "A", i * 2.0, i * 2.0 + 1.0)
            e["vertical"] = verticals[i % 4]
            entries.append(e)
        self.assertEqual(validate_dataset(entries), [])
        self.assertTrue(
            validate_dataset(entries[:-1]), "49 entries must fail the full-set floor"
        )

    def test_starter_floor_is_ten(self) -> None:
        entries = [_entry(f"g{i}", "A", i * 2.0, i * 2.0 + 1.0) for i in range(9)]
        self.assertTrue(any("at least 10" in e for e in validate_starter(entries)))

    def test_hash_is_canonical(self) -> None:
        a = [_entry("a", "A", 0.0, 1.0)]
        b = [dict(reversed(list(a[0].items())))]  # same content, different key order
        self.assertEqual(dataset_sha256(a), dataset_sha256(b))
        self.assertNotEqual(
            dataset_sha256(a), dataset_sha256([_entry("b", "A", 0.0, 1.0)])
        )


class HarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ev = _load_eval()

    def test_call_shape_matches_jobs(self) -> None:
        """The harness must call find_clips exactly as jobs._discover_block does."""
        tree = ast.parse((ROOT / "app" / "jobs.py").read_text(encoding="utf-8"))
        call = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "find_clips"
        )
        production = (len(call.args), sorted(kw.arg for kw in call.keywords if kw.arg))
        args, kwargs = self.ev.find_clips_call([], [], 10.0, 1, 20)
        harness = (len(args), sorted(kwargs))
        self.assertEqual(harness, production)

    def test_constants_match_job_defaults(self) -> None:
        from app import jobs

        self.assertEqual(
            (self.ev.MAX_CLIPS, self.ev.MIN_LEN, self.ev.MAX_LEN),
            (
                jobs.DEFAULTS["max_clips"],
                jobs.DEFAULTS["min_len"],
                jobs.DEFAULTS["max_len"],
            ),
        )

    def test_report_shape_and_determinism(self) -> None:
        entries = json.loads(
            (ROOT / "eval" / "dataset.json").read_text(encoding="utf-8")
        )
        first = self.ev.evaluate(entries, 3, True)
        second = self.ev.evaluate(entries, 3, True)

        # Same commit, same dataset: every metric identical; latency is wall clock,
        # so seconds_per_video_hour (built from it) is the only field compared out.
        def stable(report: dict[str, Any]) -> dict[str, Any]:
            return {
                "metrics": {
                    m: v
                    for m, v in report["metrics"].items()
                    if m != "seconds_per_video_hour"
                },
                "per_vertical": {
                    vert: {
                        m: v for m, v in val.items() if m != "seconds_per_video_hour"
                    }
                    for vert, val in report["per_vertical"].items()
                },
            }

        self.assertEqual(stable(first), stable(second))
        self.assertEqual(first["dataset_sha256"], second["dataset_sha256"])
        for key in (
            "version",
            "dataset_sha256",
            "git_sha",
            "k",
            "n_videos",
            "n_labelled",
            "metrics",
            "per_vertical",
            "latency",
            "generated_at",
        ):
            self.assertIn(key, first)

    def test_strict_passes_on_matching_baseline(self) -> None:
        report = {"metrics": {"precision_at_3": 0.5, "mid_sentence_rate": 0.1}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(self.ev._strict(report, path), 0)

    def test_strict_fails_on_perturbed_baseline(self) -> None:
        # Baseline P@3 0.10, now 0.0: a drop of 0.10, beyond the 0.03 tolerance.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "baseline.json"
            path.write_text(
                json.dumps(
                    {"metrics": {"precision_at_3": 0.10, "mid_sentence_rate": 0.0}}
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                self.ev._strict(
                    {"metrics": {"precision_at_3": 0.0, "mid_sentence_rate": 0.0}}, path
                ),
                1,
            )
            # MSR 0.0 -> 0.05 rises past the +0.02 tolerance.
            self.assertEqual(
                self.ev._strict(
                    {"metrics": {"precision_at_3": 0.10, "mid_sentence_rate": 0.05}},
                    path,
                ),
                1,
            )

    def test_strict_without_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                self.ev._strict({"metrics": {}}, Path(tmp) / "missing.json"), 2
            )


if __name__ == "__main__":
    unittest.main()
