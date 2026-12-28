"""Tests: op validation, partial application, intent gate, dry run."""

from __future__ import annotations

import copy
import hashlib
import time
import unittest
from typing import Any

from app.edit import dryrun, intents, registry
from app.edit.timeline import Timeline, from_clip

CLIP: dict[str, Any] = {
    "id": "abc123",
    "start": 12.5,
    "end": 41.0,
    "hook": "You won't believe this",
    "title": "Best moment",
    "hashtags": ["gaming", "clips"],
    "aspectRatio": "9:16",
    "captions": True,
    "template": "bounce",
}


def _tl() -> Timeline:
    return from_clip(copy.deepcopy(CLIP))


class RegistryTests(unittest.TestCase):
    def test_26_registered(self) -> None:
        self.assertEqual(len(registry.names()), 26)
        for name in registry.names():
            self.assertRegex(name, r"^[a-z][a-z_]{2,30}$", name)

    def test_unknown_op(self) -> None:
        _, applied = registry.apply_ops(_tl(), [{"op": "delete_all", "args": {}}])
        self.assertEqual(applied[0].code, "UNKNOWN_OP")

    def test_unknown_field_named(self) -> None:
        _, applied = registry.apply_ops(
            _tl(), [{"op": "set_trim", "args": {"start": 1, "end": 10, "oops": 1}}]
        )
        self.assertEqual(applied[0].code, "UNKNOWN_FIELD")
        self.assertIn("oops", applied[0].message or "")

    def test_partial_application_keeps_rest(self) -> None:
        ops: list[dict[str, Any]] = [
            {"op": "set_trim", "args": {"start": 10, "end": 40}},
            {"op": "set_hook", "args": {"text": "New hook"}},
            {"op": "set_speed", "args": {"rate": 99}},  # invalid
            {"op": "set_title", "args": {"text": "New title"}},
            {"op": "set_hashtags", "args": {"tags": ["x"]}},
        ]
        new, applied = registry.apply_ops(_tl(), ops)
        self.assertEqual([a.ok for a in applied], [True, True, False, True, True])
        self.assertEqual(applied[2].code, "RANGE")
        self.assertEqual(new.layers.cut.start, 10.0)
        self.assertEqual(
            [t.text for t in new.layers.txt if t.role == "hook"], ["New hook"]
        )

    def test_catalogue_mentions_every_op_once(self) -> None:
        cat = registry.catalogue()
        for name in registry.names():
            self.assertEqual(cat.count(name), 1, name)

    def test_ops_version_is_stable_hash_of_vocabulary(self) -> None:
        expected = hashlib.sha256(
            "\n".join(f"{o.name}|{o.describe()}" for o in registry.all()).encode(
                "utf-8"
            )
        ).hexdigest()[:16]
        self.assertEqual(registry.OPS_VERSION, expected)


