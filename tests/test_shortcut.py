"""Shortcut tests against a throwaway ClipGrid server.

Usage: test_shortcut.py <base url>
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException, Request, Response


class LocalActions(unittest.TestCase):
    def setUp(self):
        from app import config, jobs, live, server

        self.s = server
        self.request = Request(
            {"type": "http", "client": ("127.0.0.1", 12345), "headers": []}
        )
        self.request.state.user = SimpleNamespace(is_admin=True)
        self.process = SimpleNamespace(should_exit=False)
        self.enterContext(patch.object(server, "_server", self.process))
        self.enterContext(patch.object(config, "ACCOUNTS", False))
        self.enterContext(patch.dict("os.environ", CLIPGRID_TRUST_PROXY=""))
        self.enterContext(patch.object(Path, "exists", return_value=False))
        self.running = self.enterContext(
            patch.object(jobs, "running_now", return_value=0)
        )
        self.live = self.enterContext(patch.object(live, "active", return_value=[]))

    def test_quit_gates(self):
        for jobs, live in [(1, []), (0, [object()])]:
            self.running.return_value = jobs
            self.live.return_value = live
            caps = self.s.app_capabilities(self.request)
            self.assertTrue(caps["launch"] and caps["reason"])
            self.assertFalse(caps["quit"])
            with self.assertRaises(HTTPException) as error:
                self.s.app_quit(self.request)
            self.assertEqual(error.exception.status_code, 409)
            self.assertFalse(self.process.should_exit)

    def test_graceful_quit(self):
        self.assertEqual(
            self.s.app_capabilities(self.request),
            {"launch": True, "quit": True, "reason": ""},
        )
        self.assertEqual(self.s.app_quit(self.request), {"ok": True})
        self.assertTrue(self.process.should_exit)

    def test_permissions(self):
        from app import config

        with patch.object(config, "ACCOUNTS", True):
            caps = self.s.app_capabilities(self.request)
            self.assertFalse(caps["launch"] or caps["quit"])
        self.request.scope["client"] = ("192.0.2.1", 12345)
        self.assertFalse(self.s.app_capabilities(self.request)["launch"])
        self.request.state.user.is_admin = False
        for action in (
            self.s.app_capabilities,
            self.s.app_launch,
            self.s.app_quit,
            self.s.system_version,
            lambda request: self.s.system_update(request, Response()),
        ):
            with self.assertRaises(HTTPException) as error:
                action(self.request)
            self.assertEqual(error.exception.status_code, 404)

    def test_usage_failure(self):
        from app import db

        with patch.object(db, "engine") as engine:
            engine.connect.side_effect = RuntimeError("private details")
            with self.assertRaises(HTTPException) as error:
                self.s.read_ai_usage(None, "test")
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn("private", error.exception.detail)


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_shortcut.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The desktop shortcut points at the connected apps.
        response = user.get("/api/apps")
        checks.append(("Connected apps returns 200", response.status_code == 200))

        # Shortcut preferences live in settings.
        response = user.get("/api/settings")
        checks.append(("Settings returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
