"""Claims must trace to evidence .

Every row of docs/CLAIMS-REGISTER.md either names a committed evidence file that
exists, or is explicitly marked _pending_ (evidence not yet produced). A README
number that is neither backed nor pending is how unsupported claims creep back in.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTER = ROOT / "docs" / "CLAIMS-REGISTER.md"


def _rows() -> list[list[str]]:
    lines = REGISTER.read_text(encoding="utf-8").splitlines()
    rows = [ln for ln in lines if ln.startswith("|") and not re.match(r"^\|\s*-", ln)]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in rows[1:]]


class ClaimsRegisterTests(unittest.TestCase):
    def test_register_exists_with_header(self) -> None:
        self.assertTrue(REGISTER.is_file(), "docs/CLAIMS-REGISTER.md is missing")
        header = REGISTER.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any("Evidence" in line and "Claim" in line for line in header))

    def test_every_claim_has_evidence_or_is_pending(self) -> None:
        for row in _rows():
            claim, value, evidence = row[0], row[1], row[2]
            if value == "_pending_" or evidence == "_pending_":
                continue
            target = ROOT / evidence.split()[0]
            self.assertTrue(
                target.exists(), f"claim {claim!r} cites missing evidence {evidence!r}"
            )

    def test_no_unregistered_title_count(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        registered = " ".join(" ".join(row[:2]) for row in _rows())
        for n in set(re.findall(r"(\d+) (?:supported )?titles", readme)):
            self.assertIn(
                f"{n} supported game titles",
                registered,
                f"README claim {n} titles is not in the register",
            )


if __name__ == "__main__":
    unittest.main()
