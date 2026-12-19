"""Unit tests for app/media.py - yt-dlp configuration."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import Any, cast
from unittest.mock import MagicMock, patch

import numpy as np

from app import config, creators, load, media, render


class MediaTests(unittest.TestCase):
    def test_nvenc_timeout_tries_software_with_remaining_budget(self) -> None:
        from app import render

        with (
            TemporaryDirectory() as directory,
            patch.dict(render._encoder_ok, nvenc=None, qsv=False),
            patch.object(config, "FONTS_DIR", Path(directory)),
            patch.object(
                subprocess,
                "run",
                side_effect=[
                    subprocess.TimeoutExpired("ffmpeg", 200),
                    MagicMock(returncode=0),
                ],
            ) as encode,
            patch.object(render, "run"),
            patch.object(shutil, "move"),
        ):
            root = Path(directory)
            render._render_in(
                root, root / "src.mp4", root, "clip", 1, 3, "crop", 1920, ""
            )
            self.assertEqual(encode.call_count, 2)
            self.assertFalse(render._encoder_ok["nvenc"])
            self.assertIn("libx264", encode.call_args.args[0])
            self.assertLessEqual(
                encode.call_args_list[0].kwargs["timeout"], render.RENDER_SECONDS / 3
            )
            self.assertLessEqual(
                encode.call_args.kwargs["timeout"], render.RENDER_SECONDS
            )

    def test_bundle_burns_each_platform_caption_set_in_one_pass(self) -> None:
        from app import render

        with (
            TemporaryDirectory() as directory,
            patch.dict(render._encoder_ok, nvenc=True, qsv=False),
            patch.dict(render._encoder_retry_at, clear=True),
            patch.object(config, "FONTS_DIR", Path(directory)),
            patch.object(
                subprocess, "run", return_value=MagicMock(returncode=0)
            ) as encode,
            patch.object(render, "run"),
            patch.object(shutil, "move"),
        ):
            root = Path(directory)
            result = render._render_in(
                root,
                root / "src.mp4",
                root,
                "clip",
                1,
                3,
                "crop",
                1920,
                "[v]ass=clip.ass",
                variants={p: f"[v]ass=clip_{p}.ass" for p in render.PLATFORM_CAP_Y},
            )
            command = encode.call_args.args[0]
            graph = command[command.index("-filter_complex") + 1]
            self.assertEqual(graph.count("split=3"), 1)
            for platform in render.PLATFORM_CAP_Y:
                self.assertIn(f"ass=clip_{platform}.ass", graph)
            for platform in render.PLATFORM_CAP_Y:
                self.assertIn(f"clip_{platform}.mp4", command)
            self.assertEqual(set(result["variants"]), set(render.PLATFORM_CAP_Y))

    def test_download_slots_do_not_block_render_slots_and_release_on_error(
        self,
    ) -> None:
        from app import jobs

        entered = threading.Event()
        slots = threading.BoundedSemaphore(1)
        with (
            TemporaryDirectory() as directory,
            patch.object(media, "_download_slots", slots),
            patch.object(media, "_ydl") as factory,
            ThreadPoolExecutor(1) as pool,
        ):
            factory.return_value.__enter__.return_value.download.side_effect = (
                lambda urls: entered.set()
            )
            root = Path(directory)
            (root / "audio_src.m4a").write_bytes(b"audio")
            with slots:
                future = pool.submit(
                    media.download_audio, "https://example.com/v", root
                )
                self.assertFalse(entered.wait(0.05))
                self.assertTrue(jobs._render_slots.acquire(blocking=False))
                jobs._render_slots.release()
            self.assertEqual(future.result(timeout=3), root / "audio_src.m4a")
            self.assertTrue(entered.is_set())
            factory.return_value.__enter__.return_value.download.side_effect = (
                RuntimeError("failed")
            )
            with self.assertRaises(RuntimeError):
                media.download_audio("https://example.com/v", root)
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()

    def test_nvenc_failure_falls_back_to_software(self) -> None:
        from app import render

        with (
            TemporaryDirectory() as directory,
            patch.dict(render._encoder_ok, nvenc=None, qsv=False),
            patch.object(config, "FONTS_DIR", Path(directory)),
            patch.object(subprocess, "run") as encode,
            patch.object(render, "run"),
            patch.object(shutil, "move"),
        ):
            encode.side_effect = [
                MagicMock(returncode=1, stderr="NVENC unavailable"),
                MagicMock(returncode=0),
            ]
            root = Path(directory)
            result = render._render_in(
                root, root / "src.mp4", root, "clip", 1, 3, "crop", 1920, ""
            )
            commands = [call.args[0] for call in encode.call_args_list]
            self.assertIn("h264_nvenc", commands[0])
            self.assertIn("libx264", commands[1])
            self.assertIn("veryfast", commands[1])
            self.assertFalse(render._encoder_ok["nvenc"])
            self.assertEqual(result["file"], "clip.mp4")

    def test_qsv_failure_is_cached_and_falls_back_to_software(self) -> None:
        for failure in (
            subprocess.TimeoutExpired("ffmpeg", 200),
            MagicMock(returncode=1, stderr="QSV unavailable"),
        ):
            with (
                self.subTest(failure=failure),
                TemporaryDirectory() as directory,
                patch.dict(render._encoder_ok, nvenc=False, qsv=None),
                patch.object(config, "FONTS_DIR", Path(directory)),
                patch.object(
                    subprocess,
                    "run",
                    side_effect=[
                        failure,
                        MagicMock(returncode=0),
                        MagicMock(returncode=0),
                    ],
                ) as encode,
                patch.object(render, "run"),
                patch.object(shutil, "move"),
            ):
                root = Path(directory)
                for name in ("first", "second"):
                    work = root / name
                    work.mkdir()
                    render._render_in(
                        work, root / "src.mp4", root, name, 1, 3, "crop", 1920, ""
                    )
                commands = [call.args[0] for call in encode.call_args_list]
                self.assertEqual(len(commands), 3)
                self.assertIn("h264_qsv", commands[0])
                self.assertIn("libx264", commands[1])
                self.assertIn("libx264", commands[2])
                self.assertFalse(render._encoder_ok["qsv"])

    def test_finished_encode_logs_effective_speed(self) -> None:
        from app import render

        with (
            TemporaryDirectory() as directory,
            patch.dict(render._encoder_ok, nvenc=True, qsv=False),
            patch.dict(render._encoder_retry_at, clear=True),
            patch.object(config, "FONTS_DIR", Path(directory)),
            patch.object(subprocess, "run", return_value=MagicMock(returncode=0)),
            patch.object(render, "run"),
            patch.object(shutil, "move"),
            self.assertLogs(render.logger, level="INFO") as logs,
        ):
            root = Path(directory)
            render._render_in(
                root, root / "src.mp4", root, "clip", 1, 3, "crop", 1920, ""
            )
        output = "\n".join(logs.output)
        self.assertIn("encoder=nvenc", output)
        self.assertRegex(output, r"elapsed=\d+\.\d{2}s")
        self.assertRegex(output, r"speed=\d+\.\d{2}x")

    def test_nvenc_retries_after_cooldown(self) -> None:
        from app import render

        with (
            TemporaryDirectory() as directory,
            patch.dict(render._encoder_ok, nvenc=None, qsv=False),
            patch.dict(render._encoder_retry_at, clear=True),
            patch.dict(render._encoder_failures, nvenc=0, qsv=0),
            patch.object(config, "FONTS_DIR", Path(directory)),
            patch.object(
                subprocess,
                "run",
                side_effect=[
                    MagicMock(returncode=1, stderr="NVENC unavailable"),
                    MagicMock(returncode=0),
                    MagicMock(returncode=0),
                ],
            ) as encode,
            patch.object(render, "run"),
            patch.object(shutil, "move"),
        ):
            root = Path(directory)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            render._render_in(
                first, root / "src.mp4", root, "first", 1, 3, "crop", 1920, ""
            )
            self.assertFalse(render._encoder_ok["nvenc"])
            self.assertIn("h264_nvenc", encode.call_args_list[0].args[0])
            self.assertIn("libx264", encode.call_args_list[1].args[0])
            self.assertIn("nvenc", render._encoder_retry_at)
            # Simulate the cooldown having passed: the next clip probes NVENC again.
            render._encoder_retry_at["nvenc"] = time.monotonic() - 1
            render._render_in(
                second, root / "src.mp4", root, "second", 1, 3, "crop", 1920, ""
            )
            self.assertIn("h264_nvenc", encode.call_args_list[2].args[0])
            self.assertTrue(render._encoder_ok["nvenc"])
            self.assertNotIn("nvenc", render._encoder_retry_at)
            self.assertEqual(render._encoder_failures["nvenc"], 0)

    def test_section_bounds_network_reads_for_both_ffmpeg_inputs(self) -> None:
        from yt_dlp import YoutubeDL
        from yt_dlp.downloader.external import FFmpegFD

        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            root = Path(directory)
            (root / "slice.mp4").write_bytes(b"video")
            media.download_section("https://example.com/video", root, "slice", 2, 10)
            options = factory.call_args.args[0]

        with (
            YoutubeDL({"quiet": True}) as ydl,
            patch("yt_dlp.downloader.external.FFmpegPostProcessor") as processor,
            patch("yt_dlp.downloader.external.Popen") as popen,
        ):
            processor.return_value.executable = "ffmpeg"
            popen.return_value.__enter__.return_value.wait.return_value = 0
            downloader = FFmpegFD(ydl, options)
            # yt-dlp's type declarations omit this internal method.
            result = cast(Any, downloader)._call_downloader(
                "slice.mp4.part",
                {
                    "ext": "mp4",
                    "protocol": "https",
                    "section_start": 2,
                    "section_end": 10,
                    "requested_formats": [
                        {"url": "https://example.com/video.mp4"},
                        {"url": "https://example.com/audio.m4a"},
                    ],
                },
            )
            self.assertEqual(result, 0)
            command = popen.call_args.args[0]
            inputs = [i for i, arg in enumerate(command) if arg == "-i"]
            self.assertEqual(len(inputs), 2)
            for i in inputs:
                self.assertEqual(command[i - 2 : i], ["-rw_timeout", "20000000"])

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

    def test_video_transfer_retry_switches_format_and_preserves_range(self) -> None:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError

        url = "https://example.com/video"
        formats = [
            {
                "format_id": "137",
                "url": "https://example.com/v.mp4",
                "ext": "mp4",
                "height": 480,
                "vcodec": "avc1.640028",
                "acodec": "none",
            },
            {
                "format_id": "248",
                "url": "https://example.com/v.webm",
                "ext": "webm",
                "height": 480,
                "vcodec": "vp9",
                "acodec": "none",
            },
            {
                "format_id": "140",
                "url": "https://example.com/a.m4a",
                "ext": "m4a",
                "vcodec": "none",
                "acodec": "mp4a.40.2",
            },
            {
                "format_id": "251",
                "url": "https://example.com/a.webm",
                "ext": "webm",
                "vcodec": "none",
                "acodec": "opus",
            },
        ]
        selection_ctx = {
            "formats": formats,
            "incomplete_formats": False,
            "has_merged_format": False,
        }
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
                self.assertNotEqual(first["format"], retry["format"])
                self.assertIn("[vcodec!^=avc1]", retry["format"])
                if stem == "slice":
                    self.assertIs(first["download_ranges"], retry["download_ranges"])
                    self.assertTrue(retry["force_keyframes_at_cuts"])
                with YoutubeDL({"quiet": True}) as ydl:
                    for options, expected_video in [(first, "137"), (retry, "248")]:
                        select = ydl.build_format_selector(options["format"])
                        picked = next(iter(select(selection_ctx)))
                        video = [
                            f
                            for f in picked["requested_formats"]
                            if f["vcodec"] != "none"
                        ]
                        self.assertEqual(video[0]["format_id"], expected_video)

    def test_whole_video_bounds_ffmpeg_network_reads(self) -> None:
        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            root = Path(directory)
            (root / "source.mp4").write_bytes(b"video")
            media.download("https://example.com/video", root)
            options = factory.call_args.args[0]

        self.assertEqual(
            options["external_downloader_args"],
            {"ffmpeg_i": ["-rw_timeout", "20000000"]},
        )

    def test_stall_watchdog_aborts_trickling_transfers_and_resets_between_streams(
        self,
    ) -> None:
        from yt_dlp.utils import DownloadError

        clock = [100.0]
        watch = media._StallWatch(30.0, clock=lambda: clock[0])
        watch({"status": "downloading", "ctx_id": "video", "downloaded_bytes": 0})
        clock[0] += 10
        watch(
            {
                "status": "downloading",
                "ctx_id": "video",
                "downloaded_bytes": media._STALL_MIN_BYTES,
            }
        )
        clock[0] += 20
        # A second stream starts with its own progress baseline.
        watch({"status": "downloading", "ctx_id": "audio", "downloaded_bytes": 0})
        clock[0] += 20
        with self.assertRaisesRegex(DownloadError, "stopped making progress"):
            # One extra byte is not meaningful progress.
            watch(
                {
                    "status": "downloading",
                    "ctx_id": "video",
                    "downloaded_bytes": media._STALL_MIN_BYTES + 1,
                }
            )
        watch.reset()
        clock[0] += 100
        watch({"status": "downloading", "ctx_id": "video", "downloaded_bytes": 0})

    def test_stalled_transfer_is_not_retried_as_403(self) -> None:
        from yt_dlp.utils import DownloadError

        with (
            TemporaryDirectory() as directory,
            patch.object(media, "DOWNLOAD_STALL_SECONDS", 0.0),
            patch.object(media, "_ydl") as factory,
        ):

            def download(urls: list[str]) -> None:
                for hook in factory.call_args.args[0]["progress_hooks"]:
                    hook(
                        {
                            "status": "downloading",
                            "ctx_id": "video",
                            "downloaded_bytes": 0,
                        }
                    )
                    hook(
                        {
                            "status": "downloading",
                            "ctx_id": "video",
                            "downloaded_bytes": 0,
                        }
                    )

            factory.return_value.__enter__.return_value.download.side_effect = download
            with self.assertRaisesRegex(DownloadError, "stopped making progress"):
                media.download_audio("https://example.com/video", Path(directory))
            self.assertEqual(factory.call_count, 1)

    def test_403_retry_resets_stall_watchdog_progress(self) -> None:
        from yt_dlp.utils import DownloadError

        with (
            TemporaryDirectory() as directory,
            patch.object(media, "DOWNLOAD_STALL_SECONDS", 0.0),
            patch.object(media, "_ydl") as factory,
        ):
            root = Path(directory)
            (root / "audio_retry.webm").write_bytes(b"audio")

            def download(urls: list[str]) -> None:
                hooks = factory.call_args.args[0]["progress_hooks"]
                for hook in hooks:
                    hook(
                        {
                            "status": "downloading",
                            "ctx_id": "audio",
                            "downloaded_bytes": 0,
                        }
                    )
                if factory.call_count == 1:
                    raise DownloadError("unable to download video data: HTTP Error 403")

            factory.return_value.__enter__.return_value.download.side_effect = download
            result = media.download_audio("https://example.com/video", root)
            self.assertEqual(result, root / "audio_retry.webm")
            first, retry = (call.args[0] for call in factory.call_args_list)
            self.assertEqual(len(first["progress_hooks"]), 2)
            self.assertEqual(first["progress_hooks"], retry["progress_hooks"])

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

    def test_cookie_opts_uses_matching_site_file_only(self) -> None:
        """A site's cookies must never be handed to another site's download."""
        with TemporaryDirectory() as directory:
            f = Path(directory) / "instagram-cookies.txt"
            f.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with patch.object(config, "cookie_path", return_value=f):
                opts = media.cookie_opts("https://www.instagram.com/reel/abc")
                self.assertEqual(opts["cookiefile"], str(f))
                self.assertEqual(media.cookie_opts("https://example.com/video"), {})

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
        self.assertEqual(options["retries"], 2)
        self.assertEqual(options["fragment_retries"], 2)
        self.assertEqual(options["extractor_retries"], 1)
        self.assertEqual(options["file_access_retries"], 1)
        self.assertEqual(options["concurrent_fragment_downloads"], 4)
        self.assertEqual(options["socket_timeout"], 20)
        self.assertEqual(options["sleep_interval"], 1)
        self.assertEqual(options["max_sleep_interval"], 1)
        for sleep in options["retry_sleep_functions"].values():
            self.assertLessEqual(sleep(100000), 2)

    def test_fractional_sections_and_audio_fallback_keep_range(self) -> None:
        from yt_dlp.utils import DownloadError

        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            root = Path(directory)
            (root / "audio_window_retry.webm").write_bytes(b"audio")
            factory.return_value.__enter__.return_value.download.side_effect = [
                DownloadError("unable to download video data: HTTP Error 403"),
                0,
            ]
            media.download_audio(
                "https://example.com/video", root, start=7200.25, end=7260.75
            )
            first, retry = (call.args[0] for call in factory.call_args_list)
            self.assertEqual(
                list(first["download_ranges"]({"duration": 10000}, None)),
                [{"start_time": 7200.25, "end_time": 7260.75}],
            )
            self.assertIs(first["download_ranges"], retry["download_ranges"])
            self.assertEqual(retry["format"], "ba[ext!=m4a]/ba/worst")
            self.assertTrue(first["force_keyframes_at_cuts"])
            self.assertEqual(
                first["external_downloader_args"],
                {
                    "ffmpeg_i": ["-rw_timeout", "20000000"],
                    "ffmpeg_o": ["-vn", "-af", "asetpts=PTS-STARTPTS"],
                },
            )
            factory.reset_mock()
            factory.return_value.__enter__.return_value.download.side_effect = None
            (root / "slice.mp4").write_bytes(b"video")
            media.download_section(
                "https://example.com/video", root, "slice", 7200.25, 7260.75
            )
            self.assertEqual(
                list(
                    factory.call_args.args[0]["download_ranges"](
                        {"duration": 10000}, None
                    )
                ),
                [{"start_time": 7200.25, "end_time": 7260.75}],
            )

    def test_bounded_audio_does_not_reuse_legacy_full_download(self) -> None:
        with TemporaryDirectory() as directory, patch.object(media, "_ydl") as factory:
            root = Path(directory)
            (root / "audio_src.m4a").write_bytes(b"old full audio" * 100)
            (root / "audio_src.webm.part").write_bytes(b"old partial audio")
            (root / "audio_retry.webm").write_bytes(b"old full retry" * 100)
            window = root / "audio_window.m4a"
            window.write_bytes(b"window")
            result = media.download_audio(
                "https://example.com/video", root, start=7200.25, end=7260.75
            )
            self.assertEqual(result, window)
            self.assertEqual(
                factory.call_args.args[0]["outtmpl"],
                str(root / "audio_window.%(ext)s"),
            )
            self.assertTrue((root / "audio_src.m4a").exists())

    def test_invalid_section_rejected_before_downloader(self) -> None:
        for start, end in [
            (-1, 5),
            (5, 5),
            (6, 5),
            (float("nan"), 5),
            (0, float("inf")),
        ]:
            with (
                self.subTest(start=start, end=end),
                patch.object(media, "_ydl") as factory,
            ):
                with self.assertRaises(ValueError):
                    media.download_audio(
                        "https://example.com/video", Path("."), start=start, end=end
                    )
                with self.assertRaises(ValueError):
                    media.download_section(
                        "https://example.com/video", Path("."), "slice", start, end
                    )
                factory.assert_not_called()

    def test_correlation_uses_integer_source_origin(self) -> None:
        origin = 7200 * 16000 + 4000
        audio = np.random.default_rng(7).integers(
            -10000, 10000, 5 * 16000, dtype=np.int16
        )
        part = audio[20000:52000]
        expected = (origin + 24000) / 16000
        self.assertAlmostEqual(
            media.find_offset(audio, part, expected, origin=origin),
            (origin + 20000) / 16000,
        )
        self.assertEqual(
            media.find_offset(
                audio, np.zeros(32000, dtype=np.int16), expected, origin=origin
            ),
            expected,
        )
        self.assertEqual(media.find_offset(audio, part, 0, origin=origin), 0)
        self.assertAlmostEqual(media.find_offset(audio, part, 1.5), 1.25)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is unavailable")
    def test_bounded_decode_discards_hours_of_container_timestamp(self) -> None:
        with TemporaryDirectory() as directory:
            source, wav = Path(directory) / "late.mkv", Path(directory) / "audio.wav"
            media.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=733:sample_rate=16000:duration=1.25",
                    "-af",
                    "asetpts=PTS+7200.25/TB",
                    "-c:a",
                    "pcm_s16le",
                    source,
                ],
                timeout=20,
            )
            media.extract_audio(source, wav, reset_timestamps=True)
            audio = media.load_audio(wav)
            self.assertLess(abs(len(audio) - 20000), 32)
            self.assertGreater(float(np.abs(audio[:1600]).mean()), 100)
            self.assertLess(wav.stat().st_size, 45000)

    def test_stage_logs_do_not_include_provider_error_or_url(self) -> None:
        from yt_dlp.utils import DownloadError

        secret_url = "https://example.com/video?token=private"
        with (
            patch.object(media, "_ydl") as factory,
            self.assertLogs(media.logger, level="INFO") as logs,
        ):
            factory.return_value.__enter__.return_value.download.side_effect = (
                DownloadError(secret_url)
            )
            with self.assertRaises(DownloadError):
                media.download_audio(secret_url, Path("."))
        self.assertIn("outcome=error", " ".join(logs.output))
        self.assertNotIn("private", " ".join(logs.output))


class IngestionTests(unittest.TestCase):
    def test_stalled_workers_cancel_stranded_executor_futures(self) -> None:
        from app import jobs

        running: Future[None] = Future()
        running.set_running_or_notify_cancel()
        queued: Future[None] = Future()
        active_clip = {"id": "active", "status": "queued"}
        queued_clip = {"id": "queued", "status": "queued"}
        with (
            patch.object(time, "monotonic", return_value=10000),
            patch.object(jobs, "save"),
            patch.object(creators, "log"),
            patch.object(
                time, "sleep", side_effect=AssertionError("Job should finish")
            ),
        ):
            jobs._wait_for_clips(
                {"creator": None},
                [(running, active_clip), (queued, queued_clip)],
                {"active": 1},
                1,
            )
        self.assertTrue(queued.cancelled())
        self.assertEqual(active_clip["status"], "error")
        self.assertEqual(queued_clip["status"], "error")

    def test_late_render_completion_preserves_watchdog_error(self) -> None:
        from app import jobs

        clip = {"id": "clip", "start": 1, "end": 3, "captions": False}
        job = {
            "id": "job",
            "dir": ".",
            "source_path": "source.mp4",
            "duration": 10,
            "width": 640,
            "height": 360,
        }
        began: dict[str, float] = {}

        def encode(*args):
            clip.update(status="error", error="Render timed out")
            return {"file": "clip.mp4"}

        with (
            patch.object(load, "busy", return_value=False),
            patch.object(load, "gpu_busy", return_value=False),
            patch.object(jobs, "save"),
            patch.object(render, "render_clip", side_effect=encode),
        ):
            jobs.render_one(job, clip, [], began)
        self.assertEqual(clip["status"], "error")
        self.assertEqual(clip["error"], "Render timed out")
        self.assertNotIn("file", clip)
        self.assertNotIn("clip", began)

    def test_render_timer_starts_after_slot_wait(self) -> None:
        from app import jobs

        slots = threading.BoundedSemaphore(1)
        waiting = threading.Event()
        observed_slots = MagicMock(wraps=slots)

        def acquire(**kwargs):
            waiting.set()
            return slots.acquire(**kwargs)

        observed_slots.acquire.side_effect = acquire
        began: dict[str, float] = {}
        clip = {"id": "clip", "start": 1, "end": 3, "captions": False}
        job = {
            "id": "job",
            "creator": None,
            "dir": ".",
            "source_path": "source.mp4",
            "duration": 10,
            "width": 640,
            "height": 360,
        }
        with (
            patch.object(jobs, "_render_slots", observed_slots),
            patch.object(load, "busy", return_value=False),
            patch.object(load, "gpu_busy", return_value=False),
            patch.object(jobs, "save"),
            patch.object(creators, "log"),
            patch.object(
                render, "render_clip", side_effect=RuntimeError("encode failed")
            ),
            ThreadPoolExecutor(1) as pool,
        ):
            with slots:
                future = pool.submit(jobs.render_one, job, clip, [], began)
                self.assertTrue(waiting.wait(3))
                self.assertNotIn("clip", began)
            future.result(timeout=3)
            self.assertIn("clip", began)
            self.assertEqual(clip["status"], "error")
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()

    def test_waiting_for_the_machine_does_not_count_as_clip_time(self) -> None:
        from app import jobs

        class Clock(dict[str, float]):
            def __init__(self) -> None:
                super().__init__()
                self.stamps: list[float] = []

            def __setitem__(self, key: str, value: float) -> None:
                self.stamps.append(value)
                super().__setitem__(key, value)

        began = Clock()
        clip = {"id": "clip", "start": 1, "end": 3, "captions": False}
        job = {
            "id": "job",
            "creator": None,
            "dir": ".",
            "source_path": "source.mp4",
            "duration": 10,
            "width": 640,
            "height": 360,
        }
        with (
            patch.object(load, "busy", side_effect=[True, True, False]),
            patch.object(load, "gpu_busy", return_value=False),
            patch.object(time, "sleep"),
            patch.object(jobs, "save"),
            patch.object(creators, "log"),
            patch.object(
                render, "render_clip", side_effect=RuntimeError("encode failed")
            ),
        ):
            jobs.render_one(job, clip, [], began)
        self.assertEqual(clip["status"], "error")
        self.assertEqual(clip["error"], "encode failed")
        # stamped when work starts, again once the machine let the clip through, and again when a
        # render slot opens; none of the waiting itself counts against the clip
        self.assertEqual(len(began.stamps), 3)

    def test_a_machine_that_stays_busy_ends_the_clip_with_a_plain_reason(self) -> None:
        from app import jobs

        clip = {"id": "clip", "start": 1, "end": 3, "captions": False}
        job = {
            "id": "job",
            "creator": None,
            "dir": ".",
            "source_path": "source.mp4",
            "duration": 10,
            "width": 640,
            "height": 360,
        }
        with (
            patch.object(load, "busy", return_value=True),
            patch.object(load, "gpu_busy", return_value=False),
            patch.object(time, "monotonic", side_effect=[0.0, 10_000.0]),
            patch.object(jobs, "save"),
            patch.object(creators, "log"),
            patch.object(render, "render_clip") as encode,
        ):
            jobs.render_one(job, clip, [])
        self.assertEqual(clip["status"], "error")
        self.assertEqual(clip["error"], jobs.BUSY_LATE)
        encode.assert_not_called()

    def test_ram_floor_scales_with_the_machine(self) -> None:
        previous = load._ram_floor
        try:
            load._ram_floor = None
            with patch.object(load, "_ram_total_gb", return_value=15.2):
                self.assertAlmostEqual(
                    load._ram_floor_gb(), min(load.MIN_FREE_RAM_GB, 15.2 * 0.05)
                )
            load._ram_floor = None
            with patch.object(load, "_ram_total_gb", return_value=64.0):
                self.assertAlmostEqual(
                    load._ram_floor_gb(), min(load.MIN_FREE_RAM_GB, 64.0 * 0.05)
                )
            load._ram_floor = None
            with patch.object(load, "_ram_total_gb", return_value=0.0):
                self.assertAlmostEqual(load._ram_floor_gb(), load.MIN_FREE_RAM_GB)
        finally:
            load._ram_floor = previous

    def setUp(self) -> None:
        from app import jobs

        self.jobs = jobs
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.job: dict[str, Any] = {
            "id": "ingestion-fixture",
            "dir": str(self.root),
            "creator": None,
            "source": {"type": "url", "url": "https://example.com/video"},
            "options": {
                "range_start": 7200.25003,
                "range_end": 7208.75003,
                "quality": 720,
                "lang": "en",
            },
            "thumb": True,
            "duration": 18000,
            "progress": 0.1,
            "done_blocks": 0,
            "clips": [],
            "_checkpoint": {"key": "legacy-key"},
        }
        self.meta = {
            "kind": "video",
            "is_live": False,
            "duration": 18000,
            "title": "fixture",
            "uploader": "fixture",
        }
        self.enterContext(
            patch.object(
                jobs, "_set", side_effect=lambda job, **values: job.update(values)
            )
        )
        self.enterContext(patch("app.usage.set_context"))
        self.enterContext(patch("app.media.save_thumb", return_value=False))

    def test_late_selected_range_never_schedules_whole_video(self) -> None:
        options = dict(self.job["options"])
        with (
            patch.object(media, "info", return_value=self.meta),
            patch.object(
                media, "download_audio", return_value=self.root / "audio.m4a"
            ) as audio,
        ):
            fetch = MagicMock()
            _, pieces, video = self.jobs._download_source(self.job, fetch)
        self.assertTrue(pieces)
        self.assertIsNone(video)
        fetch.submit.assert_not_called()
        origin = int((options["range_start"] - self.jobs.AUDIO_CONTEXT) * 16000)
        self.assertIs(type(self.job["_audio_origin"]), int)
        self.assertEqual(self.job["_audio_origin"], origin)
        self.assertEqual(audio.call_args.kwargs["start"], origin / 16000)
        self.assertAlmostEqual(
            audio.call_args.kwargs["end"],
            options["range_end"] + self.jobs.AUDIO_CONTEXT,
        )
        self.assertLess(
            audio.call_args.kwargs["end"] - audio.call_args.kwargs["start"], 68
        )
        self.assertEqual(self.job["options"], options)
        self.assertEqual(self.job["_checkpoint"]["key"], "legacy-key")

    def test_source_duration_and_explicit_selection_choose_pieces(self) -> None:
        for duration, options, expected in [
            (2400, {}, False),
            (2401, {}, True),
            (100, {"range_start": 0}, True),
            (100, {"range_end": 20}, True),
            (0, {}, True),
        ]:
            with (
                self.subTest(duration=duration, options=options),
                patch.object(
                    media, "info", return_value=dict(self.meta, duration=duration)
                ),
                patch.object(media, "download_audio"),
            ):
                self.job["options"] = {"quality": 720, **options}
                fetch = MagicMock()
                _, pieces, _ = self.jobs._download_source(self.job, fetch)
                self.assertEqual(pieces, expected)
                self.assertEqual(fetch.submit.call_count, int(not expected))

    def test_invalid_or_empty_source_range_prevents_content_transfer(self) -> None:
        for start, end in [
            (10, 9),
            (-1, 20),
            (float("nan"), 20),
            (1, float("inf")),
            (18000, None),
            (18001, 19000),
        ]:
            with (
                self.subTest(start=start, end=end),
                patch.object(media, "info", return_value=self.meta),
                patch.object(media, "download_audio") as audio,
            ):
                self.job["options"].update(range_start=start, range_end=end)
                fetch = MagicMock()
                with self.assertRaises(ValueError):
                    self.jobs._download_source(self.job, fetch)
                fetch.submit.assert_not_called()
                audio.assert_not_called()
        self.assertEqual(
            self.jobs._source_range({"range_start": 15, "range_end": 30}, 20), (15, 20)
        )

    def test_late_transcription_loudness_and_checkpoint_remain_absolute(self) -> None:
        from app import job_recovery

        origin = int((7200.25003 - self.jobs.AUDIO_CONTEXT) * 16000)
        self.job["_audio_origin"] = origin
        audio = np.arange(68 * 16000, dtype=np.int32)
        words: list[dict[str, Any]] = []
        lo, hi = int(7200.25003 * 16000), int(7208.75003 * 16000)
        relative = [{"w": "hello", "s": 0.25, "e": 0.75}]
        with (
            ThreadPoolExecutor(1) as ahead,
            patch("app.config.SKIP_STATIC", False),
            patch.object(self.jobs, "save"),
            patch.object(job_recovery, "mirror"),
            patch.object(self.jobs, "_discover_block", return_value=[]) as discover,
            patch.object(
                self.jobs,
                "_queue_block",
                side_effect=lambda job, *args: job.update(done_blocks=1),
            ),
            patch.object(media, "loudness_per_second", return_value=[]) as loudness,
            patch("app.transcribe.transcribe", return_value=relative) as transcribe,
        ):
            self.jobs._process_blocks(
                self.job,
                words,
                0,
                audio,
                [(lo, hi)],
                None,
                "en",
                ahead,
                MagicMock(),
                [],
            )
            np.testing.assert_array_equal(
                transcribe.call_args.args[0], audio[lo - origin : hi - origin]
            )
            np.testing.assert_array_equal(
                loudness.call_args.args[0], audio[lo - origin : hi - origin]
            )
            self.assertEqual(discover.call_args.args[1], relative)
            self.assertEqual(words, [{"w": "hello", "s": 7200.5, "e": 7201.0}])
            restored, heard = job_recovery.restore(self.job, "legacy-key")
            self.assertEqual((restored, heard), (words, 1))
            # Recovery is source-absolute and independent of the new buffer origin.
            self.job.pop("_audio_origin")
            self.jobs._process_blocks(
                self.job,
                restored,
                heard,
                audio,
                [(lo, hi)],
                None,
                "en",
                ahead,
                MagicMock(),
                [],
            )
            transcribe.assert_called_once()
            self.assertEqual(self.job["_checkpoint"]["key"], "legacy-key")

    def test_caption_refinement_uses_bounded_audio_with_absolute_words(self) -> None:
        self.job["_audio_origin"] = 7170 * 16000 + 4000
        audio = np.arange(68 * 16000, dtype=np.int32)
        clip = {"id": "clip", "status": "queued", "start": 7202.25, "end": 7205.75}
        exact: dict[str, tuple[float, float, list[dict[str, Any]]]] = {}
        with (
            patch.object(self.jobs, "_fetch_piece"),
            patch.object(self.jobs, "render_one") as render,
            patch(
                "app.transcribe.transcribe",
                return_value=[
                    {"w": str(i), "s": i * 0.25, "e": i * 0.25 + 0.2} for i in range(3)
                ],
            ) as transcribe,
        ):
            make = self.jobs._clip_renderer(
                self.job,
                audio,
                int(7200.25 * 16000),
                int(7208.75 * 16000),
                True,
                None,
                "en",
                [],
                exact,
                {},
            )
            make(clip, [])
        a, b = int(7200.75 * 16000), int(7207.25 * 16000)
        np.testing.assert_array_equal(
            transcribe.call_args.args[0],
            audio[a - self.job["_audio_origin"] : b - self.job["_audio_origin"]],
        )
        self.assertEqual(render.call_args.args[2][0]["s"], 7200.75)
        self.assertEqual(exact["clip"][:2], (7200.75, 7207.25))

    def test_prepare_source_resets_bounded_timestamps_without_padding(self) -> None:
        audio = np.zeros(68 * 16000, dtype=np.int16)
        with (
            patch.object(media, "info", return_value=self.meta),
            patch.object(media, "download_audio", return_value=self.root / "audio.m4a"),
            patch.object(media, "extract_audio") as extract,
            patch.object(media, "load_audio", return_value=audio),
        ):
            result, pieces, video = self.jobs._prepare_source(self.job, MagicMock())
        self.assertIs(result, audio)
        self.assertTrue(pieces)
        self.assertIsNone(video)
        self.assertTrue(extract.call_args.kwargs["reset_timestamps"])
        self.assertLess(len(result), 70 * 16000)

    def test_unknown_duration_context_does_not_extend_processing_cap(self) -> None:
        for start in (0.0, 7200.25):
            with self.subTest(start=start):
                self.job["options"].update(range_start=start, range_end=None)
                end = start + 36.0
                audio_start = max(0.0, start - self.jobs.AUDIO_CONTEXT)
                samples = int((end + self.jobs.AUDIO_CONTEXT - audio_start) * 16000)
                with (
                    patch("app.config.MAX_VIDEO_HOURS", 0.01),
                    patch.object(
                        media, "info", return_value=dict(self.meta, duration=0)
                    ),
                    patch.object(
                        media, "download_audio", return_value=self.root / "audio.m4a"
                    ),
                    patch.object(media, "extract_audio"),
                    patch.object(
                        media,
                        "load_audio",
                        return_value=np.zeros(samples, dtype=np.int16),
                    ),
                ):
                    self.jobs._prepare_source(self.job, MagicMock())
                    self.assertEqual(self.job["duration"], end)
                    self.assertEqual(
                        self.jobs._source_range(
                            self.job["options"], self.job["duration"]
                        ),
                        (start, end),
                    )


if __name__ == "__main__":
    unittest.main()
