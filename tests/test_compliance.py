"""Compliance files : attribution presence in LICENSE, NOTICE, README."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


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
        for line in (
            (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        ):
            line = line.strip()
            if line and not line.startswith("#"):
                names.append(line.split("==")[0].split("[")[0])
        pkg = json.loads((ROOT / "ui" / "package.json").read_text(encoding="utf-8"))
        names += list(pkg.get("dependencies", {}))
        for name in names:
            self.assertIn(
                name.lower(), text, f"THIRD-PARTY-NOTICES.md is missing {name}"
            )


if __name__ == "__main__":
    unittest.main()
