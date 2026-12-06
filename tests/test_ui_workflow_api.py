"""UI workflow API tests against a throwaway ClipGrid server.

Usage: test_ui_workflow_api.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_ui_workflow_api.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The status the dashboard loads first.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

        # The sync counter the dashboard polls.
        response = user.get("/api/sync")
        checks.append(("Sync returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
