"""Server security tests against a throwaway ClipGrid server.

Usage: test_server_security.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_server_security.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Every response carries the security headers.
        response = user.get("/api/status")
        checks.append(
            (
                "Status returns 200 with security headers",
                response.status_code == 200
                and response.headers.get("x-content-type-options") == "nosniff",
            )
        )

        # Public info is open and still hardened.
        response = user.get("/api/public")
        checks.append(
            (
                "Public info returns 200 with security headers",
                response.status_code == 200
                and response.headers.get("x-frame-options") == "DENY",
            )
        )

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
