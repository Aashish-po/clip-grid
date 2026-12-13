"""Unit tests for app/media.py - yt-dlp configuration."""

from __future__ import annotations

import sys
import unittest
from types import ModuleType
from unittest.mock import MagicMock, patch

from app import media


class MediaTests(unittest.TestCase):
    def test_ydl_uses_retries_and_download_pacing(self) -> None:
        """Keep transfer retries and pacing explicit for background downloads."""
        fake_yt_dlp = ModuleType("yt_dlp")
        fake_yt_dlp.YoutubeDL = MagicMock(return_value=object())  # type: ignore[attr-defined]

        with (
            patch.dict(sys.modules, {"yt_dlp": fake_yt_dlp}),
            patch.object(media, "cookie_opts", return_value={}),
        ):
            ydl = media._ydl({})

        self.assertIsNotNone(ydl)
        options = fake_yt_dlp.YoutubeDL.call_args.args[0]
        self.assertEqual(options["retries"], 10)
        self.assertEqual(options["fragment_retries"], 10)
        self.assertEqual(options["sleep_interval"], 1)
        self.assertEqual(options["max_sleep_interval"], 3)


if __name__ == "__main__":
    unittest.main()
