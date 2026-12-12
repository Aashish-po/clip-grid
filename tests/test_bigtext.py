"""Big text on clips tests against a throwaway ClipGrid server.

Usage: test_bigtext.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_bigtext.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Named clip styles carry the big-text look.
        try:
            response = user.get("/api/templates")
            checks.append(("Templates list returns 200", response.status_code == 200))
        except httpx.HTTPError as exc:
            checks.append((f"Templates list returns 200 ({exc})", False))

        # Clip text and look defaults live in settings.
        try:
            response = user.get("/api/settings")
            checks.append(("Settings returns 200", response.status_code == 200))
        except httpx.HTTPError as exc:
            checks.append((f"Settings returns 200 ({exc})", False))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
