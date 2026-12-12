"""Unit tests for app/skip_ad.py - Twitch ad detection and HLS playlist filtering."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from app import skip_ad
from app.skip_ad import Segment


class SkipAdTests(unittest.TestCase):
    def test_is_twitch_true(self) -> None:
        """is_twitch() returns True for Twitch HLS URLs."""
        self.assertTrue(skip_ad.is_twitch("https://video.twitch.tv/abc.m3u8"))
        self.assertTrue(skip_ad.is_twitch("https://usher.ttvnw.net/stream.m3u8"))
        # live-video.net without subdomain doesn't match .live-video.net (endswith check)
        self.assertTrue(
            skip_ad.is_twitch("https://something.live-video.net/playlist.m3u8")
        )

    def test_is_twitch_false(self) -> None:
        """is_twitch() returns False for non-Twitch URLs."""
        self.assertFalse(skip_ad.is_twitch("https://example.com/video.m3u8"))
        self.assertFalse(
            skip_ad.is_twitch("http://video.twitch.tv/abc.m3u8")
        )  # not https
        self.assertFalse(
            skip_ad.is_twitch("https://video.twitch.tv/abc.mp4")
        )  # not m3u8
        self.assertFalse(skip_ad.is_twitch("not a url"))

    def test_url_rewrites_twitch(self) -> None:
        """url() rewrites Twitch URLs to go through relay."""
        original = "https://video.twitch.tv/stream.m3u8"
        rewritten = skip_ad.url(original)
        self.assertIn("127.0.0.1:8791", rewritten)
        self.assertIn("u=https%3A%2F%2Fvideo.twitch.tv%2Fstream.m3u8", rewritten)

    def test_url_passthrough_non_twitch(self) -> None:
        """url() returns original for non-Twitch URLs."""
        original = "https://example.com/video.m3u8"
        self.assertEqual(skip_ad.url(original), original)

    def test_attrs_parses_hls_attributes(self) -> None:
        """_attrs() parses HLS tag attributes."""
        line = '#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x123'
        attrs = skip_ad._attrs(line)
        self.assertEqual(attrs["METHOD"], "AES-128")
        self.assertEqual(attrs["URI"], "key.bin")
        self.assertEqual(attrs["IV"], "0x123")

    def test_when_parses_iso_timestamp(self) -> None:
        """_when() converts ISO timestamp to epoch."""
        ts = "2024-01-15T10:30:00Z"
        result = skip_ad._when(ts)
        assert result is not None
        self.assertIsInstance(result, float)
        self.assertGreater(result, 0)

    def test_when_returns_none_for_invalid(self) -> None:
        """_when() returns None for invalid timestamps."""
        self.assertIsNone(skip_ad._when("not a timestamp"))
        self.assertIsNone(skip_ad._when(""))
        self.assertIsNone(skip_ad._when(None))

    def test_parse_ad_range_twitch_stitched_ad(self) -> None:
        """_parse_ad_range() extracts ad window from twitch-stitched-ad."""
        attrs = {
            "CLASS": "twitch-stitched-ad",
            "START-DATE": "2024-01-15T10:30:00Z",
            "DURATION": "30.0",
        }
        result = skip_ad._parse_ad_range(attrs)
        self.assertIsNotNone(result)
        assert result is not None
        start, end = result
        self.assertAlmostEqual(end - start, 30.0, places=1)

    def test_parse_ad_range_stitched_ad_id(self) -> None:
        """_parse_ad_range() works with ID starting with stitched-ad."""
        attrs = {
            "ID": "stitched-ad-123",
            "START-DATE": "2024-01-15T10:30:00Z",
            "PLANNED-DURATION": "45.5",
        }
        result = skip_ad._parse_ad_range(attrs)
        self.assertIsNotNone(result)
        assert result is not None
        start, end = result
        self.assertAlmostEqual(end - start, 45.5, places=1)

    def test_parse_ad_range_non_ad(self) -> None:
        """_parse_ad_range() returns None for non-ad ranges."""
        attrs = {"CLASS": "something-else", "START-DATE": "2024-01-15T10:30:00Z"}
        self.assertIsNone(skip_ad._parse_ad_range(attrs))

    def test_parse_segment_detects_amazon_title(self) -> None:
        """_parse_segment() marks Amazon-titled segments as ads."""
        cur_lines = ["#EXTINF:2.0,Amazon Ad"]
        seg = skip_ad._parse_segment("segment.ts", cur_lines, "https://base/", "", [])
        self.assertTrue(seg["ad"])
        self.assertEqual(seg["title"], "Amazon Ad")

    def test_parse_segment_detects_ad_by_pdt(self) -> None:
        """_parse_segment() marks segments in ad window as ads."""
        cur_lines = [
            "#EXTINF:2.0,Normal",
            "#EXT-X-PROGRAM-DATE-TIME:2024-01-15T10:30:15Z",
        ]
        ad_windows = [(1705314600.0, 1705314660.0)]  # 10:30:00 to 10:31:00
        seg = skip_ad._parse_segment(
            "segment.ts", cur_lines, "https://base/", "", ad_windows
        )
        self.assertTrue(seg["ad"])

    def test_parse_segment_non_ad(self) -> None:
        """_parse_segment() marks normal segments as non-ads."""
        cur_lines = [
            "#EXTINF:2.0,Gameplay",
            "#EXT-X-PROGRAM-DATE-TIME:2024-01-15T10:35:00Z",
        ]
        ad_windows = [(1705314600.0, 1705314660.0)]  # 10:30:00 to 10:31:00
        seg = skip_ad._parse_segment(
            "segment.ts", cur_lines, "https://base/", "", ad_windows
        )
        self.assertFalse(seg["ad"])

    def test_parse_basic_playlist(self) -> None:
        """parse() extracts segments from a basic playlist."""
        playlist = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXTINF:2.0,
segment1.ts
#EXTINF:2.0,
segment2.ts
#EXT-X-ENDLIST
"""
        target, ended, segs = skip_ad.parse(playlist, "https://base/")
        self.assertEqual(target, 2)
        self.assertTrue(ended)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0]["uri"], "https://base/segment1.ts")

    def test_parse_with_daterange_ad(self) -> None:
        """parse() detects ads from EXT-X-DATERANGE."""
        playlist = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",START-DATE="2024-01-15T10:30:00Z",DURATION=30.0
