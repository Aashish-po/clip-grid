"""Load queue tests against a throwaway ClipGrid server.

Usage: test_load_queue.py <base url> [root_dir]
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: test_load_queue.py <base url> [root_dir]", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The machine monitor and queue depth are in status.
        response = user.get("/api/status")
        checks.append(("Status returns 200", response.status_code == 200))

        # Jobs waiting in the queue.
        response = user.get("/api/jobs")
        checks.append(("Jobs list returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
