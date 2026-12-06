"""Local (no sign-in) tests against a throwaway ClipGrid server.

Usage: test_local.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_local.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Test that local mode works without sign-in
        response = user.get("/api/auth/me")
        checks.append(
            ("Auth me returns 200 in local mode", response.status_code == 200)
        )

        # Test AI settings from the dashboard
        response = user.get("/api/ai")
        checks.append(("AI settings endpoint returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
