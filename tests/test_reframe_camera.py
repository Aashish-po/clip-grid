"""Virtual camera : dead zone, spring settle, zoom cap."""

from __future__ import annotations

import unittest

from app.reframe.camera import DeadZone, Spring, max_zoom, median3


class CameraTests(unittest.TestCase):
    def test_dead_zone_holds_inside(self) -> None:
        dz = DeadZone(half_width=10, half_height=8)
        self.assertEqual(dz.apply(5, 5), (0.0, 0.0))
        self.assertEqual(dz.apply(-5, -5), (0.0, 0.0))

    def test_dead_zone_moves_when_target_leaves(self) -> None:
        dz = DeadZone(half_width=10, half_height=8)
        self.assertEqual(dz.apply(30, 0), (20.0, 0.0))

    def test_spring_settles_within_one_second(self) -> None:
        # RF-05 acceptance: 2% of target within 1 s. Needs omega >= ~6.9 rad/s,
        # so the default is 1.1 Hz; the plan's 0.75 Hz is still settable.
        s = Spring(fps=30)
        for _ in range(30):
            s.step(100)
        self.assertAlmostEqual(s.pos, 100, delta=2)

    def test_spring_no_overshoot(self) -> None:
        s = Spring(fps=30)
        peak = max(s.step(100) for _ in range(120))
        self.assertLessEqual(peak, 100.5)

    def test_cut_is_instant(self) -> None:
        s = Spring()
        s.step(50)
        self.assertEqual(s.cut(100), 100.0)

    def test_max_zoom_is_resolution_bound(self) -> None:
        self.assertEqual(max_zoom(400), 1.0)
        self.assertAlmostEqual(max_zoom(1000), 1000 / 873)
        self.assertEqual(max_zoom(5000), 1.4)

    def test_median3(self) -> None:
        self.assertEqual(median3([3, 1, 2]), 2)


if __name__ == "__main__":
    unittest.main()
