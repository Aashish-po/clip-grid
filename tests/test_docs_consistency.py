"""Documented counts must equal code counts (plan 01 / CMP-02).

Reads the docs as text and compares every "N titles" style count against the
real module. A contradicted claim in a doc is how readers stop trusting all
the other claims.
"""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
