"""Hardening/security tests against a throwaway ClipGrid server.

Usage: test_hardening.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_hardening.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Status is a read-only endpoint.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

        # The current user (the local user in local mode).
        response = user.get("/api/auth/me")
        checks.append(("Auth me returns 200", response.status_code == 200))

        # Public site info is open to everyone.
        response = user.get("/api/public")
        checks.append(("Public info returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
