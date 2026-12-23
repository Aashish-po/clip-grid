"""Unit tests for app.presentation.aspects — aspect profiles and crop projection."""

from __future__ import annotations

import random
import unittest

from app.presentation.aspects import (
    PROFILES,
    crop_filter,
    profile_for,
    project,
)


class ProfileForTests(unittest.TestCase):
    def test_unknown_returns_9_16(self) -> None:
        self.assertEqual(profile_for("garbage"), PROFILES["9:16"])
        self.assertEqual(profile_for(""), PROFILES["9:16"])
        self.assertEqual(profile_for(None), PROFILES["9:16"])

    def test_known_profiles(self) -> None:
        for name in ("9:16", "4:5", "1:1", "16:9"):
            self.assertEqual(profile_for(name), PROFILES[name])


class ProfileInvariantTests(unittest.TestCase):
    def test_all_profiles_have_required_keys(self) -> None:
        for name, p in PROFILES.items():
            self.assertIn("name", p, name)
            self.assertIn("w", p, name)
            self.assertIn("h", p, name)
            self.assertIn("caption_band", p, name)
            self.assertIn("hook_y", p, name)
            self.assertIn("max_hook_w", p, name)
            self.assertIn("pip_w", p, name)
            self.assertIn("platform_bottom", p, name)
            self.assertIn("platform_right", p, name)
            self.assertIn("scale", p, name)


class CentreCropTests(unittest.TestCase):
    """At cx=cy=0.5, zoom=1 the crop is centred on the source image."""

    def _centre_distance(
        self, x: int, y: int, cw: int, ch: int, src_w: int, src_h: int
    ) -> float:
        crop_cx = x + cw / 2
        crop_cy = y + ch / 2
        return float(((crop_cx - src_w / 2) ** 2 + (crop_cy - src_h / 2) ** 2) ** 0.5)

    def test_9_16(self) -> None:
        x, y, cw, ch = project(
            {"cx": 0.5, "cy": 0.5, "zoom": 1.0}, 1920, 1080, PROFILES["9:16"]
        )
        self.assertLessEqual(self._centre_distance(x, y, cw, ch, 1920, 1080), 2)

    def test_4_5(self) -> None:
        x, y, cw, ch = project(
            {"cx": 0.5, "cy": 0.5, "zoom": 1.0}, 1920, 1080, PROFILES["4:5"]
        )
        self.assertLessEqual(self._centre_distance(x, y, cw, ch, 1920, 1080), 2)

    def test_1_1(self) -> None:
        x, y, cw, ch = project(
            {"cx": 0.5, "cy": 0.5, "zoom": 1.0}, 1920, 1080, PROFILES["1:1"]
        )
        self.assertLessEqual(self._centre_distance(x, y, cw, ch, 1920, 1080), 2)

    def test_16_9(self) -> None:
        x, y, cw, ch = project(
            {"cx": 0.5, "cy": 0.5, "zoom": 1.0}, 1920, 1080, PROFILES["16:9"]
        )
        self.assertLessEqual(self._centre_distance(x, y, cw, ch, 1920, 1080), 2)


class NineBySixteenPinnedTest(unittest.TestCase):
    """Exact values derived from the formula (no rounding variation)."""

    def test_9_16_exact_crop(self) -> None:
        # base_w = min(1920, 1080 * 1080/1920) = 607.5
        # zoom=1 → cw=608, ch=1080 (both even), x=656, y=0
        x, y, cw, ch = project(
            {"cx": 0.5, "cy": 0.5, "zoom": 1.0}, 1920, 1080, PROFILES["9:16"]
        )
        self.assertEqual(cw, 608)
        self.assertEqual(ch, 1080)
        self.assertEqual(x, 656)
        self.assertEqual(y, 0)


class PropertyTests(unittest.TestCase):
    """Property-based tests using a fixed seed for reproducibility."""

    def test_bounds_2000_tuples(self) -> None:
        rng = random.Random(42)
        for profile_name in PROFILES:
            profile = PROFILES[profile_name]
            for _ in range(500):
                src_w = rng.randint(100, 3840)
                src_h = rng.randint(100, 2160)
                # Ensure source is not so extreme it breaks the clamp logic
                cx = rng.uniform(0.1, 0.9)
                cy = rng.uniform(0.1, 0.9)
                zoom = rng.uniform(0.8, 1.5)
                frame = {"cx": cx, "cy": cy, "zoom": zoom}
                x, y, cw, ch = project(frame, src_w, src_h, profile)
                # Physical bounds
                self.assertGreaterEqual(
                    x, 0, f"x < 0 with {profile_name} @ {src_w}x{src_h}"
                )
                self.assertGreaterEqual(
                    y, 0, f"y < 0 with {profile_name} @ {src_w}x{src_h}"
                )
                self.assertLessEqual(x + cw, src_w, f"x+cw > src_w with {profile_name}")
                self.assertLessEqual(y + ch, src_h, f"y+ch > src_h with {profile_name}")
                # Even dimensions for yuv420p
                self.assertEqual(cw % 2, 0, f"cw odd with {profile_name}")
                self.assertEqual(ch % 2, 0, f"ch odd with {profile_name}")
                # Aspect ratio preserved: even rounding of both dims allows
                # width drift <= 1 (cw) + a (ch) px.
                a = profile["w"] / profile["h"]
                self.assertLessEqual(abs(cw - ch * a), a + 1 + 1e-9, profile_name)
                # Zoom clamped at zoom_max: crop never shrinks below max-upscale crop.
                base_w = min(src_w, src_h * a)
                base_h = base_w / a
                u1 = profile["h"] / base_h
                zoom_max = min(1.4, max(1.0, 2.0 / u1))
                min_ch = round(base_h / zoom_max / 2) * 2
                self.assertGreaterEqual(
                    ch, min_ch - 2, f"zoom exceeded with {profile_name}"
                )


class CropFilterTests(unittest.TestCase):
    def test_format(self) -> None:
        s = crop_filter(100, 50, 640, 360, PROFILES["16:9"])
        self.assertEqual(
            s,
            "crop=640:360:100:50,scale=1920:1080:flags=lanczos,setsar=1",
        )

    def test_with_9_16_pinned(self) -> None:
        # From NineBySixteenPinnedTest: x=656, y=0, cw=608, ch=1080
        s = crop_filter(656, 0, 608, 1080, PROFILES["9:16"])
        self.assertEqual(
            s,
            "crop=608:1080:656:0,scale=1080:1920:flags=lanczos,setsar=1",
        )
