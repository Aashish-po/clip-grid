"""Long video tests against a throwaway ClipGrid server.

Usage: test_longvideo.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_longvideo.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=120) as user:
        # A long video is a job that is processed in the background.
        response = user.get("/api/jobs")
        checks.append(("Jobs list returns 200", response.status_code == 200))

        # Overall status while it runs.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