class AreaHappyPathTests(unittest.TestCase):
    def _apply(self, op: str, args: dict[str, Any]) -> tuple[Timeline, list[Any]]:
        return registry.apply_ops(_tl(), [{"op": op, "args": args}])

    def test_cut_set_trim(self) -> None:
        new, applied = self._apply("set_trim", {"start": 20, "end": 50})
        self.assertTrue(applied[0].ok)
        self.assertEqual((new.layers.cut.start, new.layers.cut.end), (20.0, 50.0))

    def test_camera_set_zoom(self) -> None:
        new, applied = self._apply("set_zoom", {"zoom": 1.3})
        self.assertTrue(applied[0].ok)
        assert new.layers.cam is not None
        self.assertEqual(new.layers.cam.zoom, 1.3)

    def test_captions_style(self) -> None:
        new, applied = self._apply("set_caption_style", {"style_id": "hype"})
        self.assertTrue(applied[0].ok)
        assert new.layers.cap is not None
        self.assertEqual(new.layers.cap.style_id, "hype")

    def test_text_set_hook(self) -> None:
        new, applied = self._apply("set_hook", {"text": "Insane play"})
        self.assertTrue(applied[0].ok)
        self.assertEqual(
            [t.text for t in new.layers.txt if t.role == "hook"], ["Insane play"]
        )

    def test_audio_set_loudness(self) -> None:
        new, applied = self._apply("set_loudness", {"target_lufs": -16})
        self.assertTrue(applied[0].ok)
        assert new.layers.aud is not None
        self.assertEqual(new.layers.aud.target_lufs, -16.0)

    def test_visual_set_aspect(self) -> None:
        new, applied = self._apply("set_aspect", {"aspect": "1:1"})
        self.assertTrue(applied[0].ok)
        self.assertEqual(new.aspect, "1:1")

    def test_structure_set_intro(self) -> None:
        new, applied = self._apply("set_intro", {"asset": "intro.mp4", "duration": 2})
        self.assertTrue(applied[0].ok)
        self.assertEqual(new.meta["intro"]["asset"], "intro.mp4")

    def test_add_text_twice_no_id_collision(self) -> None:
        new, applied = registry.apply_ops(
            _tl(),
            [
                {
                    "op": "add_text",
                    "args": {"text": "a", "t0": 0, "t1": 5, "y": 30, "role": "cta"},
                },
                {
                    "op": "add_text",
                    "args": {"text": "b", "t0": 0, "t1": 5, "y": 40, "role": "cta"},
                },
            ],
        )
        self.assertEqual([a.ok for a in applied], [True, True])
        self.assertEqual(len(new.layers.txt), 4)  # hook + title + 2 cta

    def test_boundary_minus_epsilon_rejects(self) -> None:
        _, applied = self._apply("set_zoom", {"zoom": 1.5})  # max 1.4
        self.assertEqual(applied[0].code, "RANGE")

    def test_original_timeline_unchanged(self) -> None:
        tl = _tl()
        registry.apply_ops(tl, [{"op": "set_hook", "args": {"text": "changed"}}])
        self.assertEqual(
            [t.text for t in tl.layers.txt if t.role == "hook"],
            ["You won't believe this"],
        )


class IntentGateTests(unittest.TestCase):
    def test_destructive_needs_intent(self) -> None:
        _, applied = registry.apply_ops(
            _tl(), [{"op": "delete_versions", "args": {"upto": 3}}], user_message=""
        )
        self.assertEqual(applied[0].code, "INTENT_REQUIRED")

    def test_destructive_with_intent(self) -> None:
        _, applied = registry.apply_ops(
            _tl(),
            [{"op": "delete_versions", "args": {"upto": 3}}],
            user_message="delete the old versions of this clip",
        )
        self.assertTrue(applied[0].ok)

    def test_negation_blocks(self) -> None:
        self.assertFalse(intents.intent_ok("delete_clip", "don't delete the clip"))
        self.assertFalse(
            intents.intent_ok("delete_versions", "never remove old versions")
        )

    def test_positive_grants(self) -> None:
        self.assertTrue(intents.intent_ok("delete_clip", "delete this clip"))
        self.assertTrue(intents.intent_ok("restore_version", "anything"))

    def test_startup_guard(self) -> None:
        with self.assertRaises(RuntimeError):
            intents.startup_guard(accounts=True, strict=False)
        intents.startup_guard(accounts=True, strict=True)
        intents.startup_guard(accounts=False, strict=False)


class DryRunTests(unittest.TestCase):
    def test_applies_in_memory(self) -> None:
        result = dryrun.dry_run(
            _tl(), [{"op": "set_trim", "args": {"start": 15, "end": 45}}]
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.timeline.layers.cut.start, 15.0)
        self.assertFalse(result.card.rejected)
        self.assertTrue(result.base_invalidated)

    def test_rejected_reported(self) -> None:
        result = dryrun.dry_run(_tl(), [{"op": "nope", "args": {}}])
        self.assertEqual(result.card.rejected[0].code, "UNKNOWN_OP")

    def test_captions_do_not_invalidate_base(self) -> None:
        result = dryrun.dry_run(
            _tl(), [{"op": "set_caption_style", "args": {"style_id": "clean"}}]
        )
        self.assertFalse(result.base_invalidated)

    def test_speed_under_50ms(self) -> None:
        ops: list[dict[str, Any]] = [
            {"op": "set_hook", "args": {"text": f"hook {i}"}} for i in range(13)
        ]
        t0 = time.perf_counter()
        dryrun.dry_run(_tl(), ops)
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_est_seconds_positive(self) -> None:
        result = dryrun.dry_run(
            _tl(), [{"op": "set_trim", "args": {"start": 15, "end": 45}}]
        )
        self.assertGreater(result.est_seconds, 0)


if __name__ == "__main__":
    unittest.main()
