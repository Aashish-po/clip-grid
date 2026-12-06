"""Connect tests (YouTube, Instagram, TikTok) against a throwaway ClipGrid server.

Usage: test_connect.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_connect.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Connected apps (YouTube, Instagram, TikTok live here).
        response = user.get("/api/apps")
        checks.append(("Connected apps returns 200", response.status_code == 200))

        # Connected posting accounts.
        response = user.get("/api/accounts")
        checks.append(("Accounts returns 200", response.status_code == 200))

        # YouTube cookies used to get past bot checks.
        response = user.get("/api/youtube-cookies")
        checks.append(("YouTube cookies returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
