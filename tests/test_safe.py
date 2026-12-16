"""Unit tests for app/safe.py - Error message sanitization."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app import safe


class SafeTests(unittest.TestCase):
    def test_friendly_removes_terminal_colors(self) -> None:
        with patch("app.tools.explain", return_value=""):
            self.assertEqual(
                safe.friendly("\x1b[0;31mERROR:\x1b[0m failed"), "ERROR: failed"
            )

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

    def test_missing_file_has_recovery_instructions_without_path(self) -> None:
        err = FileNotFoundError(2, "No such file or directory", "/private/video.mp4")
        with patch("app.tools.explain", return_value=""):
            for value in (
                err,
                str(err),
                "[Errno 2] No such file or directory: '[file]'",
            ):
                result = safe.friendly(value)
                self.assertIn("storage drive", result)
                self.assertIn("upload the original video again", result)
                self.assertNotIn("/private", result)
                self.assertNotIn("[file]", result)

    def test_offline_channel_has_actionable_message(self) -> None:
        for message in (
            "Could not start recording: ERROR: [youtube:tab] @channel: The channel is not currently live",
            "This channel is not live right now.",
        ):
            result = safe.friendly(message)
            self.assertIn("This channel is offline", result)
            self.assertIn("when it goes live", result)

    def test_missing_speech_model_keeps_model_guidance(self) -> None:
        with patch("app.tools.explain", return_value=""):
            result = safe.friendly(
                FileNotFoundError("No speech model files in /private/models")
            )
        self.assertIn("speech model is missing", result)
        self.assertNotIn("/private", result)

    def test_friendly_custom_limit(self) -> None:
        """friendly() respects custom limit parameter."""
        err = RuntimeError("a" * 500)
        result = safe.friendly(err, limit=50)
        self.assertLessEqual(len(result), 50)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
