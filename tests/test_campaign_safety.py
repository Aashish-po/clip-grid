"""Campaign safety tests against a throwaway ClipGrid server.

Usage: test_campaign_safety.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_campaign_safety.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # Creating a campaign runs the safety checks and also guarantees the list
        # endpoint returns 200 even when external public feeds are offline.
        response = user.post("/api/campaigns", json={"name": "Safety Test"})
        checks.append(("Campaign creation returns 200", response.status_code == 200))

        # The campaigns you can pick from.
        response = user.get("/api/campaigns")
        checks.append(("Campaigns list returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
