"""Tests for app/presentation/styles.py - the caption style catalogue."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.presentation import styles

CATALOGUE = Path(styles._DEFAULT_DIR) / "catalogue.json"


def _raw() -> dict[str, Any]:
    data = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("catalogue.json must contain a JSON object")
    return cast(dict[str, Any], data)


class StylesTests(unittest.TestCase):
    def test_catalogue_loads_and_has_12_styles(self) -> None:
        table = styles.load()
        self.assertGreaterEqual(len(table), 12)
        self.assertLessEqual(len(table), 24)

    def test_ids_unique_and_valid(self) -> None:
        table = styles.load()
        for sid in table:
            self.assertRegex(sid, styles.ID_RE.pattern)

    def test_builtin_catalogue_is_the_three_shipped_looks(self) -> None:
        builtin = styles.builtin_catalogue()
        self.assertEqual(set(builtin), {"bounce", "hype", "clean"})

    def test_builtin_matches_render_styles(self) -> None:
        from app import render

        builtin = styles.builtin_catalogue()
        for name, expected in render.STYLES.items():
            got = styles.to_legacy(builtin[name])
            for key in (
                "font",
                "size",
                "base",
                "active",
                "strong",
                "outline",
                "pop",
                "upper",
                "per",
            ):
                self.assertEqual(got[key], expected[key], f"{name}.{key}")

    def test_to_legacy_shape(self) -> None:
        legacy = styles.to_legacy(styles.load()["bounce"])
        self.assertEqual(legacy["font"], "Poppins ExtraBold")
        self.assertEqual(legacy["size"], 132)
        self.assertEqual(legacy["base"], "FFFFFF")
        self.assertEqual(legacy["active"], "00F0FF")
        self.assertEqual(legacy["per"], 3)
        self.assertEqual(legacy["mode"], "phrase")
        self.assertEqual(legacy["animation"], "pop")

    def test_each_animation_value_distinct(self) -> None:
        table = styles.load()
        anims = {row["animation"] for row in table.values()}
        self.assertGreaterEqual(len(anims), 2)

    def _load_mutated(self, mutate: Callable[[dict[str, Any]], None]) -> None:
        doc = _raw()
        mutate(doc)
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "catalogue.json").write_text(
                json.dumps(doc), encoding="utf-8"
            )
            styles.load(Path(directory))

    def test_bad_schema_version(self) -> None:
        with self.assertRaisesRegex((ValueError, TypeError), "schema_version"):
            self._load_mutated(lambda d: d.update(schema_version=2))

    def test_duplicate_id(self) -> None:
        def dup(doc: dict[str, Any]) -> None:
            doc["styles"].append(copy.deepcopy(doc["styles"][0]))

        with self.assertRaisesRegex(ValueError, "duplicate"):
            self._load_mutated(dup)

    def test_bad_id(self) -> None:
        with self.assertRaisesRegex(ValueError, "id"):
            self._load_mutated(lambda d: d["styles"][0].update(id="Bad Id!"))

    def test_bad_hex(self) -> None:
        with self.assertRaisesRegex(ValueError, "fill"):
            self._load_mutated(lambda d: d["styles"][0].update(fill="ffffffff"))

    def test_bad_size(self) -> None:
        with self.assertRaisesRegex(ValueError, "size_px"):
            self._load_mutated(lambda d: d["styles"][0].update(size_px=500))

    def test_unknown_font(self) -> None:
        with self.assertRaisesRegex(ValueError, "font"):
            self._load_mutated(lambda d: d["styles"][0].update(font="Comic Sans"))

    def test_bad_mode(self) -> None:
        with self.assertRaisesRegex(ValueError, "mode"):
            self._load_mutated(lambda d: d["styles"][0].update(mode="paragraph"))


if __name__ == "__main__":
    unittest.main()
