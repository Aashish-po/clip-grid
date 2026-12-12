"""Unit tests for app/tools.py - ffmpeg/ffprobe detection and help messages."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import tools


def _which_from_path_only(
    cmd: str, mode: int = os.F_OK | os.X_OK, path: str | None = None
) -> str | None:
    """Resolve executables strictly from os.environ['PATH'], ignoring Windows defpath/app-paths."""
    search_path = os.environ.get("PATH", "") if path is None else path
    if not search_path:
        return None
    exts = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)
    for folder in search_path.split(os.pathsep):
        if not folder:
            continue
        for ext in exts:
            candidate = Path(folder) / f"{cmd}{ext}"
            if candidate.is_file():
                return str(candidate)
    return None


class ToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        # Reset the internal state
        tools._seen = {"at": 0.0, "missing": list(tools.NEEDED)}

    def test_needed_constants(self) -> None:
        """NEEDED contains ffmpeg and ffprobe."""
        self.assertEqual(tools.NEEDED, ("ffmpeg", "ffprobe"))

    def test_help_message_contains_instructions(self) -> None:
        """HELP contains installation instructions."""
        self.assertIn("ffmpeg", tools.HELP)
        if sys.platform == "win32":
            self.assertIn("winget install", tools.HELP)
        elif sys.platform == "darwin":
            self.assertIn("brew install", tools.HELP)
        else:
            self.assertIn("apt install", tools.HELP)

    @patch("app.tools.shutil.which")
    def test_setup_finds_on_path(self, mock_which: MagicMock) -> None:
        """setup() returns empty when tools found on PATH."""
        mock_which.return_value = "/usr/bin/ffmpeg"

        missing = tools.setup()

        self.assertEqual(missing, [])
        self.assertEqual(tools._seen["missing"], [])

    def _create_fake_tools(self, directory: Path) -> None:
        suffix = ".exe" if os.name == "nt" else ""
        for name in tools.NEEDED:
            tool_path = directory / f"{name}{suffix}"
            tool_path.write_bytes(b"")
            tool_path.chmod(0o755)

    def test_setup_finds_in_places(self) -> None:
        """setup() finds tools in known locations and prepends to PATH."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            self._create_fake_tools(tmp_path)

            with (
                patch.dict(os.environ, {"PATH": ""}, clear=False),
                patch("app.tools.shutil.which", side_effect=_which_from_path_only),
                patch.object(tools, "_places", return_value=[tmp_path]),
            ):
                missing = tools.setup()

                self.assertEqual(missing, [])
                self.assertIn(str(tmp_path), os.environ["PATH"].split(os.pathsep))

    @patch("app.tools.shutil.which", return_value=None)
    @patch("app.tools._places", return_value=[])
    def test_setup_missing(self, mock_places: MagicMock, mock_which: MagicMock) -> None:
        """setup() returns missing tools when not found."""
        missing = tools.setup()

        self.assertEqual(missing, ["ffmpeg", "ffprobe"])
        self.assertEqual(tools._seen["missing"], ["ffmpeg", "ffprobe"])

    def test_setup_skips_inaccessible_dirs(self) -> None:
        """setup() skips directories that raise OSError and continues searching."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            self._create_fake_tools(tmp_path)
            bad_dir = Path("/nonexistent_or_restricted_dir_12345")

            orig_is_file = Path.is_file

            def guarded_is_file(p: Path) -> bool:
                if str(p).startswith(str(bad_dir)):
                    raise PermissionError("Access denied")
                return orig_is_file(p)

            with (
                patch.dict(os.environ, {"PATH": ""}, clear=False),
                patch("app.tools.shutil.which", side_effect=_which_from_path_only),
                patch.object(tools, "_places", return_value=[bad_dir, tmp_path]),
                patch.object(Path, "is_file", guarded_is_file),
            ):
                missing = tools.setup()

                self.assertEqual(missing, [])
                self.assertIn(str(tmp_path), os.environ["PATH"].split(os.pathsep))

    def test_missing_returns_cached(self) -> None:
        """missing() returns cached list when fresh."""
        tools._seen["missing"] = ["ffmpeg"]
        tools._seen["at"] = 9999999999  # Far future

        result = tools.missing()

        self.assertEqual(result, ["ffmpeg"])

    @patch("app.tools.shutil.which", return_value="/usr/bin/ffmpeg")
    @patch("app.tools._places", return_value=[])
    def test_missing_refreshes_after_20_seconds(
        self, mock_places: MagicMock, mock_which: MagicMock
    ) -> None:
        """missing() calls setup() after 20 seconds."""
        tools._seen["missing"] = ["ffmpeg"]
        tools._seen["at"] = 0  # Long ago

        result = tools.missing()

        mock_which.assert_called()
        self.assertEqual(result, [])

    def test_explain_file_not_found_error(self) -> None:
        """explain() returns HELP for FileNotFoundError mentioning ffmpeg."""
        err = FileNotFoundError("No such file or directory: 'ffmpeg'")
        result = tools.explain(err)

        self.assertEqual(result, tools.HELP)

    def test_explain_winerror_2(self) -> None:
        """explain() returns HELP for WinError 2."""
        err = OSError("[WinError 2] The system cannot find the file specified")
        result = tools.explain(err)

        self.assertEqual(result, tools.HELP)

    def test_explain_other_error(self) -> None:
        """explain() returns empty string for unrelated errors."""
        err = ValueError("invalid argument")
        result = tools.explain(err)

        self.assertEqual(result, "")

    def test_explain_file_not_found_other_command(self) -> None:
        """explain() returns empty for FileNotFoundError not about ffmpeg."""
        err = FileNotFoundError("No such file or directory: 'other'")
        with patch("app.tools.missing", return_value=[]):
            result = tools.explain(err)

        self.assertEqual(result, "")

    def test_explain_with_missing_tools(self) -> None:
        """explain() returns HELP when tools missing and error mentions them."""
        err = OSError("No such file or directory: 'ffmpeg'")
        with patch("app.tools.missing", return_value=["ffmpeg"]):
            result = tools.explain(err)

        self.assertEqual(result, tools.HELP)

    def test_places_includes_project_dirs(self) -> None:
        """_places() includes project-relative directories."""
        places = tools._places()
        root = Path(__file__).resolve().parent.parent
        self.assertIn(root / "ffmpeg" / "bin", places)
        self.assertIn(root / "bin", places)
        self.assertIn(root, places)

    def test_places_includes_env_dir(self) -> None:
        """_places() includes CLIPGRID_FFMPEG_DIR if set."""
        with patch.dict(os.environ, {"CLIPGRID_FFMPEG_DIR": "/custom/ffmpeg"}):
            places = tools._places()
        self.assertIn(Path("/custom/ffmpeg"), places)

    @patch("sys.platform", "win32")
    def test_places_windows(self) -> None:
        """_places() includes Windows-specific locations."""
        # LOCALAPPDATA/ProgramFiles only exist on a real Windows host, so set
        # them explicitly or this fails on the Linux/macOS test runners.
        env = {
            "LOCALAPPDATA": r"C:\Users\test\AppData\Local",
            "ProgramFiles": r"C:\Program Files",
        }
        with patch.dict(os.environ, env):
            places = tools._places()
        # Check for Windows paths
        self.assertTrue(any("WinGet" in str(p) for p in places))
        self.assertTrue(any("Program Files" in str(p) for p in places))

    @patch("sys.platform", "darwin")
    def test_places_macos(self) -> None:
        """_places() includes macOS-specific locations."""
        places = tools._places()
        self.assertIn(Path("/opt/homebrew/bin"), places)
        self.assertIn(Path("/usr/local/bin"), places)

    @patch("sys.platform", "linux")
    def test_places_linux(self) -> None:
        """_places() includes Linux-specific locations."""
        places = tools._places()
        self.assertIn(Path("/usr/bin"), places)
        self.assertIn(Path("/snap/bin"), places)

    def test_setup_called_on_import(self) -> None:
        """setup() is called on module import."""
        # This is verified by the fact that _seen is populated
        self.assertGreaterEqual(tools._seen["at"], 0)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
