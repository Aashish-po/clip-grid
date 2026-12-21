"""Cost guardrail tests (plan 04, UN-10): budgets never overrun, 0 = unlimited,
and an exhausted budget still completes with local scoring.

Run: python tests/test_budget.py
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sqlalchemy as sa

from app import brain, config, ctx, db, usage

VIDEO = "a test video"


def _fresh_db(tmp: str) -> Any:
    engine = sa.create_engine(f"sqlite:///{(Path(tmp) / 'b.db').as_posix()}")
    db.meta.create_all(engine)
    return engine


def _spend(
    engine: Any,
    uid: str,
    tokens: int,
    purpose: str = "scoring",
    place: str = VIDEO,
    when: float | None = None,
) -> None:
    with engine.begin() as c:
        c.execute(
            db.usage.insert().values(
                user_id=uid,
                t=time.time() if when is None else when,
                tokens_in=tokens,
                tokens_out=0,
                purpose=purpose,
                creator=None,
                place=place,
            )
        )


class BudgetHelpersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _fresh_db(self.tmp.name)
        self.patches = [
            patch.object(db, "engine", self.engine),
            patch.object(usage, "_where", usage.threading.local()),
        ]
        for p in self.patches:
            p.start()
        usage.set_context(creator=None, where=VIDEO)
        self.token = ctx._uid.set("user1")

    def tearDown(self) -> None:
        ctx._uid.reset(self.token)
        for p in self.patches:
            p.stop()
        self.engine.dispose()  # Windows keeps the sqlite file locked until the pool is closed
        self.tmp.cleanup()

    def test_spent_sums(self) -> None:
        _spend(self.engine, "user1", 100)
        _spend(self.engine, "user1", 50, purpose="review")
        _spend(self.engine, "user2", 900)  # someone else's spend is not yours
        _spend(self.engine, "user1", 400, place="another video")
        self.assertEqual(usage.spent_today(), 550)
        self.assertEqual(usage.spent_today("user2"), 900)
        self.assertEqual(usage.spent_for_video(VIDEO), 150)
        self.assertEqual(usage.spent_for_video(""), 0)

    def test_yesterday_does_not_count(self) -> None:
        _spend(self.engine, "user1", 500, when=time.time() - 2 * 86400)
        self.assertEqual(usage.spent_today(), 0)

    def test_zero_means_unlimited(self) -> None:
        _spend(self.engine, "user1", 10**6)
        self.assertTrue(usage.allows("user1", 10**6, 0, 0))

    def test_video_budget(self) -> None:
        _spend(self.engine, "user1", 900)
        self.assertTrue(usage.allows("user1", 100, 1000, 0))
        self.assertFalse(usage.allows("user1", 101, 1000, 0))

    def test_day_budget(self) -> None:
        _spend(self.engine, "user1", 900, place="one")
        _spend(self.engine, "user1", 50, place="two")
        self.assertTrue(usage.allows("user1", 50, 0, 1000))
        self.assertFalse(usage.allows("user1", 51, 0, 1000))

    def test_no_user_is_unlimited(self) -> None:
        ctx._uid.set(None)
        self.assertTrue(usage.allows(None, 10**6, 1, 1))
        self.assertEqual(usage.spent_today(), 0)
        self.assertEqual(usage.spent_for_video(VIDEO), 0)


class BrainBudgetTests(unittest.TestCase):
    """find_clips with a mocked provider under a 1,000-token budget never spends 1,001."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _fresh_db(self.tmp.name)
        self.patches = [
            patch.object(db, "engine", self.engine),
            patch.object(usage, "_where", usage.threading.local()),
        ]
        for p in self.patches:
            p.start()
        usage.set_context(creator=None, where=VIDEO)
        self.token = ctx._uid.set("user1")

    def tearDown(self) -> None:
        ctx._uid.reset(self.token)
        for p in self.patches:
            p.stop()
        self.engine.dispose()  # Windows keeps the sqlite file locked until the pool is closed
        self.tmp.cleanup()

    def _words(self, n: int = 67, step: float = 30.0) -> list[dict[str, Any]]:
        return [
            {"w": f"word{i}.", "s": i * step, "e": i * step + step - 5}
            for i in range(n)
        ]

    def _run(
        self, spent_per_call: int, out: Any = None, budget: int = 1000
    ) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
        calls = [0]

        def fake_ask(
            prompt: str,
            schema: Any = None,
            purpose: str = "AI call",
            timeout: Any = None,
        ) -> Any:
            calls[0] += 1
            usage.record(spent_per_call, 0, purpose)
            return out if out is not None else [], "mock-model", spent_per_call

        words = self._words()
        with (
            patch.object(brain, "ask_ai", side_effect=fake_ask),
            patch.object(config, "AI_VIDEO_BUDGET_TOKENS", budget),
            patch.object(config, "AI_DAY_BUDGET_TOKENS", 0),
        ):
            clips, info = brain.find_clips(
                words,
                [0.0] * 2200,
                2200.0,
                "t",
                "u",
                max_clips=2,
                min_len=10,
                max_len=40,
            )
        return clips, info, calls[0]

    def test_no_overrun(self) -> None:
        """400 a call with a 1,000 budget: one call is let through, the next (~900 estimated
        plus the 400 already spent) is refused, so the total never passes 1,000."""
        _clips, info, calls = self._run(spent_per_call=400)
        self.assertLessEqual(usage.spent_for_video(VIDEO), 1000)
        self.assertTrue(info["degraded"])
        self.assertEqual(calls, 1)

    def test_degradation_completes_with_local_scoring(self) -> None:
        """A budget too small for even one call still returns clips, picked locally, and says so."""
        _clips, info, calls = self._run(spent_per_call=1000, budget=100)
        self.assertEqual(calls, 0)
        self.assertTrue(info["degraded"])
        self.assertIn("AI budget is used up", info["note"])

    def test_no_budget_spends_as_before(self) -> None:
        with (
            patch.object(brain, "ask_ai", return_value=([], "mock", 500)),
            patch.object(config, "AI_VIDEO_BUDGET_TOKENS", 0),
            patch.object(config, "AI_DAY_BUDGET_TOKENS", 0),
        ):
            _clips, info = brain.find_clips(
                self._words(),
                [0.0] * 500,
                500.0,
                "t",
                "u",
                max_clips=2,
                min_len=10,
                max_len=40,
            )
        self.assertFalse(info["degraded"])
        self.assertEqual(info["note"], "")

    def test_per_purpose_accounting(self) -> None:
        """Rows keep their purpose, so review cost is attributable apart from scoring."""
        with patch.object(
            brain,
            "ask_ai",
            side_effect=lambda *a, **k: (usage.record(10, 5, "review"), ([], "m", 15))[
                1
            ],
        ):
            brain.find_clips(
                self._words(),
                [0.0] * 500,
                500.0,
                "t",
                "u",
                max_clips=2,
                min_len=10,
                max_len=40,
            )
        with self.engine.connect() as c:
            purposes = {r[0] for r in c.execute(sa.select(db.usage.c.purpose))}
        self.assertEqual(purposes, {"review"})


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
