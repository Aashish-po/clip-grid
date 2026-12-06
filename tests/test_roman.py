"""Roman language tests (Hindi and Urdu captions in Roman letters) against a throwaway ClipGrid server.

Usage: test_roman.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_roman.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The speech models that transcribe Hindi and Urdu.
        response = user.get("/api/speech")
        checks.append(("Speech models returns 200", response.status_code == 200))

        # Roman transliteration is a caption setting.
        response = user.get("/api/settings")
        checks.append(("Settings returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
