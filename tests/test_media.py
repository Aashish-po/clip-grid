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
    def test_section_retries_ffmpeg_forbidden_codes(self) -> None:
        from yt_dlp.utils import DownloadError

        for code in (3436169992, -858797304):
            with (
                self.subTest(code=code),
                TemporaryDirectory() as directory,
                patch.object(media, "_ydl") as factory,
            ):
                root = Path(directory)
                output = root / "slice_retry.mp4"
                output.write_bytes(b"video")
                download = factory.return_value.__enter__.return_value.download
                download.side_effect = [
                    DownloadError(
                        f"\x1b[0;31mERROR:\x1b[0m ffmpeg exited with code {code}"
                    ),
                    0,
                ]
                self.assertEqual(
                    media.download_section(
                        "https://example.com/video", root, "slice", 2, 10
                    ),
                    output,
                )
                first, retry = (call.args[0] for call in factory.call_args_list)
                self.assertTrue(retry["check_formats"])
                self.assertFalse(retry["continuedl"])
                self.assertIs(first["download_ranges"], retry["download_ranges"])

    def test_section_forbidden_retry_is_bounded(self) -> None:
        from yt_dlp.utils import DownloadError

        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            download = factory.return_value.__enter__.return_value.download
            download.side_effect = DownloadError("ffmpeg exited with code 3436169992")
            with self.assertRaisesRegex(
                DownloadError, "refused the video download twice"
            ):
                media.download_section(
                    "https://example.com/video", Path(directory), "slice", 2, 10
                )
            self.assertEqual(download.call_count, 2)

    def test_section_does_not_retry_other_ffmpeg_errors(self) -> None:
        from yt_dlp.utils import DownloadError

        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            download = factory.return_value.__enter__.return_value.download
            download.side_effect = DownloadError("ffmpeg exited with code 1")
            with self.assertRaisesRegex(DownloadError, "code 1"):
                media.download_section(
                    "https://example.com/video", Path(directory), "slice", 2, 10
                )
            self.assertEqual(download.call_count, 1)

    def test_video_transfer_retry_preserves_format_and_range(self) -> None:
        from yt_dlp.utils import DownloadError

        url = "https://example.com/video"
        for stem in ("source", "slice"):
            with (
                self.subTest(stem=stem),
                TemporaryDirectory() as directory,
                patch.object(media, "_ydl") as factory,
            ):
                root = Path(directory)
                output = root / f"{stem}_retry.mp4"
                output.write_bytes(b"video")
                factory.return_value.__enter__.return_value.download.side_effect = [
                    DownloadError("unable to download video data: HTTP Error 403"),
                    0,
                ]
                if stem == "source":
                    result = media.download(url, root)
                else:
                    result = media.download_section(url, root, stem, 2, 10, exact=True)
                self.assertEqual(result, output)
                first, retry = (call.args[0] for call in factory.call_args_list)
                self.assertTrue(retry["check_formats"])
                self.assertFalse(retry["continuedl"])
                self.assertEqual(first["format"], retry["format"])
                if stem == "slice":
                    self.assertIs(first["download_ranges"], retry["download_ranges"])
                    self.assertTrue(retry["force_keyframes_at_cuts"])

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

            from yt_dlp import YoutubeDL

            formats = [
                {"ext": ext, "vcodec": "none", "acodec": codec}
                for ext, codec in [("webm", "opus"), ("m4a", "aac")]
            ]
            with YoutubeDL({"quiet": True}) as ydl:
                for options, expected in [(first, "m4a"), (retry, "webm")]:
                    select = ydl.build_format_selector(options["format"])
                    self.assertEqual(
                        next(iter(select({"formats": formats})))["ext"], expected
                    )
                self.assertEqual(
                    next(iter(select({"formats": formats[1:]})))["ext"], "m4a"
                )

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
                with self.assertRaises(DownloadError) as caught:
                    media.download_audio("https://example.com/video", Path("."))
                self.assertEqual(download.call_count, attempts)
                if attempts == 2:
                    self.assertIn("upload a local copy", str(caught.exception))
                else:
                    self.assertEqual(str(caught.exception), message)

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
