"""Tests for app/presentation/speakers.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.presentation import speakers


class SpeakersTests(unittest.TestCase):
    def test_assign_first_appearance_order(self) -> None:
        sentences = [
            {"speaker_id": "b"},
            {"speaker_id": "a"},
            {"speaker_id": "b"},
        ]
        self.assertEqual(
            speakers.assign(sentences, ["FF0000", "00FF00"]), {"b": 0, "a": 1}
        )

    def test_assign_caps_at_palette_and_reuses(self) -> None:
        sentences = [{"speaker_id": s} for s in ("s0", "s1", "s2", "s3", "s4")]
        got = speakers.assign(sentences, ["A", "B", "C", "D"])
        self.assertEqual(got["s0"], 0)
        self.assertEqual(got["s3"], 3)
        self.assertEqual(got["s4"], 0)  # index 4 % 4

    def test_assign_empty(self) -> None:
        self.assertEqual(speakers.assign([], ["A"]), {})
        self.assertEqual(speakers.assign([{"speaker_id": "a"}], []), {})

    def test_hex_to_bgr(self) -> None:
        self.assertEqual(speakers.hex_to_bgr("3C3CFF"), "FF3C3C")
        self.assertEqual(speakers.hex_to_bgr("7BC317"), "17C37B")
        self.assertEqual(speakers.hex_to_bgr("bad"), "FFFFFF")

    def test_style_lines_only_used_entries(self) -> None:
        lines = speakers.style_lines({"a": 0, "b": 2}, ["FF0000", "00FF00", "0000FF"])
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(ln.startswith("Style: Spk") for ln in lines))
        self.assertIn("Spk0", lines[0])
        self.assertIn("Spk2", lines[1])


if __name__ == "__main__":
    unittest.main()
