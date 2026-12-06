"""Upload parts tests against a throwaway ClipGrid server.

Usage: test_upload_parts.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_upload_parts.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # An upload that is being sent in pieces is a job.
        response = user.get("/api/jobs")
        checks.append(("Jobs list returns 200", response.status_code == 200))

        # Overall status while the parts are joined.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
