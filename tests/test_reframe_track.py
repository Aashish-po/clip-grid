"""Face identity tracking : one id per face per shot."""

from __future__ import annotations

import unittest

from app.reframe.track import Tracker


class TrackerTests(unittest.TestCase):
    def test_same_face_keeps_one_id(self) -> None:
        tr = Tracker()
        a = tr.update(0.0, [(100, 100, 50, 50)])
        b = tr.update(0.1, [(104, 101, 50, 50)])
        self.assertEqual(list(a), list(b))

    def test_new_face_after_gap_gets_new_id(self) -> None:
        tr = Tracker(timeout=0.5)
        first = tr.update(0.0, [(100, 100, 50, 50)])
        later = tr.update(2.0, [(100, 100, 50, 50)])
        self.assertNotEqual(list(first), list(later))

    def test_short_occlusion_recovers_same_track(self) -> None:
        tr = Tracker(timeout=0.5)
        first = tr.update(0.0, [(100, 100, 50, 50)])
        tr.update(0.2, [])
        back = tr.update(0.4, [(102, 100, 50, 50)])
        self.assertEqual(list(first), list(back))

    def test_crossing_faces_do_not_swap_ids(self) -> None:
        tr = Tracker()
        left, right = (100, 100, 50, 50), (300, 100, 50, 50)
        ids = tr.update(0.0, [left, right])
        left_id = next(i for i, b in ids.items() if b == left)
        right_id = next(i for i, b in ids.items() if b == right)
        # they walk toward each other at a realistic speed and cross
        for k in range(1, 21):
            lx = 100 + 10 * k
            rx = 300 - 10 * k
            ids = tr.update(k / 30, [(lx, 100, 50, 50), (rx, 100, 50, 50)])
        # after crossing, the face that started left is now right of the other
        self.assertGreater(ids[left_id][0], ids[right_id][0])

    def test_two_faces_two_ids(self) -> None:
        tr = Tracker()
        ids = tr.update(0.0, [(0, 0, 10, 10), (500, 0, 10, 10)])
        self.assertEqual(len(set(ids)), 2)


if __name__ == "__main__":
    unittest.main()
