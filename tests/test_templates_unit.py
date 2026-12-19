"""Unit tests for app/templates.py - Clip templates and look management."""

from __future__ import annotations

import unittest

from app import templates


class TemplatesTests(unittest.TestCase):
    def test_fonts_dict(self) -> None:
        """FONTS contains expected font mappings."""
        self.assertIn("Poppins ExtraBold", templates.FONTS)
        self.assertIn("Anton", templates.FONTS)
        self.assertIn("Archivo Black", templates.FONTS)

    def test_anims_tuple(self) -> None:
        """ANIMS contains expected animation types."""
        self.assertEqual(templates.ANIMS, ("pop", "box", "fill", "none"))

    def test_layouts_dict(self) -> None:
        """LAYOUTS contains expected layout descriptions."""
        self.assertIn("blur", templates.LAYOUTS)
        self.assertIn("zoom", templates.LAYOUTS)
        self.assertIn("gameplay", templates.LAYOUTS)

    def test_num_bounds(self) -> None:
        """_num() clamps values to bounds."""
        self.assertEqual(templates._num(50, 0, 100, 10), 50)
        self.assertEqual(templates._num(-10, 0, 100, 10), 0)
        self.assertEqual(templates._num(150, 0, 100, 10), 100)

    def test_num_invalid_returns_default(self) -> None:
        """_num() returns default for invalid input."""
        self.assertEqual(templates._num("abc", 0, 100, 42), 42)
        self.assertEqual(templates._num(None, 0, 100, 42), 42)
        self.assertEqual(templates._num(True, 0, 100, 42), 42)  # bool is rejected

    def test_pct_bounds(self) -> None:
        """_pct() clamps percentages 0-100."""
        self.assertEqual(templates._pct(50, 10), 50)
        self.assertEqual(templates._pct(-5, 10), 0)
        self.assertEqual(templates._pct(150, 10), 100)

    def test_platform_y_kept_only_for_known_platforms_and_bounded(self) -> None:
        """Per-platform caption Y overrides survive cleaning only when valid."""
        look = templates.clean_look(
            {
                "cap": {
                    "y": 70,
                    "platform_y": {
                        "tiktok": 65,
                        "reels": 500,
                        "shorts": "x",
                        "bogus": 40,
                    },
                }
            }
        )
        self.assertEqual(look["cap"]["y"], 70)
        self.assertEqual(
            look["cap"]["platform_y"], {"tiktok": 65, "reels": 100, "shorts": 72}
        )

    def test_platform_y_absent_is_empty(self) -> None:
        self.assertEqual(templates.clean_look({})["cap"]["platform_y"], {})

    def test_hex_valid(self) -> None:
        """_hex() returns valid hex color."""
        self.assertEqual(templates._hex("ff0000", "000000"), "FF0000")
        self.assertEqual(templates._hex("#00FF00", "000000"), "00FF00")
        self.assertEqual(templates._hex("  abc123  ", "000000"), "ABC123")

    def test_hex_invalid_returns_default(self) -> None:
        """_hex() returns default for invalid hex."""
        self.assertEqual(templates._hex("gggggg", "000000"), "000000")
        self.assertEqual(templates._hex("12345", "000000"), "000000")
        self.assertEqual(templates._hex("", "000000"), "000000")

    def test_bool_true_false(self) -> None:
        """_bool() returns value for bool, default otherwise."""
        self.assertTrue(templates._bool(True, False))
        self.assertFalse(templates._bool(False, True))
        self.assertTrue(templates._bool("true", True))  # non-bool returns default
        self.assertFalse(templates._bool(1, False))

    def test_cap_defaults(self) -> None:
        """_cap() returns defaults for empty input."""
        cap = templates._cap({})
        self.assertTrue(cap["show"])
        self.assertEqual(cap["anim"], "pop")
        self.assertEqual(cap["font"], "Poppins ExtraBold")
        self.assertEqual(cap["color"], "FFFFFF")
        self.assertEqual(cap["hi"], "00F0FF")
        self.assertEqual(cap["key"], "FFFFFF")
        self.assertEqual(cap["outline"], 7)
        self.assertEqual(cap["shadow"], 0)
        self.assertEqual(cap["size"], 132)
        self.assertEqual(cap["per"], 3)
        self.assertTrue(cap["upper"])
        self.assertEqual(cap["pop"], 112)
        self.assertEqual(cap["y"], 72)
        self.assertFalse(cap["bg"])
        self.assertEqual(cap["bgc"], "000000")

    def test_cap_custom_values(self) -> None:
        """_cap() uses custom values when provided."""
        cap = templates._cap(
            {
                "font": "Anton",
                "anim": "box",
                "show": False,
                "color": "ff0000",
                "size": 100,
            }
        )
        self.assertFalse(cap["show"])
        self.assertEqual(cap["anim"], "box")
        self.assertEqual(cap["font"], "Anton")
        self.assertEqual(cap["color"], "FF0000")
        self.assertEqual(cap["size"], 100)

    def test_cap_invalid_font_defaults(self) -> None:
        """_cap() defaults font when invalid."""
        cap = templates._cap({"font": "InvalidFont"})
        self.assertEqual(cap["font"], "Poppins ExtraBold")

    def test_cap_invalid_anim_defaults(self) -> None:
        """_cap() defaults anim when invalid."""
        cap = templates._cap({"anim": "invalid"})
        self.assertEqual(cap["anim"], "pop")

    def test_hook_defaults(self) -> None:
        """_hook() returns defaults for empty input."""
        hook = templates._hook({})
        self.assertTrue(hook["show"])
        self.assertEqual(hook["y"], 16)
        self.assertEqual(hook["font"], "Poppins ExtraBold")
        self.assertEqual(hook["color"], "14100E")
        self.assertTrue(hook["bg"])
        self.assertEqual(hook["bgc"], "FFFFFF")
        self.assertEqual(hook["outline"], 0)
        self.assertEqual(hook["size"], 96)
        self.assertFalse(hook["upper"])

    def test_hook_custom_values(self) -> None:
        """_hook() uses custom values when provided."""
        hook = templates._hook(
            {
                "show": False,
                "font": "Anton",
                "color": "ffffff",
                "size": 120,
            }
        )
        self.assertFalse(hook["show"])
        self.assertEqual(hook["font"], "Anton")
        self.assertEqual(hook["color"], "FFFFFF")
        self.assertEqual(hook["size"], 120)

    def test_box_valid(self) -> None:
        """_box() returns box dict for valid mapping."""
        box = templates._box({"x": 50, "y": 10, "w": 30, "h": 20})
        assert box is not None
        self.assertEqual(box["x"], 50)
        self.assertEqual(box["y"], 10)
        self.assertEqual(box["w"], 30)
        self.assertEqual(box["h"], 20)

    def test_box_invalid_returns_none(self) -> None:
        """_box() returns None for non-mapping."""
        self.assertIsNone(templates._box(None))
        self.assertIsNone(templates._box("string"))
        self.assertIsNone(templates._box([1, 2, 3]))

    def test_src_valid(self) -> None:
        """_src() returns source dict for valid mapping."""
        src = templates._src({"x": 0, "y": 0, "w": 100, "h": 100})
        assert src is not None
        self.assertEqual(src["x"], 0)
        self.assertEqual(src["w"], 100)

    def test_default_look_structure(self) -> None:
        """DEFAULT_LOOK has expected structure."""
        self.assertIn("cap", templates.DEFAULT_LOOK)
        self.assertIn("hook", templates.DEFAULT_LOOK)
        self.assertIn("cam", templates.DEFAULT_LOOK)
        self.assertIn("cam_style", templates.DEFAULT_LOOK)
        self.assertIn("layout", templates.DEFAULT_LOOK)
        self.assertEqual(templates.DEFAULT_LOOK["layout"], "blur")

    def test_builtin_templates(self) -> None:
        """BUILTIN contains expected templates."""
        self.assertEqual(len(templates.BUILTIN), 3)
        ids = [t["id"] for t in templates.BUILTIN]
        self.assertIn("bounce", ids)
        self.assertIn("hype", ids)
        self.assertIn("clean", ids)

    def test_builtin_bounce_is_default(self) -> None:
        """bounce template matches DEFAULT_LOOK."""
        bounce = next(t for t in templates.BUILTIN if t["id"] == "bounce")
        self.assertEqual(bounce["look"], templates.DEFAULT_LOOK)

    def test_builtin_hype_overrides(self) -> None:
        """hype template overrides specific values."""
        hype = next(t for t in templates.BUILTIN if t["id"] == "hype")
        self.assertEqual(hype["look"]["cap"]["font"], "Anton")

    def test_clean_look_defaults(self) -> None:
        """clean_look() returns DEFAULT_LOOK for non-mapping."""
        look = templates.clean_look(None)
        self.assertEqual(look, templates.DEFAULT_LOOK)

    def test_clean_look_processes_cap_hook(self) -> None:
        """clean_look() processes cap and hook sections."""
        look = templates.clean_look(
            {
                "cap": {"font": "Anton", "show": False},
                "hook": {"color": "ff0000"},
            }
        )
        self.assertEqual(look["cap"]["font"], "Anton")
        self.assertFalse(look["cap"]["show"])
        self.assertEqual(look["hook"]["color"], "FF0000")

    def test_clean_look_invalid_layout_defaults(self) -> None:
        """clean_look() defaults layout when invalid."""
        look = templates.clean_look({"layout": "invalid"})
        self.assertEqual(look["layout"], "blur")

    def test_clean_look_processes_cam_style(self) -> None:
        """clean_look() processes cam_style section."""
        look = templates.clean_look(
            {
                "cam_style": {"r": 20, "bw": 5, "bc": "ff0000"},
            }
        )
        self.assertEqual(look["cam_style"]["r"], 20)
        self.assertEqual(look["cam_style"]["bw"], 5)
        self.assertEqual(look["cam_style"]["bc"], "FF0000")

    def test_clean_look_processes_cam_src(self) -> None:
        """clean_look() processes cam_src and game_src."""
        look = templates.clean_look(
            {
                "cam": {"x": 10, "y": 20, "w": 30, "h": 40},
                "cam_src": {"x": 0, "y": 0, "w": 50, "h": 50},
            }
        )
        self.assertEqual(look["cam"]["x"], 10)
        self.assertEqual(look["cam_src"]["w"], 50)

    def test_for_legacy_builtin(self) -> None:
        """for_legacy() returns builtin look for known style."""
        look = templates.for_legacy(style="bounce", layout="zoom")
        self.assertEqual(look["layout"], "zoom")

    def test_for_legacy_unknown_style(self) -> None:
        """for_legacy() uses DEFAULT_LOOK for unknown style."""
        look = templates.for_legacy(style="unknown", layout="blur")
        self.assertEqual(look["layout"], "blur")

    def test_for_legacy_invalid_layout(self) -> None:
        """for_legacy() defaults layout when invalid."""
        look = templates.for_legacy(style="bounce", layout="invalid")
        self.assertEqual(look["layout"], "blur")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
