"""Dry run: purity, timing, change card, base invalidation, estimate."""

from __future__ import annotations

import unittest
import unittest.mock
from typing import Any

from app.edit.dryrun import dry_run
from app.edit.timeline import Timeline, from_clip

CLIP: dict[str, Any] = {
    "id": "abc123",
    "start": 12.5,
    "end": 41.0,
    "hook": "hook",
    "title": "title",
    "captions": True,
    "template": "bounce",
}


def _t() -> Timeline:
    return from_clip(CLIP)


class PurityTests(unittest.TestCase):
    def test_no_subprocess_disk_or_bump(self) -> None:
        with (
            unittest.mock.patch("subprocess.run") as sp,
            unittest.mock.patch(
                "builtins.open", side_effect=AssertionError("disk write")
            ),
            unittest.mock.patch("app.ctx.bump") as bump,
        ):
            dry_run(_t(), [{"op": "set_hook", "args": {"text": "hi"}}])
            sp.assert_not_called()
            bump.assert_not_called()

    def test_bad_ops_yield_resulting_timeline_valid(self) -> None:
        result = dry_run(_t(), [{"op": "bogus", "args": {}}])
        self.assertTrue(result.ok)
        self.assertEqual(result.card.rejected[0].code, "UNKNOWN_OP")


class TimingTests(unittest.TestCase):
    def test_26_ops_under_50ms(self) -> None:
        ops: list[dict[str, Any]] = []
        i = 0
        for name in [
            "set_caption_position",
            "set_caption_mode",
            "set_caption_style",
            "set_hook",
            "set_title",
        ]:
            for _ in range(6):
                i += 1
                args: dict[str, Any]
                if name == "set_caption_position":
                    args = {"y": float(i % 100)}
                elif name == "set_caption_mode":
                    args = {"mode": ["word", "phrase", "sentence"][i % 3]}
                elif name == "set_caption_style":
                    args = {"style_id": f"s{i}"}
                elif name == "set_hook":
                    args = {"text": f"hook {i}"}
                else:
                    args = {"text": f"title {i}"}
                ops.append({"op": name, "args": args})
        self.assertLessEqual(len(ops), 30)
        result = dry_run(_t(), ops)
        self.assertLess(result.elapsed_ms, 50.0, f"{result.elapsed_ms:.1f} ms")
        self.assertTrue(all(a.ok for a in result.applied))


class CardTests(unittest.TestCase):
    def test_summary_and_changes(self) -> None:
        result = dry_run(
            _t(),
            [{"op": "set_aspect", "args": {"aspect": "1:1"}}],
        )
        self.assertIn("aspect", result.card.summary)
        self.assertTrue(any("aspect" in c.human for c in result.card.changes))

    def test_base_invalidated_on_trim(self) -> None:
        result = dry_run(
            _t(), [{"op": "set_trim", "args": {"start": 13.0, "end": 41.0}}]
        )
        self.assertTrue(result.base_invalidated)
        self.assertGreater(result.est_seconds, 0)

    def test_base_not_invalidated_on_caption_edit(self) -> None:
        result = dry_run(
            _t(), [{"op": "set_caption_style", "args": {"style_id": "clean"}}]
        )
        self.assertFalse(result.base_invalidated)


class EstTests(unittest.TestCase):
    def test_est_seconds_positive(self) -> None:
        result = dry_run(_t(), [{"op": "set_loudness", "args": {"target_lufs": -16.0}}])
        self.assertGreater(result.est_seconds, 0.0)


if __name__ == "__main__":
    unittest.main()
