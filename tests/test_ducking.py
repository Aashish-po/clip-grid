"""Sidechain ducking graph ."""

from __future__ import annotations

import unittest

from app.speech.master import ducking_graph


class DuckingTests(unittest.TestCase):
    def test_normalize_0_is_present(self) -> None:
        graph, _ = ducking_graph()
        self.assertIn("normalize=0", graph)

    def test_maps_video_and_mix(self) -> None:
        _, maps = ducking_graph()
        self.assertEqual(maps, ["0:v", "[mix]"])

    def test_depth_selects_ratio(self) -> None:
        self.assertIn("ratio=8", ducking_graph(duck_db=9.0)[0])
        self.assertIn("ratio=4", ducking_graph(duck_db=6.0)[0])
        self.assertIn("ratio=20", ducking_graph(duck_db=14.0)[0])

    def test_key_is_the_speech_bus(self) -> None:
        graph, _ = ducking_graph()
        self.assertIn("[bed][key]sidechaincompress", graph)
        self.assertIn("[0:a]asplit=2[speech][key]", graph)

    def test_level_sc_is_not_zero(self) -> None:
        # level_sc=0 disables the sidechain entirely and looks like a bug
        graph, _ = ducking_graph()
        self.assertIn("level_sc=1", graph)


if __name__ == "__main__":
    unittest.main()