#EXTINF:2.0,
#EXT-X-PROGRAM-DATE-TIME:2024-01-15T10:30:15Z
segment1.ts
#EXTINF:2.0,
#EXT-X-PROGRAM-DATE-TIME:2024-01-15T10:30:17Z
segment2.ts
#EXT-X-ENDLIST
"""
        _target, _ended, segs = skip_ad.parse(playlist, "https://base/")
        self.assertTrue(any(seg["ad"] for seg in segs))

    def test_render_playlist_basic(self) -> None:
        """_render_playlist() outputs valid HLS playlist."""
        kept: list[tuple[int, Segment, bool]] = [
            (
                0,
                {
                    "uri": "seg1.ts",
                    "dur": 2.0,
                    "title": "",
                    "pdt": None,
                    "init": "",
                    "lines": [],
                    "ad": False,
                },
                False,
            ),
            (
                1,
                {
                    "uri": "seg2.ts",
                    "dur": 2.0,
                    "title": "",
                    "pdt": None,
                    "init": "",
                    "lines": [],
                    "ad": False,
                },
                False,
            ),
        ]
        output = skip_ad._render_playlist(2, True, kept)
        self.assertIn("#EXTM3U", output)
        self.assertIn("#EXT-X-TARGETDURATION:2", output)
        self.assertIn("#EXT-X-MEDIA-SEQUENCE:0", output)
        self.assertIn("seg1.ts", output)
        self.assertIn("seg2.ts", output)
        self.assertIn("#EXT-X-ENDLIST", output)

    def test_render_playlist_with_discontinuity(self) -> None:
        """_render_playlist() adds EXT-X-DISCONTINUITY for gaps."""
        kept: list[tuple[int, Segment, bool]] = [
            (
                0,
                {
                    "uri": "seg1.ts",
                    "dur": 2.0,
                    "title": "",
                    "pdt": None,
                    "init": "",
                    "lines": [],
                    "ad": False,
                },
                False,
            ),
            (
                1,
                {
                    "uri": "seg2.ts",
                    "dur": 2.0,
                    "title": "",
                    "pdt": None,
                    "init": "",
                    "lines": [],
                    "ad": False,
                },
                True,
            ),
        ]
        output = skip_ad._render_playlist(2, False, kept)
        self.assertIn("#EXT-X-DISCONTINUITY", output)

    def test_render_playlist_with_init(self) -> None:
        """_render_playlist() includes EXT-X-MAP for fMP4 init segments."""
        kept: list[tuple[int, Segment, bool]] = [
            (
                0,
                {
                    "uri": "seg1.ts",
                    "dur": 2.0,
                    "title": "",
                    "pdt": None,
                    "init": '#EXT-X-MAP:URI="init.mp4"',
                    "lines": [],
                    "ad": False,
                },
                False,
            ),
        ]
        output = skip_ad._render_playlist(2, False, kept)
        self.assertIn('EXT-X-MAP:URI="init.mp4"', output)

    def test_relay_removes_ads(self) -> None:
        """relay() filters out ad segments."""
        playlist = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXTINF:2.0,Gameplay
game1.ts
#EXTINF:2.0,Amazon Ad
ad1.ts
#EXTINF:2.0,Gameplay
game2.ts
#EXT-X-ENDLIST
"""
        result = skip_ad.relay("https://video.twitch.tv/stream.m3u8", playlist)
        self.assertIn("game1.ts", result)
        self.assertIn("game2.ts", result)
        self.assertNotIn("ad1.ts", result)

    def test_relay_renumbers_segments(self) -> None:
        """relay() renumbers kept segments contiguously from zero, not original numbering."""
        skip_ad._streams.clear()
        playlist = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-MEDIA-SEQUENCE:100
