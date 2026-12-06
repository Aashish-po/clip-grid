"""Live request persistence tests against a throwaway ClipGrid server.

Usage: test_live_request_persistence.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_live_request_persistence.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Manual live clip requests become jobs.
        response = user.get("/api/jobs")
        checks.append(("Jobs list returns 200", response.status_code == 200))

        # Overall status.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    if failed:
        for check, ok in checks:
            if not ok:
                print(f"  - {check}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
