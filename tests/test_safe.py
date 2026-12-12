"""Unit tests for app/safe.py - Error message sanitization."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app import safe


class SafeTests(unittest.TestCase):
    def test_friendly_returns_error_message(self) -> None:
        """friendly() returns the error message."""
        err = ValueError("something went wrong")
        result = safe.friendly(err)
        self.assertIn("something went wrong", result)

    def test_friendly_truncates_long_messages(self) -> None:
        """friendly() truncates messages longer than limit."""
        long_msg = "x" * 1000
        err = RuntimeError(long_msg)
        result = safe.friendly(err, limit=100)
        self.assertLessEqual(len(result), 100)

    def test_friendly_removes_windows_paths(self) -> None:
        """friendly() replaces Windows file paths with [file]."""
        err = RuntimeError(r"Error at C:\Users\Name\file.txt: not found")
        result = safe.friendly(err)
        self.assertIn("[file]", result)
        self.assertNotIn(r"C:\Users\Name\file.txt", result)

    def test_friendly_removes_unix_paths(self) -> None:
        """friendly() replaces Unix file paths with [file]."""
        err = RuntimeError("Error at /home/user/file.txt: not found")
        result = safe.friendly(err)
        self.assertIn("[file]", result)
        self.assertNotIn("/home/user/file.txt", result)

    def test_friendly_handles_missing_ffmpeg(self) -> None:
        """friendly() explains missing ffmpeg in plain words."""
        # Simulate the Windows "file not found" error for ffmpeg
        err = FileNotFoundError("The system cannot find the file specified")
        with patch(
            "app.tools.explain",
            return_value="ffmpeg not found: install ffmpeg and add to PATH",
        ):
            result = safe.friendly(err)
            self.assertIn("ffmpeg", result.lower())

    def test_friendly_handles_none(self) -> None:
        """friendly() handles None gracefully."""
        result = safe.friendly(None)
        self.assertEqual(result, "None")

    def test_friendly_custom_limit(self) -> None:
        """friendly() respects custom limit parameter."""
        err = RuntimeError("a" * 500)
        result = safe.friendly(err, limit=50)
        self.assertLessEqual(len(result), 50)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
