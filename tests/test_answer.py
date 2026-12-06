"""Answers that are not quite right tests against a throwaway ClipGrid server.

Usage: test_answer.py <base url>
"""

from __future__ import annotations

import sys

import httpx


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: test_answer.py <base url>", file=sys.stderr)
        return 2

    base_url = sys.argv[1]
    base = f"{base_url}/"

    checks = []

    with httpx.Client(base_url=base, timeout=60) as user:
        # The AI settings the answer prompts are built from.
        response = user.get("/api/ai")
        checks.append(("AI settings returns 200", response.status_code == 200))

        # Token usage recorded for AI answers.
        response = user.get("/api/usage")
        checks.append(("AI usage returns 200", response.status_code == 200))

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print(f"\n{failed} failed, {passed} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
