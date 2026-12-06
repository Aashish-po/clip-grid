"""Permission tests against a throwaway ClipGrid server.

Usage: test_permissions.py <base url> <project root> <python>
"""

from __future__ import annotations

import sys
import uuid

import httpx


def main() -> int:
    if len(sys.argv) != 4:
        print(
            "Usage: test_permissions.py <base url> <project root> <python>",
            file=sys.stderr,
        )
        return 2

    base_url, _project_root, _python = sys.argv[1:]
    base = f"{base_url}/"
    origin = {"Origin": base_url}

    checks = Checks()

    with (
        httpx.Client(base_url=base, timeout=60) as user,
        httpx.Client(base_url=base, timeout=60) as anonymous,
    ):
        # Create a real account so the signed-in checks are meaningful.
        response = user.post(
            "/api/auth/signup",
            json={
                "email": f"perm-{uuid.uuid4().hex}@example.com",
                "password": "test-pass-123",
                "name": "Perm",
            },
            headers=origin,
        )
        checks.expect("account created", response.status_code, 200)

        # Test basic permission checks
        response = user.get("/api/auth/me")
        checks.expect("user can get auth me", response.status_code, 200)
        checks.expect(
            "auth me shows the signed-in user",
            bool(response.json().get("user")),
            True,
        )

        # A protected endpoint is closed to anonymous callers.
        response = anonymous.get("/api/status")
        checks.expect("anonymous cannot read status", response.status_code, 401)

        # Test creator permissions
        user.post("/api/creators", json={"name": "Perm Test"}, headers=origin)
        response = user.get("/api/creators")
        checks.expect("user can list creators", response.status_code, 200)

    print(f"\n{len(checks.failures)} failed" if checks.failures else "\nALL PASSED")
    return 1 if checks.failures else 0


class Checks:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def expect(self, name: str, actual: object, expected: object) -> None:
        passed = expected(actual) if callable(expected) else actual == expected
        print(
            ("PASS " if passed else "FAIL ")
            + name
            + ("" if passed else f"   got {actual!r}")
        )
        if not passed:
            self.failures.append(name)


if __name__ == "__main__":
    sys.exit(main())
