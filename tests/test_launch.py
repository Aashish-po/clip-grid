"""Unit tests for app/launch.py - Compatibility entry point for shortcut creation."""

from __future__ import annotations

import struct
import threading
import unittest
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from app import launch, shortcut


class _QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


class LaunchTests(unittest.TestCase):
    def test_launch_exports_create(self) -> None:
        """launch module exports create from shortcut."""
        self.assertTrue(hasattr(launch, "create"))
        self.assertEqual(launch.create, shortcut.create)

    def test_all_exports(self) -> None:
        """__all__ contains only create."""
        self.assertEqual(launch.__all__, ["create"])

    def test_arguments_open_browser_from_the_icon(self) -> None:
        """The shortcut launches the server asking it to open the browser."""
        args = shortcut._arguments(8090)
        self.assertIn("--open-browser", args)
        self.assertEqual(args[args.index("--port") + 1], "8090")

    def test_shortcut_icon_asset(self) -> None:
        """The desktop icon is the ClipGrid logo, not the Python fallback."""
        if not shortcut.ICON.is_file():
            # Optional proprietary brand asset: shortcut.create() already
            # falls back to the Python icon when it is absent, so a fresh
            # clone must not fail here. Validate it strictly when present.
            self.skipTest("ui/brand/clipgrid.ico is not present")
        data = shortcut.ICON.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data, 0)
        self.assertEqual((reserved, kind), (0, 1))
        widths = {data[6 + 16 * i] or 256 for i in range(count)}
        self.assertTrue({16, 32, 48, 256} <= widths)

    def test_site_answering(self) -> None:
        """A live HTTP port counts as running; a closed one does not."""
        server = HTTPServer(("127.0.0.1", 0), _QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertTrue(shortcut.site_answering(server.server_address[1]))
        finally:
            server.shutdown()
            server.server_close()
        self.assertFalse(shortcut.site_answering(server.server_address[1]))

    def test_open_clipgrid_reuses_running_server(self) -> None:
        """Already running: open the browser and tell the caller not to start another."""
        server = HTTPServer(("127.0.0.1", 0), _QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch.object(webbrowser, "open") as opened:
                already = shortcut.open_clipgrid_when_ready(
                    server.server_address[1], "http://127.0.0.1:8090/app"
                )
            self.assertTrue(already)
            opened.assert_called_once_with("http://127.0.0.1:8090/app")
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
