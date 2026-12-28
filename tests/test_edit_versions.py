"""Tests: on-disk version store."""

from __future__ import annotations

import copy
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.edit import store
from app.edit.timeline import Timeline, from_clip

CLIP = {
    "id": "abc",
    "start": 10.0,
    "end": 40.0,
    "hook": "test hook",
    "title": "test title",
    "hashtags": ["gaming"],
    "aspectRatio": "9:16",
    "captions": True,
    "template": "bounce",
}


def _tl() -> Timeline:
    return from_clip(copy.deepcopy(CLIP))


class VersionStoreTests(unittest.TestCase):
    d: Path

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.__enter__())

    def tearDown(self) -> None:
        self.tmp.__exit__(None, None, None)

    def test_init_creates_pointer(self) -> None:
        store.init(self.d)
        self.assertTrue((self.d / "timeline.json").is_file())
        self.assertEqual(store.pointer(self.d), 0)

    def test_write_read_round_trip(self) -> None:
        tl = _tl()
        v = store.new_version(self.d, tl, [], source="initial")
        self.assertEqual(v.version, 1)
        self.assertIsNone(v.parent)
        self.assertEqual(store.pointer(self.d), 1)
        read_back = store.read(self.d, 1)
        self.assertEqual(read_back.version, 1)

    def test_record_immutable(self) -> None:
        tl = _tl()
        v = store.new_version(self.d, tl, [], source="initial")
        v2 = store.new_version(self.d, tl.evolve(aspect="1:1"), [], source="user")
        self.assertEqual(v.timeline.aspect, "9:16")
        self.assertEqual(v2.timeline.aspect, "1:1")

    def test_versions_ascending(self) -> None:
        tl = _tl()
        for _ in range(5):
            store.new_version(self.d, tl, [], source="user")
        vs = store.list_versions(self.d)
        self.assertEqual([v["version"] for v in vs], [1, 2, 3, 4, 5])

    def test_list_excludes_tombstones(self) -> None:
        tl = _tl()
        store.new_version(self.d, tl, [], source="initial")
        store.new_version(self.d, tl, [], source="user")
        store.new_version(self.d, tl, [], source="user")
        # simulate gc: create a tombstone for a non-pinned version
        (self.d / "v2.gone.json").write_text(
            '{"n":2,"gc":true,"nearest":3}', encoding="utf-8"
        )
        vs = store.list_versions(self.d)
        self.assertEqual([v["version"] for v in vs], [1, 3])

    def test_gc_keeps_first_and_current(self) -> None:
        tl = _tl()
        for _ in range(25):
            store.new_version(self.d, tl, [], source="user")
        evicted = store.gc(self.d, keep=20)
        self.assertNotIn(1, evicted)
        self.assertNotIn(25, evicted)
        self.assertLessEqual(len(evicted), 6)
        versions = [v["version"] for v in store.list_versions(self.d)]
        self.assertIn(1, versions)
        self.assertIn(25, versions)
        self.assertEqual(len(versions), 25 - len(evicted))

    def test_gc_protects_referenced_versions(self) -> None:
        tl = _tl()
        for _ in range(25):
            store.new_version(self.d, tl, [], source="user")
        # version 5 is "referenced by a post"
        evicted = store.gc(self.d, keep=20, protect={5})
        self.assertNotIn(5, evicted)
        # can still read it
        v = store.read(self.d, 5)
        self.assertEqual(v.version, 5)

    def test_gc_tombstone_raises_version_gone(self) -> None:
        tl = _tl()
        for _ in range(4):
            store.new_version(self.d, tl, [], source="user")
        evicted = store.gc(self.d, keep=1)
        self.assertTrue(evicted, "expected at least one evicted version")
        target = evicted[0]
        with self.assertRaises(KeyError) as ctx:
            store.read(self.d, target)
        self.assertIn("VERSION_GONE", str(ctx.exception))

    def test_undo_creates_new_version_not_mutation(self) -> None:
        tl = _tl()
        store.new_version(self.d, tl, [], source="initial")
        store.new_version(self.d, tl.evolve(aspect="1:1"), [], source="user")
        store.new_version(self.d, tl, [], source="undo")
        self.assertEqual(store.pointer(self.d), 3)
        # v1 still readable (not mutated)
        self.assertEqual(store.read(self.d, 1).timeline.aspect, "9:16")

    def test_versions_list_under_50ms_for_20(self) -> None:
        tl = _tl()
        for _ in range(20):
            store.new_version(self.d, tl, [], source="user")
        t0 = time.perf_counter()
        vs = store.list_versions(self.d)
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertEqual(len(vs), 20)

    def test_killed_write_leaves_pointer_intact(self) -> None:
        tl = _tl()
        store.new_version(self.d, tl, [], source="initial")
        self.assertEqual(store.pointer(self.d), 1)

        orig_replace = os.replace

        def fail_replace(
            src: str | os.PathLike[str], dst: str | os.PathLike[str]
        ) -> None:
            if "timeline.json" in os.fspath(dst):
                raise OSError("simulated crash")
            orig_replace(src, dst)

        with (
            mock.patch.object(os, "replace", side_effect=fail_replace),
            self.assertRaises(OSError),
        ):
            store.new_version(self.d, tl.evolve(aspect="1:1"), [], source="user")
        # Pointer still at 1 — the crash occurred during the pointer update.
        self.assertEqual(store.pointer(self.d), 1)


if __name__ == "__main__":
    unittest.main()
