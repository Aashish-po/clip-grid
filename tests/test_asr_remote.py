"""Remote GPU ASR hardening (plan 03 / SP-09)."""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from app import transcribe


class RetryTests(unittest.TestCase):
    def test_retries_then_succeeds(self) -> None:
        calls = []

        def flaky() -> str:
            calls.append(1)
            if len(calls) < 3:
                raise OSError("502")
            return "ok"

        with patch.object(transcribe.time, "sleep"):
            self.assertEqual(transcribe._retry(flaky, attempts=3, base_ms=1), "ok")
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_attempts(self) -> None:
        calls = []

        def dead() -> str:
            calls.append(1)
            raise OSError("down")

        with patch.object(transcribe.time, "sleep"), self.assertRaises(OSError):
            transcribe._retry(dead, attempts=3, base_ms=1)
        self.assertEqual(len(calls), 3)

    def test_total_backoff_is_bounded(self) -> None:
        slept = []

        def dead() -> str:
            raise OSError("down")

        with (
            patch.object(transcribe.time, "sleep", slept.append),
            self.assertRaises(OSError),
        ):
            transcribe._retry(dead, attempts=3, base_ms=500)
        # 0.5 + 1.0 = 1.5 s before the third attempt; jitter is +-20%
        self.assertLessEqual(sum(slept), 1.5 * 1.2 + 0.01)


class HealthTests(unittest.TestCase):
    def setUp(self) -> None:
        # each test starts with no cached probe and no open circuit
        self._patches = [
            patch.object(transcribe, "_remote_checked_at", 0.0),
            patch.object(transcribe, "_remote_down_until", 0.0),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in self._patches:
            p.stop()

    def test_unset_remote_issues_no_http(self) -> None:
        with patch.object(transcribe, "REMOTE", ""), patch("httpx.get") as get:
            self.assertFalse(transcribe._remote_health())
        get.assert_not_called()

    def test_healthy_worker(self) -> None:
        class R:
            status_code = 200

            def json(self):
                return {"ok": True}

        with (
            patch.object(transcribe, "REMOTE", "http://gpu"),
            patch("httpx.get", return_value=R()),
        ):
            self.assertTrue(transcribe._remote_health())

    def test_unreachable_marks_down_window(self) -> None:
        with (
            patch.object(transcribe, "REMOTE", "http://gpu"),
            patch.object(transcribe, "_remote_down_until", 0.0),
            patch("httpx.get", side_effect=OSError("refused")),
        ):
            self.assertFalse(transcribe._remote_health())
            self.assertGreater(transcribe._remote_down_until, time.time())

    def test_probe_timeout_is_one_second(self) -> None:
        seen = {}

        def fake_get(url, **kw):
            seen.update(kw)
            raise OSError("slow")

        with (
            patch.object(transcribe, "REMOTE", "http://gpu"),
            patch.object(transcribe, "_remote_down_until", 0.0),
            patch("httpx.get", fake_get),
        ):
            transcribe._remote_health()
        self.assertLessEqual(seen["timeout"], 1.0)


if __name__ == "__main__":
    unittest.main()
