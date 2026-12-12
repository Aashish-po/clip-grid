"""Unit tests for app/ctx.py - User context and sync counters."""

from __future__ import annotations

import threading
import unittest

from app import ctx


class CtxTests(unittest.TestCase):
    def setUp(self) -> None:
        # Reset context var
        ctx.set_uid(None)
        # Reset version counters
        ctx._ver.clear()

    def test_uid_raises_when_no_user(self) -> None:
        """uid() raises NoUser when no user is set."""
        with self.assertRaises(ctx.NoUser):
            ctx.uid()

    def test_uid_or_none_returns_none_when_no_user(self) -> None:
        """uid_or_none() returns None when no user is set."""
        self.assertIsNone(ctx.uid_or_none())

    def test_set_uid_and_uid(self) -> None:
        """set_uid() makes uid() return that user."""
        ctx.set_uid("user123")
        self.assertEqual(ctx.uid(), "user123")
        self.assertEqual(ctx.uid_or_none(), "user123")

    def test_as_user_context_manager(self) -> None:
        """as_user() sets user for the context block."""
        ctx.set_uid("outer")
        with ctx.as_user("inner"):
            self.assertEqual(ctx.uid(), "inner")
        self.assertEqual(ctx.uid(), "outer")

    def test_as_user_with_none(self) -> None:
        """as_user(None) clears user for the context block."""
        ctx.set_uid("outer")
        with ctx.as_user(None):
            self.assertIsNone(ctx.uid_or_none())
        self.assertEqual(ctx.uid(), "outer")

    def test_as_user_nested(self) -> None:
        """Nested as_user() contexts work correctly."""
        ctx.set_uid("outer")
        with ctx.as_user("middle"):
            self.assertEqual(ctx.uid(), "middle")
            with ctx.as_user("inner"):
                self.assertEqual(ctx.uid(), "inner")
            self.assertEqual(ctx.uid(), "middle")
        self.assertEqual(ctx.uid(), "outer")

    def test_bind_wraps_function_with_current_user(self) -> None:
        """bind() wraps a function to run as current user."""
        ctx.set_uid("user1")
        captured = {}

        def inner() -> str:
            captured["uid"] = ctx.uid_or_none()
            return "done"

        bound = ctx.bind(inner)
        result = bound()

        self.assertEqual(result, "done")
        self.assertEqual(captured["uid"], "user1")

    def test_bind_on_different_thread(self) -> None:
        """bind() preserves user across threads."""
        ctx.set_uid("thread_user")
        captured = {}

        def inner() -> None:
            captured["uid"] = ctx.uid_or_none()

        bound = ctx.bind(inner)
        thread = threading.Thread(target=bound)
        thread.start()
        thread.join()

        self.assertEqual(captured["uid"], "thread_user")

    def test_bump_increments_version(self) -> None:
        """bump() increments the version counter for a user."""
        ctx.set_uid("user1")
        self.assertEqual(ctx.version(), 0)

        ctx.bump()
        self.assertEqual(ctx.version(), 1)

        ctx.bump()
        ctx.bump()
        self.assertEqual(ctx.version(), 3)

    def test_bump_with_explicit_user(self) -> None:
        """bump(u) increments version for specific user."""
        self.assertEqual(ctx.version("userA"), 0)
        ctx.bump("userA")
        self.assertEqual(ctx.version("userA"), 1)
        # Other user unaffected
        self.assertEqual(ctx.version("userB"), 0)

    def test_version_without_user_raises(self) -> None:
        """version() without user and no context raises NoUser."""
        ctx.set_uid(None)
        with self.assertRaises(ctx.NoUser):
            ctx.version()

    def test_version_uses_context_user(self) -> None:
        """version() uses context user when no explicit user given."""
        ctx.set_uid("ctx_user")
        self.assertEqual(ctx.version(), 0)

    def test_multiple_users_independent_versions(self) -> None:
        """Each user has independent version counter."""
        ctx.bump("user1")
        ctx.bump("user1")
        ctx.bump("user2")
        self.assertEqual(ctx.version("user1"), 2)
        self.assertEqual(ctx.version("user2"), 1)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
