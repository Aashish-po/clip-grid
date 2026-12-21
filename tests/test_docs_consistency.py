"""Documented counts must equal code counts (plan 01 / CMP-02).

Reads the docs as text and compares every "N titles" style count against the
real module. A contradicted claim in a doc is how readers stop trusting all
the other claims.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from app import ai, games, render

ROOT = Path(__file__).resolve().parent.parent
DOCS = ("README.md", "GAMING.md", "architecture.md", "AGENTS.md")


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


class DocumentedCountTests(unittest.TestCase):
    def test_game_title_counts_match_code(self) -> None:
        expected = len(games.GAMES)
        for doc in DOCS:
            for n in re.findall(r"(\d+) (?:supported )?titles", _read(doc)):
                self.assertEqual(
                    int(n), expected, f"{doc} says {n} titles, code has {expected}"
                )

    def test_game_title_lists_only_name_real_games(self) -> None:
        def words(s: str) -> set[str]:
            return set(re.findall(r"[a-z0-9]+", s.lower())) - {"of", "the", "and"}

        names = [title for title, _, _ in games.GAMES]
        for doc in ("README.md", "GAMING.md"):
            line = next(
                line
                for line in _read(doc).splitlines()
                if re.search(r"\*\*\d+ (?:supported )?titles\*\*", line)
            )
            listed = re.findall(r"\*([^*]+)\*", line.split("titles**", 1)[1])
            self.assertEqual(
                len(listed), len(names), f"{doc} lists {len(listed)} titles"
            )
            for name in listed:
                if not any(words(name) & words(real) for real in names):
                    self.fail(f"{doc} lists {name!r}, not in app.games.GAMES")

    def test_caption_style_table_matches_code(self) -> None:
        section = (
            _read("README.md")
            .split("### Word-Synchronized Caption Styles")[1]
            .split("\n## ")[0]
        )
        rows = set(re.findall(r"^\| `([a-z_]+)` \|", section, re.MULTILINE))
        self.assertEqual(rows, set(render.STYLES))

    def test_layout_table_ids_exist_in_code(self) -> None:
        section = (
            _read("README.md").split("### Vertical Frame Layouts")[1].split("###")[0]
        )
        ids = {
            part
            for row in re.findall(
                r"^\| ((?:`[a-z]+`(?: / )?)+) \|", section, re.MULTILINE
            )
            for part in re.findall(r"`([a-z]+)`", row)
        }
        self.assertEqual(ids, set(render.LAYOUTS))

    def test_documented_providers_exist_in_code(self) -> None:
        section = (
            _read("README.md").split("## Supported AI Providers")[1].split("---")[0]
        )
        for pid in re.findall(r"^\| `([a-z-]+)` \|", section, re.MULTILINE):
            self.assertIn(pid, ai.PROVIDERS, f"README documents unknown provider {pid}")

    def test_readme_baseline_matches_eval_baseline(self) -> None:
        """The README's Measured Baseline is the committed eval/baseline.json, digit for digit."""
        baseline = json.loads(
            (ROOT / "eval" / "baseline.json").read_text(encoding="utf-8")
        )
        readme = _read("README.md")
        m = baseline["metrics"]
        expected = {
            "dataset hash": baseline["dataset_sha256"],
            "commit": f"`{baseline['git_sha'][:7]}`",
            "date": baseline["generated_at"][:10],
            "k": f"| k | {baseline['k']} ",
            "counts": f"{baseline['n_labelled']} labelled clips, {baseline['n_videos']} video",
            "P@k": "| P@1 / P@3 / P@5 | "
            + " / ".join(f"{m[f'precision_at_{k}']:.2f}" for k in (1, 3, 5)),
            "R@k": "| R@1 / R@3 / R@5 | "
            + " / ".join(f"{m[f'recall_at_{k}']:.2f}" for k in (1, 3, 5)),
            "MSR": f"| Mid-sentence boundary rate | {m['mid_sentence_rate']:.2f} |",
            "tokens/h": f"| Tokens per video-hour | {m['tokens_per_video_hour']:.0f} |",
            "seconds/h": f"| Seconds per video-hour | {m['seconds_per_video_hour']:.2f} ",
        }
        for name, text in expected.items():
            with self.subTest(field=name):
                self.assertIn(text, readme)
        for vertical, values in baseline["per_vertical"].items():
            with self.subTest(vertical=vertical):
                self.assertIn(
                    f"| {vertical} | {values['precision_at_3']:.2f} | "
                    f"{values['mid_sentence_rate']:.2f} |",
                    readme,
                )


if __name__ == "__main__":
    unittest.main()
