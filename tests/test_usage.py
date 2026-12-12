"""Unit tests for app/usage.py - AI token usage tracking."""

from __future__ import annotations

import time
import unittest
from unittest.mock import MagicMock, patch

from app import usage


class UsageTests(unittest.TestCase):
    def setUp(self) -> None:
        usage._brief.clear()

    def test_set_context(self) -> None:
        """set_context() stores creator and where."""
        usage.set_context("creator1", "video1")
        self.assertEqual(usage._where.creator, "creator1")
        self.assertEqual(usage._where.where, "video1")

    def test_set_context_none(self) -> None:
        """set_context() accepts None values."""
        usage.set_context(None, None)
        self.assertIsNone(usage._where.creator)
        self.assertIsNone(usage._where.where)

    @patch("app.usage.ctx.uid_or_none", return_value=None)
    def test_record_no_user(self, mock_uid: MagicMock) -> None:
        """record() returns early when no user."""
        usage.record(100, 50, "test")
        # Should not raise, just return

    @patch("app.usage.ctx.uid_or_none", return_value="user1")
    @patch("app.usage.db.engine")
    @patch("app.usage.ctx.bump")
    def test_record_inserts_usage(
        self, mock_bump: MagicMock, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """record() inserts usage into database."""
        mock_conn = MagicMock()
        mock_engine.begin.return_value.__enter__.return_value = mock_conn

        usage.record(100, 50, "clips_found")

        mock_conn.execute.assert_called()
        stmt = mock_conn.execute.call_args[0][0]
        self.assertTrue(str(stmt).strip().lower().startswith("insert into usage"))
        params = stmt.compile().params
        self.assertEqual(params["tokens_in"], 100)
        self.assertEqual(params["tokens_out"], 50)
        self.assertEqual(params["purpose"], "clips_found")
        mock_bump.assert_called_once_with("user1")

    @patch("app.usage.ctx.uid_or_none", return_value="user1")
    @patch("app.usage.db.engine")
    def test_record_clamps_negative_tokens(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """record() clamps negative tokens to 0."""
        mock_conn = MagicMock()
        mock_engine.begin.return_value.__enter__.return_value = mock_conn

        usage.record(-10, -5, "test")

        mock_conn.execute.assert_called()
        stmt = mock_conn.execute.call_args[0][0]
        params = stmt.compile().params
        self.assertEqual(params["tokens_in"], 0)
        self.assertEqual(params["tokens_out"], 0)

    @patch("app.usage.ctx.uid_or_none", return_value="user1")
    @patch("app.usage.db.engine")
    def test_record_truncates_purpose(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """record() truncates purpose to 60 chars."""
        mock_conn = MagicMock()
        mock_engine.begin.return_value.__enter__.return_value = mock_conn

        long_purpose = "x" * 100
        usage.record(10, 10, long_purpose)

        mock_conn.execute.assert_called()
        stmt = mock_conn.execute.call_args[0][0]
        params = stmt.compile().params
        self.assertEqual(len(params["purpose"]), 60)

    @patch("app.usage.ctx.uid_or_none", return_value="user1")
    @patch("app.usage.db.engine")
    def test_record_truncates_place(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """record() truncates place to 200 chars."""
        mock_conn = MagicMock()
        mock_engine.begin.return_value.__enter__.return_value = mock_conn

        usage.set_context("creator", "x" * 300)
        usage.record(10, 10, "test")

        mock_conn.execute.assert_called()
        stmt = mock_conn.execute.call_args[0][0]
        params = stmt.compile().params
        self.assertEqual(len(params["place"]), 200)

    def test_forget_user(self) -> None:
        """forget() removes user from brief cache."""
        usage._brief["user1"] = (time.time(), {"today_calls": 5})
        usage.forget("user1")
        self.assertNotIn("user1", usage._brief)

    def test_forget_all(self) -> None:
        """forget_all() clears entire brief cache."""
        usage._brief["user1"] = (time.time(), {"today_calls": 5})
        usage._brief["user2"] = (time.time(), {"today_calls": 3})
        usage.forget_all()
        self.assertEqual(usage._brief, {})

    def test_day_formatting(self) -> None:
        """_day() formats timestamp as YYYY-MM-DD."""
        ts = time.mktime((2024, 1, 15, 10, 30, 0, 0, 0, -1))
        self.assertEqual(usage._day(ts), "2024-01-15")

    def test_tokens_column(self) -> None:
        """_tokens() returns sum of in and out columns."""
        # Just verify it returns a column element
        tokens = usage._tokens()
        self.assertIsNotNone(tokens)

    @patch("app.usage.db.engine")
    @patch("app.usage.ai.problem", {"text": "", "at": 0})
    @patch("app.usage.ai.models", return_value=["gemini-1.5"])
    @patch("app.usage.ai.label", return_value="gemini")
    @patch("app.usage.ai.ready", return_value=True)
    @patch("app.usage.ctx.uid", return_value="user1")
    def test_brief_returns_cached(
        self,
        mock_uid: MagicMock,
        mock_ready: MagicMock,
        mock_label: MagicMock,
        mock_models: MagicMock,
        mock_engine: MagicMock,
    ) -> None:
        """brief() returns cached data within 10 seconds."""
        usage._brief["user1"] = (time.time(), {"today_calls": 5, "today_tokens": 1000})
        result = usage.brief()
        self.assertEqual(result["today_calls"], 5)
        self.assertEqual(result["today_tokens"], 1000)
        mock_engine.connect.assert_not_called()

    @patch("app.usage.db.engine")
    @patch("app.usage.ai.problem", {"text": "error", "at": time.time()})
    @patch("app.usage.ai.models", return_value=["gemini-1.5"])
    @patch("app.usage.ai.label", return_value="gemini")
    @patch("app.usage.ai.ready", return_value=True)
    @patch("app.usage.ctx.uid", return_value="user1")
    def test_brief_includes_problem(
        self,
        mock_uid: MagicMock,
        mock_ready: MagicMock,
        mock_label: MagicMock,
        mock_models: MagicMock,
        mock_engine: MagicMock,
    ) -> None:
        """brief() includes AI problem when recent."""
        mock_conn = MagicMock()
        mock_conn.execute.return_value.one.return_value = (0, 0)
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        result = usage.brief()
        self.assertEqual(result["problem"], "error")

    @patch("app.usage.db.engine")
    @patch("app.usage.ai.problem", {"text": "error", "at": 0})
    @patch("app.usage.ai.models", return_value=["gemini-1.5"])
    @patch("app.usage.ai.label", return_value="gemini")
    @patch("app.usage.ai.ready", return_value=True)
    @patch("app.usage.ctx.uid", return_value="user1")
    def test_brief_excludes_old_problem(
        self,
        mock_uid: MagicMock,
        mock_ready: MagicMock,
        mock_label: MagicMock,
        mock_models: MagicMock,
        mock_engine: MagicMock,
    ) -> None:
        """brief() excludes AI problem older than 6 hours."""
        mock_conn = MagicMock()
        mock_conn.execute.return_value.one.return_value = (0, 0)
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        result = usage.brief()
        self.assertEqual(result["problem"], "")

    @patch("app.usage.ctx.uid", return_value="user1")
    @patch("app.usage.db.engine")
    def test_summary_queries_database(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """summary() queries database for all statistics."""
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = [
            MagicMock(one=MagicMock(return_value=(10, 5000))),  # totals
            [],  # by_purpose
            [],  # by_creator
            [],  # daily
            [],  # recent
        ]
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        with patch("app.usage.brief", return_value={"ready": True}):
            result = usage.summary({})

        self.assertEqual(result["calls_total"], 10)
        self.assertEqual(result["tokens_total"], 5000)

    @patch("app.usage.ctx.uid", return_value="user1")
    @patch("app.usage.db.engine")
    def test_summary_by_purpose(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """summary() includes by_purpose breakdown."""
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = [
            MagicMock(one=MagicMock(return_value=(10, 5000))),
            [("purpose1", 3000, 5), ("purpose2", 2000, 5)],  # by_purpose
            [],  # by_creator
            [],  # daily
            [],  # recent
        ]
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        with patch("app.usage.brief", return_value={}):
            result = usage.summary({})

        self.assertEqual(len(result["by_purpose"]), 2)
        self.assertEqual(result["by_purpose"][0][0], "purpose1")

    @patch("app.usage.ctx.uid", return_value="user1")
    @patch("app.usage.db.engine")
    def test_summary_by_creator(
        self, mock_engine: MagicMock, mock_uid: MagicMock
    ) -> None:
        """summary() includes by_creator breakdown."""
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = [
            MagicMock(one=MagicMock(return_value=(10, 5000))),
            [],  # by_purpose
            [("creator1", 3000, 5), ("creator2", 2000, 3)],  # by_creator
            [],  # daily
            [],  # recent
        ]
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        with patch("app.usage.brief", return_value={}):
            result = usage.summary({"creator1": "Creator One"})

        self.assertEqual(len(result["by_creator"]), 2)
        self.assertEqual(result["by_creator"][0][0], "Creator One")


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
