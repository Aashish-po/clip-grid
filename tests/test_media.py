"""Unit tests for app/media.py - yt-dlp configuration."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import MagicMock, patch

from app import media


class MediaTests(unittest.TestCase):
    def test_audio_rechecks_formats_after_transfer_403(self) -> None:
        from yt_dlp.utils import DownloadError

        url = "https://example.com/video"
        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            root = Path(directory)
            (root / "audio_src.m4a.part").write_bytes(b"partial")
            output = root / "audio_retry.webm"
            output.write_bytes(b"audio")
            download = factory.return_value.__enter__.return_value.download
            download.side_effect = [
                DownloadError(
                    "ERROR: unable to download video data: HTTP Error 403: Forbidden"
                ),
                0,
            ]
            self.assertEqual(media.download_audio(url, root), output)
            first, retry = (call.args[0] for call in factory.call_args_list)
            self.assertFalse(first.get("check_formats"))
            self.assertTrue(retry["check_formats"])
            self.assertFalse(retry["continuedl"])
            self.assertEqual(retry["outtmpl"] % {"ext": "webm"}, str(output))
            self.assertEqual(first["progress_hooks"], retry["progress_hooks"])

    def test_audio_limits_retries_to_transfer_403(self) -> None:
        from yt_dlp.utils import DownloadError

        for message, attempts in [
            ("unable to download video data: HTTP Error 403: Forbidden", 2),
            ("unable to download webpage: HTTP Error 403: Forbidden", 1),
            ("unable to download video data: HTTP Error 404", 1),
        ]:
            with self.subTest(message=message), patch.object(media, "_ydl") as factory:
                download = factory.return_value.__enter__.return_value.download
                download.side_effect = DownloadError(message)
                with self.assertRaises(DownloadError):
                    media.download_audio("https://example.com/video", Path("."))
                self.assertEqual(download.call_count, attempts)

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
