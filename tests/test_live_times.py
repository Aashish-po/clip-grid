"""Live times tests against a throwaway ClipGrid server.

Usage: test_live_times.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_live_times.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Test live status endpoint (exists but requires job ID)
        response = user.get("/api/live/demo/status")
        checks.append(
            ("Live status returns 200 or 404", response.status_code in (200, 404))
        )

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
