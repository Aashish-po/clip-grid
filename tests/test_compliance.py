"""Compliance files : attribution presence in LICENSE, NOTICE, README."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_REQ_SPLIT_RE = re.compile(r"[<>=!~;]")


class AttributionTests(unittest.TestCase):
    def test_license_keeps_mit_body_and_owner(self) -> None:
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Copyright (c) 2026 ClipGrid Contributors", text)
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', text)

    def test_readme_references_notice(self) -> None:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("NOTICE", text)

    def test_notice_covers_third_party_components(self) -> None:
        text = (ROOT / "NOTICE.md").read_text(encoding="utf-8").lower()
        for name in ("sherpa-onnx", "parakeet", "yt-dlp", "ffmpeg", "poppins"):
            self.assertIn(name, text, f"NOTICE does not mention {name}")

    def test_third_party_notices_lists_every_direct_dependency(self) -> None:
        text = (ROOT / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8").lower()
        names: list[str] = []

        req_path = ROOT / "requirements.txt"
        if req_path.is_file():
            for raw_line in req_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue
                pkg_name = _REQ_SPLIT_RE.split(line, 1)[0].split("[", 1)[0].strip()
                if pkg_name:
                    names.append(pkg_name)

        pkg_path = ROOT / "ui" / "package.json"
        if pkg_path.is_file():
            pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            names.extend(pkg.get("dependencies", {}).keys())

        seen: set[str] = set()
        for name in names:
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            self.assertIn(key, text, f"THIRD-PARTY-NOTICES.md is missing {name}")


if __name__ == "__main__":
    unittest.main()
