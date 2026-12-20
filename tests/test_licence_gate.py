"""The licence gate must fail a forbidden dependency (plan 01 / CMP-05).

Feeds check_licences.py a fake dependency graph with an AGPL package and an
unknown-licence package, and asserts both are rejected; a clean graph passes.
"""

from __future__ import annotations

import importlib.util
import io
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_licences", ROOT / "scripts" / "check_licences.py"
    )
    if spec is None or spec.loader is None:
        raise ImportError("Could not load check_licences module")
    mod = importlib.util.module_from_spec(spec)
    if mod is None:
        raise ImportError("Could not create module")
    spec.loader.exec_module(mod)
    return mod


class LicenceGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load()

    def _run(self, py: dict[str, str], js: dict[str, str] | None = None) -> int:
        mod = self.mod
        mod._python_graph = lambda: py  # type: ignore[attr-defined]
        mod._js_graph = lambda: js or {}  # type: ignore[attr-defined]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return mod.main([])  # type: ignore[no-any-return]

    def test_agpl_dependency_fails(self) -> None:
        self.assertEqual(self._run({"evil-algo": "AGPL-3.0-only"}), 1)

    def test_unknown_licence_fails(self) -> None:
        self.assertEqual(self._run({"mystery-lib": "UNKNOWN"}), 1)

    def test_gpl_fails_even_next_to_permissive(self) -> None:
        self.assertEqual(self._run({"fine": "MIT", "trap": "GPL-2.0"}), 1)

    def test_clean_graph_passes(self) -> None:
        self.assertEqual(
            self._run({"fine": "MIT", "apache": "Apache-2.0"}, {"react": "MIT"}), 0
        )

    def test_lgpl_is_review_not_failure(self) -> None:
        self.assertEqual(self._run({"psycopg": "LGPL-3.0-only"}), 0)


if __name__ == "__main__":
    unittest.main()
