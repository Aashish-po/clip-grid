"""Abuse and limit tests against a throwaway ClipGrid server.

Usage: test_abuse.py <base url> <project root>
"""

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator

import httpx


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


def run_probe(code: str, project_root: str, python: str) -> str:
    result = subprocess.run(
        [python, "-c", code],
        check=True,
        cwd=project_root,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def verify_user(user: httpx.Client, project_root: str, python: str) -> None:
    user_id = user.get("/api/auth/me").json()["user"]["id"]
    subprocess.run(
        [
            python,
            "-c",
            f"from app import auth, db; db.init(); auth.mark_verified({user_id!r})",
        ],
        check=True,
        cwd=project_root,
        env=os.environ,
        capture_output=True,
        text=True,
    )


def check_body_limits(checks: Checks, anonymous: httpx.Client) -> None:
    body = b"x" * (300 * 1024)
    checks.expect(
        "300 KB login body refused (signed out)",
        anonymous.post(
            "/api/auth/login",
            content=body,
            headers={
                "Origin": str(anonymous.base_url).rstrip("/"),
                "Content-Type": "application/json",
            },
        ).status_code,
        413,
    )
    checks.expect(
        "300 KB body to an unknown address refused",
        anonymous.post("/api/auth/nothing-here", content=body).status_code,
        413,
    )

    def chunks() -> Iterator[bytes]:
        for _ in range(40):
            yield b"y" * 16384

    checks.expect(
        "chunked 640 KB body with no length refused",
        anonymous.post(
            "/api/auth/login",
            content=chunks(),
            headers={
                "Origin": str(anonymous.base_url).rstrip("/"),
                "Content-Type": "application/json",
            },
        ).status_code,
        lambda status: status in (413, 400),
    )


def check_sync(checks: Checks, user: httpx.Client, anonymous: httpx.Client) -> int:
    first = user.get("/api/sync").json()
    checks.expect(
        "first sync sends everything",
        sorted(first),
        ["accounts", "ai", "creators", "jobs", "unread", "v"],
    )
    unchanged = user.get("/api/sync", params={"v": first["v"]}).json()
    checks.expect("second sync says nothing changed", unchanged, {"v": first["v"]})

    # channel_url is unique across the whole database (app/db.py), not per
    # user, so a fixed handle collides on any re-run against a server whose
    # data was not wiped (e.g. a manually started dev instance).
    suffix = uuid.uuid4().hex[:8]
    creator_name = f"Sync Test {suffix}"
    resp = user.post(
        "/api/creators",
        json={
            "name": creator_name,
            "platform": "youtube",
            "channel_url": f"https://youtube.com/@sync-test-{suffix}",
        },
        headers={"Origin": str(user.base_url).rstrip("/")},
    )
    checks.expect("creator created", resp.status_code, 201)
    if resp.status_code != 201:
        raise RuntimeError(
            f"Could not create sync-test creator: {resp.status_code} {resp.text}"
        )
    creator_id: int = resp.json()["id"]

    # Bump sync token by getting fresh sync
    updated = user.get("/api/sync").json()
    checks.expect(
        "sync notices a new creator",
        [creator["name"] for creator in updated.get("creators", [])],
        [creator_name],
    )
    checks.expect(
        "sync needs a session",
        anonymous.get("/api/sync").status_code,
        401,
    )
    return creator_id


def check_unverified_account(checks: Checks, user: httpx.Client) -> None:
    origin = {"Origin": str(user.base_url).rstrip("/")}
    checks.expect(
        "unverified cannot start a job",
        user.post(
            "/api/jobs",
            json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            headers=origin,
        ).status_code,
        403,
    )
    checks.expect(
        "unverified upload refused before the file is read",
        user.post(
            "/api/upload",
            files={"file": ("a.mp4", b"0" * 200000, "video/mp4")},
            headers=origin,
        ).status_code,
        403,
    )


def check_job_validation(checks: Checks, user: httpx.Client) -> None:
    origin = {"Origin": str(user.base_url).rstrip("/")}
    checks.expect(
        "verified now",
        user.get("/api/auth/me").json()["user"]["verified"],
        True,
    )

    bad_options = (
        {"range_start": -5},
        {"range_start": 50, "range_end": 10},
        {"quality": "abc"},
        {"range_end": "NaN"},
    )
    for options in bad_options:
        checks.expect(
            f"options {options} refused",
            user.post(
                "/api/jobs",
                json={
                    "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "options": options,
                },
                headers=origin,
            ).status_code,
            400,
        )

    invalid_urls = (
        ("non-video site refused", "http://169.254.169.254/latest/meta-data"),
        ("look-alike host refused", "https://youtube.com.evil.example/watch?v=1"),
        ("user@host trick refused", "https://youtube.com@127.0.0.1/x"),
    )
    for name, url in invalid_urls:
        checks.expect(
            name,
            user.post("/api/jobs", json={"url": url}, headers=origin).status_code,
            400,
        )
    checks.expect(
        "no jobs were created by any of that", user.get("/api/jobs").json(), []
    )
    checks.expect(
        "upload of a non-video refused",
        user.post(
            "/api/upload",
            files={"file": ("a.exe", b"MZ" + b"0" * 1000, "application/octet-stream")},
            headers=origin,
        ).status_code,
        400,
    )


def check_google_sign_in(checks: Checks, anonymous: httpx.Client) -> None:
    response = anonymous.get(
        "/auth/google/callback",
        params={"code": "x", "state": "y"},
        follow_redirects=False,
    )
    checks.expect(
        "google callback without the browser's cookie",
        response.headers.get("location"),
        "/login?error=google",
    )


def check_caching(
    checks: Checks,
    user: httpx.Client,
    anonymous: httpx.Client,
    fresh: httpx.Client,
) -> None:
    for path, client in (
        ("/", fresh),
        ("/login", fresh),
        ("/app", user),
        ("/brand/favicon.svg", anonymous),
        ("/assets/ascii.js", anonymous),
    ):
        first = client.get(path)
        etag = first.headers.get("etag", "")
        unchanged = client.get(path, headers={"If-None-Match": etag})
        checks.expect(
            f"{path} is not re-sent when unchanged",
            (
                first.status_code,
                bool(etag),
                unchanged.status_code,
                len(unchanged.content),
            ),
            (200, True, 304, 0),
        )
        checks.expect(
            f"{path} is sent again when the copy is old",
            client.get(path, headers={"If-None-Match": '"something-else"'}).status_code,
            200,
        )

    checks.expect(
        "the signed-in app page is never kept by a shared cache",
        "private" in user.get("/app").headers.get("cache-control", ""),
        True,
    )
    checks.expect(
        "API answers are never cached",
        user.get("/api/status").headers.get("cache-control"),
        "no-store",
    )
    unauthenticated = httpx.Client(base_url=str(user.base_url), timeout=60)
    try:
        response = unauthenticated.get(
            "/app",
            headers={"If-None-Match": user.get("/app").headers.get("etag", "")},
            follow_redirects=False,
        )
        checks.expect("not-modified never bypasses sign-in", response.status_code, 303)
    finally:
        unauthenticated.close()

    checks.expect(
        "redirects are never cached",
        fresh.get("/app", follow_redirects=False).headers.get("cache-control"),
        "private, no-store",
    )
    checks.expect(
        "a missing file is never cached",
        fresh.get("/brand/nope.png").headers.get("cache-control"),
        "private, no-store",
    )


def check_proxy_address(checks: Checks, project_root: str, python: str) -> None:
    ip_probe = """
import os
os.environ["CLIPGRID_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
os.environ["CLIPGRID_TRUST_PROXY"] = "1"
from app import server
from starlette.datastructures import Headers
class Request:
    def __init__(self, peer, headers):
        self.headers = Headers(headers)
        self.client = type("Client", (), {"host": peer})()
print(
    server._ip(Request("203.0.113.9", {"cf-connecting-ip": "1.2.3.4"})),
    server._ip(Request("10.0.0.2", {
        "x-forwarded-for": "172.67.1.1",
        "cf-connecting-ip": "1.2.3.4",
    })),
    server._ip(Request("10.0.0.2", {
        "x-forwarded-for": "198.51.100.7",
        "cf-connecting-ip": "1.2.3.4",
    })),
)
"""
    checks.expect(
        "a forged visitor header is ignored, the CDN's is used",
        run_probe(ip_probe, project_root, python).split(),
        ["203.0.113.9", "1.2.3.4", "198.51.100.7"],
    )

    xff_probe = """
import os
os.environ["CLIPGRID_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
from app import server
from starlette.datastructures import Headers
class Request:
    def __init__(self, peer, headers):
        self.headers = Headers(headers) if isinstance(headers, dict) else Headers(raw=headers)
        self.client = type("Client", (), {"host": peer})()
cases = [
    ("1", "10.0.0.2", {"x-forwarded-for": "172.67.1.1, 198.51.100.7", "cf-connecting-ip": "1.2.3.4"}),
    ("1", "10.0.0.2", [(b"x-forwarded-for", b"172.67.1.1"), (b"x-forwarded-for", b"198.51.100.7"), (b"cf-connecting-ip", b"1.2.3.4")]),
    ("1", "10.0.0.2", {"x-forwarded-for": "9.9.9.9, 172.67.1.1", "cf-connecting-ip": "1.2.3.4"}),
    ("1", "203.0.113.9", {"x-forwarded-for": "172.67.1.1", "cf-connecting-ip": "1.2.3.4"}),
    ("0", "10.0.0.2", {"x-forwarded-for": "198.51.100.7"}),
]
addresses = []
for trust, peer, headers in cases:
    os.environ["CLIPGRID_TRUST_PROXY"] = trust
    addresses.append(server._ip(Request(peer, headers)))
print(" ".join(addresses))
"""
    checks.expect(
        "the rightmost forwarded hop is believed only from a private proxy",
        run_probe(xff_probe, project_root, python).split(),
        ["198.51.100.7", "198.51.100.7", "1.2.3.4", "203.0.113.9", "10.0.0.2"],
    )

    uvicorn_probe = """
import asyncio
import os
from unittest import mock
os.environ["CLIPGRID_CLIENT_IP_HEADER"] = "CF-Connecting-IP"
os.environ["CLIPGRID_AUTO_RELOAD"] = "0"
os.environ["CLIPGRID_OPEN_BROWSER"] = "0"
from fastapi import Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from app import server
def startup_config(trust):
    os.environ["CLIPGRID_TRUST_PROXY"] = trust
    with mock.patch.object(server.uvicorn.Server, "run", autospec=True) as run:
        server.main()
        run.assert_called_once()
        return run.call_args.args[0].config
captured = startup_config("1")
seen = []
async def inner(scope, receive, send):
    seen.append(server._ip(Request(scope)))
middleware = (
    ProxyHeadersMiddleware(inner, trusted_hosts=captured.forwarded_allow_ips)
    if captured.proxy_headers
    else inner
)
async def check_requests():
    for peer, headers in [
        ("10.0.0.2", [(b"x-forwarded-for", b"172.67.1.1, 198.51.100.7"), (b"cf-connecting-ip", b"1.2.3.4")]),
        ("203.0.113.9", [(b"x-forwarded-for", b"172.67.1.1"), (b"cf-connecting-ip", b"1.2.3.4")]),
    ]:
        await middleware({
            "type": "http",
            "client": (peer, 1234),
            "headers": headers,
            "scheme": "http",
        }, None, None)
asyncio.run(check_requests())
seen.append(str(startup_config("0").proxy_headers))
print(" ".join(seen))
"""
    checks.expect(
        "uvicorn proxy_headers does not rewrite the client to a forged leftmost hop",
        run_probe(uvicorn_probe, project_root, python).split()[-3:],
        ["198.51.100.7", "203.0.113.9", "False"],
    )


def check_throttles(
    checks: Checks, user: httpx.Client, anonymous: httpx.Client, creator_id: int
) -> None:
    origin = {
        "Origin": str(user.base_url).rstrip("/"),
        "Connection": "close",
    }
    edit_codes = [
        user.patch(
            f"/api/creators/{creator_id}",
            json={"auto_clip_live": True},
            headers=origin,
        ).status_code
        for _ in range(65)
    ]
    checks.expect(
        "creator edits are throttled", (edit_codes[0], edit_codes[-1]), (200, 429)
    )

    email = user.get("/api/auth/me").json()["user"]["email"]
    failed_logins = [
        anonymous.post(
            "/api/auth/login",
            json={"email": email, "password": "wrong"},
            headers=origin,
        ).status_code
        for _ in range(10)
    ]
    checks.expect("password guessing is throttled", failed_logins[-1], 400)
    throttled = anonymous.post(
        "/api/auth/login",
        json={"email": email, "password": "wrong"},
        headers=origin,
    )
    checks.expect("...and says so", "Too many" in throttled.text, True)


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: test_abuse.py <base url> <project root>", file=sys.stderr)
        return 2

    base_url, project_root = sys.argv[1:]
    checks = Checks()
    origin = {"Origin": base_url}
    email = f"zed-{uuid.uuid4().hex}@example.com"

    with (
        httpx.Client(base_url=base_url + "/", timeout=60) as user,
        httpx.Client(base_url=base_url + "/", timeout=60) as anonymous,
        httpx.Client(base_url=base_url + "/", timeout=60) as login_client,
        httpx.Client(base_url=base_url, timeout=60) as fresh,
    ):
        response = user.post(
            "/api/auth/signup",
            json={"email": email, "password": "test-pass-123", "name": "Zed"},
            headers=origin,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Could not create test account: {response.text}")

        check_body_limits(checks, anonymous)
        checks.expect(
            "normal login still works",
            login_client.post(
                "/api/auth/login",
                json={"email": email, "password": "test-pass-123"},
                headers=origin,
            ).status_code,
            200,
        )
        creator_id = check_sync(checks, user, anonymous)
        check_unverified_account(checks, user)

        verify_user(user, project_root, sys.executable)
        check_job_validation(checks, user)
        check_google_sign_in(checks, anonymous)
        check_caching(checks, user, anonymous, fresh)
        check_proxy_address(checks, project_root, sys.executable)
        check_throttles(checks, user, anonymous, creator_id)

    print(f"\n{len(checks.failures)} failed" if checks.failures else "\nALL PASSED")
    return 1 if checks.failures else 0


if __name__ == "__main__":
    sys.exit(main())