#EXTINF:2.0,Gameplay
game1.ts
#EXTINF:2.0,Amazon Ad
ad1.ts
#EXTINF:2.0,Gameplay
game2.ts
#EXT-X-ENDLIST
"""
        result = skip_ad.relay("https://video.twitch.tv/stream.m3u8", playlist)
        self.assertIn("#EXT-X-MEDIA-SEQUENCE:0", result)
        self.assertNotIn("#EXT-X-MEDIA-SEQUENCE:100", result)
        self.assertIn("game1.ts", result)
        self.assertIn("game2.ts", result)
        self.assertNotIn("ad1.ts", result)
        self.assertLess(result.index("game1.ts"), result.index("game2.ts"))

    def test_prepare_passthrough_when_not_twitch(self) -> None:
        """prepare() returns original command for non-Twitch URLs."""
        cmd = ["ffmpeg", "-i", "https://example.com/video.m3u8"]
        with patch("app.skip_ad.ensure", return_value=True):
            result = skip_ad.prepare(cmd)
        self.assertEqual(result, cmd)

    def test_prepare_rewrites_twitch_urls(self) -> None:
        """prepare() only rewrites if cmd already uses relay prefix and relay is down."""
        # When cmd has relay prefix and ensure() returns False, it rewrites to original URL
        prefix = f"http://127.0.0.1:{skip_ad.PORT}/hls.m3u8?u="
        cmd = ["ffmpeg", "-i", f"{prefix}https%3A%2F%2Fvideo.twitch.tv%2Fstream.m3u8"]
        with patch("app.skip_ad.ensure", return_value=False):
            result = skip_ad.prepare(cmd)
        # Should rewrite back to original Twitch URL
        self.assertEqual(
            result, ["ffmpeg", "-i", "https://video.twitch.tv/stream.m3u8"]
        )
        self.assertFalse(any(prefix in arg for arg in result))

    def test_prepare_keeps_original_if_relay_fails(self) -> None:
        """prepare() keeps original URLs if relay can't start."""
        cmd = ["ffmpeg", "-i", "https://video.twitch.tv/stream.m3u8"]
        with patch("app.skip_ad.ensure", return_value=False):
            result = skip_ad.prepare(cmd)
        self.assertEqual(result, cmd)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
