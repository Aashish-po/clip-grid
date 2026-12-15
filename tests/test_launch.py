"""Unit tests for app/launch.py - Compatibility entry point for shortcut creation."""

from __future__ import annotations

import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from app import config, launch, shortcut


class _QuietHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        if self.path == "/healthz":
            self.send_header("X-ClipGrid", "1")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


class LaunchTests(unittest.TestCase):
    def test_shortcut_preserves_override_paths(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "my data"
            models = root / "my models"
            with (
                mock.patch.object(config, "ROOT", root),
                mock.patch.dict(
                    os.environ, CLIPGRID_DATA=str(data), CLIPGRID_MODELS=str(models)
                ),
                mock.patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                run.return_value.stdout = str(root / "Clipgrid.lnk")
                made = shortcut.create(9412, folder)
                if os.name == "nt":
                    args = run.call_args.kwargs["env"]["PC_ARGS"]
                else:
                    args = Path(made[0]).read_text(encoding="utf-8")
                for part in (
                    "--open-browser",
                    "9412",
                    "--data",
                    str(data),
                    "--models",
                    str(models),
                ):
                    self.assertIn(part, args)

    def test_cli_precedes_config(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = dict(
                os.environ,
                CLIPGRID_DATA=str(root / "old"),
                CLIPGRID_MODELS=str(root / "old-models"),
                CLIPGRID_STORAGE_FILE=str(root / "storage.json"),
                DATABASE_URL="",
                CLIPGRID_PUBLIC_URL="",
            )
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """
import runpy, sys
from pathlib import Path
from unittest.mock import patch
with patch('uvicorn.Server.run') as run:
    runpy.run_module('app.server', run_name='__main__')
    run.assert_called_once()
    from app import config, db
    assert config.PORT == 9876
    assert config.DATA_DIR == Path(sys.argv[4])
    assert config.MODELS_DIR == Path(sys.argv[6])
    assert config.PUBLIC_URL.endswith(':9876')
    assert config.DATA_DIR.as_posix() in config.DATABASE_URL
    db.engine.dispose()
""",
                    "--port",
                    "9876",
                    "--data",
                    str(root / "new"),
                    "--models",
                    str(root / "new-models"),
                ],
                env={**env, "CLIPGRID_OPEN_BROWSER": "0", "CLIPGRID_AUTO_RELOAD": "0"},
                check=True,
                timeout=30,
            )
            self.assertFalse((root / "old").exists())

    def test_unrelated_http_server(self) -> None:
        with mock.patch.object(shortcut, "HTTPConnection") as connection:
            response = (
                connection.return_value.getresponse.return_value.__enter__.return_value
            )
            response.status = 200
            response.getheader.return_value = None
            self.assertFalse(shortcut.site_answering(8090))
            response.status = 302
            response.getheader.return_value = "1"
            self.assertFalse(shortcut.site_answering(8090))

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
        missing = {16, 32, 48, 256} - widths
        self.assertEqual(missing, set())

    def test_site_answering(self) -> None:
        """Only a marked ClipGrid health response counts as running."""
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
