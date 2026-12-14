"""Updates tests against a throwaway ClipGrid server.

Usage: test_updates.py <base url>
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException, Request, Response


class UpdateTests(unittest.TestCase):
    def setUp(self):
        from app import config, updates

        self.u = updates
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "ROOT", self.root))
        self.old, self.new = "a" * 40, "b" * 40
        self.enterContext(
            patch.multiple(
                updates,
                RUNNING=self.old,
                REPO="owner/project",
                BRANCH="release/test",
                _state={"result": None},
            )
        )
        self.git = self.root / ".git"
        self.git.mkdir()
        (self.git / "HEAD").write_text("ref: refs/heads/release/test\n")
        self.ref = self.git / "refs/heads/release/test"
        self.ref.parent.mkdir(parents=True)
        self.ref.write_text(self.old)
        self.ui = self.root / "ui"
        self.ui.mkdir()
        (self.ui / "package-lock.json").touch()
        self.commands = []
        self.fail_on = ""
        self.dirty = ""
        self.mock_run = self.enterContext(
            patch.object(subprocess, "run", side_effect=self.command)
        )

    def command(self, args, **kwargs):
        self.commands.append(args)
        out = ""
        if self.fail_on in args:
            return SimpleNamespace(returncode=1, stderr="private details")
        if args[1] == "branch":
            out = "release/test"
        elif args[1] == "status":
            out = self.dirty
        elif args[1] == "rev-parse":
            out = self.ref.read_text() if args[2] == "HEAD" else self.new
        elif args[1] == "merge":
            self.assertIn("--ff-only", args)
            self.ref.write_text(args[-1])
            out = "Already up to date."
        elif args[1] == "diff":
            out = "requirements.txt\0ui/src/page.tsx\0"
        elif "build" in args:
            bundle = Path(args[-1])
            bundle.mkdir()
            (bundle / "index.html").write_text("built")
        return SimpleNamespace(returncode=0, stdout=out)

    def test_bytecode_cleanup_preserves_data(self):
        cache = self.root / "app" / "routers" / "__pycache__"
        cache.mkdir(parents=True)
        (cache / "live.pyc").touch()
        (cache / "keep.txt").touch()
        (self.root / "data.pyc").touch()
        self.u.clear_bytecode()
        self.assertFalse((cache / "live.pyc").exists())
        self.assertTrue((cache / "keep.txt").exists())
        self.assertTrue((self.root / "data.pyc").exists())

    def test_install_retry_and_restart(self):
        self.fail_on = "build"
        with self.assertRaisesRegex(self.u.UpdateError, "Frontend build"):
            self.u.install()
        self.assertEqual(self.u.current(), self.new)
        self.assertFalse(self.u.version()["restart_required"])
        self.assertIn(
            [
                "git",
                "fetch",
                "--no-tags",
                "https://github.com/owner/project.git",
                "refs/heads/release/test",
            ],
            self.commands,
        )
        self.assertTrue(any("pip" in args for args in self.commands))
        self.assertTrue(any("ci" in args for args in self.commands))
        self.fail_on = ""
        result = self.u.install()
        self.assertTrue(result["updated"] and result["restart_required"])
        self.assertEqual((self.ui / "dist/index.html").read_text(), "built")
        self.assertEqual(
            self.u.version(),
            {
                "commit": "bbbbbbb",
                "branch": "release/test",
                "installed_commit": "bbbbbbb",
                "running_commit": "aaaaaaa",
                "restart_required": True,
            },
        )
        self.commands.clear()
        result = self.u.install()
        self.assertFalse(result["updated"])
        self.assertTrue(result["restart_required"])
        self.assertFalse(
            any("merge" in args or "build" in args for args in self.commands)
        )

    def test_dirty_or_divergent(self):
        self.dirty = "?? local.txt"
        with self.assertRaisesRegex(self.u.UpdateError, "local changes"):
            self.u.install()
        self.dirty = ""
        self.fail_on = "merge-base"
        with self.assertRaisesRegex(self.u.UpdateError, "Fast-forward"):
            self.u.install()
        self.assertEqual(self.u.current(), self.old)

    def test_dependency_failure(self):
        self.fail_on = "pip"
        with self.assertRaisesRegex(
            self.u.UpdateError, "Python dependency installation"
        ):
            self.u.install()
        self.assertFalse(self.u.installing())
        self.fail_on = "ci"
        with self.assertRaisesRegex(
            self.u.UpdateError, "Frontend dependency installation"
        ):
            self.u.install()

    def test_invalid_target_missing_git_and_zip(self):
        with (
            patch.object(self.u, "BRANCH", "../wrong"),
            self.assertRaisesRegex(self.u.UpdateError, "Invalid"),
        ):
            self.u.install()
        self.mock_run.assert_not_called()
        self.mock_run.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(self.u.UpdateError, "Install Git"):
            self.u.install()
        self.git.rename(self.root / "metadata")
        self.assertEqual(self.u.version()["commit"], "unknown")
        with self.assertRaisesRegex(self.u.UpdateError, "ZIP"):
            self.u.install()


class RestartTests(unittest.TestCase):
    def setUp(self):
        from app import ctx, server, updates

        self.server = server
        self.request = Request({"type": "http", "method": "POST", "headers": []})
        self.response = Response()
        self.process = SimpleNamespace(should_exit=False)
        self.enterContext(
            patch.multiple(server, _server=self.process, _restart_requested=False)
        )
        self.enterContext(patch.object(server, "_admin"))
        self.enterContext(patch.object(ctx, "bump"))
        self.idle = self.enterContext(patch.object(server, "_check_update_idle"))
        self.clear = self.enterContext(patch.object(updates, "clear_bytecode"))
        self.install = self.enterContext(
            patch.object(
                updates,
                "install",
                return_value={
                    "ok": True,
                    "updated": False,
                    "restart_required": False,
                },
            )
        )

    def test_current_version_restarts(self):
        result = self.server.system_update(self.request, self.response)
        self.assertTrue(result["restarting"] and self.process.should_exit)
        self.assertTrue(self.server._restart_requested)
        self.assertEqual(self.response.headers["Clear-Site-Data"], '"cache"')
        self.clear.assert_called_once()

    def test_work_started_during_install(self):
        self.idle.side_effect = [None, HTTPException(409, "Busy")]
        with self.assertRaises(HTTPException):
            self.server.system_update(self.request, self.response)
        self.assertFalse(self.process.should_exit)
        self.clear.assert_not_called()

    def test_failed_install_keeps_running(self):
        from app.updates import UpdateError

        self.install.side_effect = UpdateError("Failed")
        with self.assertRaises(HTTPException):
            self.server.system_update(self.request, self.response)
        self.assertFalse(self.process.should_exit)
        self.clear.assert_not_called()


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_updates.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The new-version notice is part of status.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

        # The overview the dashboard shows.
        response = user.get("/api/overview")
        checks.append(("Overview returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
