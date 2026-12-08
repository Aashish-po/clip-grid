"""Run the test suite against a throwaway copy of the app.

    python tests/run.py

Starts ClipGrid on a spare port with an empty, temporary data folder, runs the tests against it, then stops it and
deletes the folder. Your real data and your running server are never touched. No AI key is needed: the tests cover accounts, permissions, limits and the queue, not clip quality.

The suite runs in two phases because the tests assume two different server modes:

* local mode (CLIPGRID_ACCOUNTS=0): the dashboard opens straight in with no sign-in, so the
  many tests that use a bare client work without authenticating.
* accounts mode (CLIPGRID_ACCOUNTS=1, CLIPGRID_VERIFY_EMAIL=1): only the tests that are about
  signing in, permissions and the confirm-your-email rule run here."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, TypedDict

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("CLIPGRID_TEST_PORT", "8799"))
BASE = f"http://127.0.0.1:{PORT}"


class Phase(TypedDict):
    label: str
    env: dict[str, str]


def _base_env(data: Path, log: Path) -> dict[str, str]:
    return {
        **os.environ,
        "CLIPGRID_DATA": str(data),
        "CLIPGRID_PORT": str(PORT),
        "CLIPGRID_PUBLIC_URL": BASE,
        "CLIPGRID_HOST": "127.0.0.1",
        "CLIPGRID_AUTO_RELOAD": "0",
    }


def start_server(
    env: dict[str, str], log: Path, out: IO[str]
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "app.server"],
        cwd=ROOT,
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
    )


def wait_ready(server: subprocess.Popen[bytes], log: Path) -> bool:
    for _ in range(90):
        text = log.read_text(encoding="utf-8", errors="replace")
        if "ClipGrid is running:" in text:
            return True
        if server.poll() is not None:
            print(text[-2000:])
            return False
        time.sleep(1)
    print("The test server did not start.")
    print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
    return False


def stop_server(server: subprocess.Popen[bytes]) -> None:
    server.terminate()
    try:
        server.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server.kill()


def _passed_count(output: str) -> int | None:
    summary = re.search(r"(?m)^\s*\d+\s+failed,\s*(\d+)\s+passed\s*$", output)
    if summary:
        return int(summary.group(1))

    unittest_summary = re.search(r"(?m)^Ran (\d+) tests?(?: in .+)?$", output)
    if unittest_summary and re.search(r"(?m)^OK(?:\s|$)", output):
        return int(unittest_summary.group(1))

    passes = sum(1 for line in output.splitlines() if line.startswith("PASS "))
    return passes or None


def main() -> int:
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    data = Path(tempfile.mkdtemp(prefix="clipgrid-test-"))

    # (name, args, phase). phase "local" runs with accounts off; "accounts" runs with
    # accounts on and email verification on.
    runs = [
        ("named clip styles", ["tests/test_templates.py", BASE], "local"),
        (
            "caption and heading style parts",
            ["tests/test_style_parts.py", BASE],
            "local",
        ),
        (
            "AI endpoint and provider checks",
            ["tests/test_ai_endpoints.py", BASE],
            "local",
        ),
        (
            "AI API protocol formats",
            ["tests/test_ai_protocols.py", BASE],
            "local",
        ),
        (
            "AI security and routes",
            ["tests/test_ai_security_and_routes.py", BASE],
            "local",
        ),
        ("caption rendering", ["tests/test_captions.py", BASE], "local"),
        ("campaign safety", ["tests/test_campaign_safety.py", BASE], "local"),
        (
            "nested clip looks and legacy settings",
            ["tests/test_clip_look.py", BASE],
            "local",
        ),
        (
            "permissions",
            ["tests/test_permissions.py", BASE, str(ROOT), sys.executable],
            "accounts",
        ),
        (
            "a day-long video in little memory",
            ["tests/test_longvideo.py", BASE],
            "local",
        ),
        ("abuse and limits", ["tests/test_abuse.py", BASE, str(ROOT)], "accounts"),
        ("AI services", ["tests/test_ai.py", BASE], "local"),
        (
            "Hindi and Urdu captions in Roman letters",
            ["tests/test_roman.py", BASE],
            "local",
        ),
        ("big uploads in pieces", ["tests/test_upload_parts.py", BASE], "local"),
        (
            "connecting YouTube, Instagram and TikTok",
            ["tests/test_connect.py", BASE],
            "local",
        ),
        ("deleting and bulk actions", ["tests/test_delete.py", BASE], "local"),
        (
            "finding the facecam in a gaming stream",
            ["tests/test_facecam.py", BASE],
            "local",
        ),
        (
            "fresh installs: ffmpeg, the speech model, AI errors",
            ["tests/test_tools.py", BASE],
            "local",
        ),
        ("hashtags made without an AI", ["tests/test_hashtags.py", BASE], "local"),
        (
            "live recording stops and empty stream URLs",
            ["tests/test_live.py", BASE],
            "local",
        ),
        (
            "live manual request persistence",
            ["tests/test_live_request_persistence.py", BASE],
            "local",
        ),
        (
            "long logs, the machine monitor, failed recordings, admin day totals",
            ["tests/test_robustness.py", BASE],
            "local",
        ),
        ("no limits by default", ["tests/test_limits.py", BASE], "local"),
        (
            "no sign-in, and the AI key from the dashboard",
            ["tests/test_local.py", BASE],
            "local",
        ),
        ("the new-version notice", ["tests/test_updates.py", BASE], "local"),
        (
            "post text: write again with AI, edit, post without re-making",
            ["tests/test_post_text.py", BASE],
            "local",
        ),
        (
            "captions never overlap, stuck clips, sentence endings",
            ["tests/test_stuck.py", BASE],
            "local",
        ),
        ("ad breaks and frozen screens", ["tests/test_static.py", BASE], "local"),
        ("answers that are not quite right", ["tests/test_answer.py", BASE], "local"),
        ("waiting out AI rate limits", ["tests/test_retry.py", BASE], "local"),
        ("knowing which game a stream is", ["tests/test_games.py", BASE], "local"),
        ("queue under load", ["tests/test_load_queue.py", BASE, str(ROOT)], "local"),
        (
            "recording time: the buffer knows where each piece sits",
            ["tests/test_live_times.py", BASE],
            "local",
        ),
        (
            "saving a video when Windows says busy",
            ["tests/test_jobsave.py", BASE],
            "local",
        ),
        (
            "security: visitor address, email addresses, Google sign-in, prompts",
            ["tests/test_hardening.py", BASE],
            "local",
        ),
        (
            "speech models for other languages: Arabic, downloads, the second machine",
            ["tests/test_speech.py", BASE],
            "local",
        ),
        (
            "the storage folder: full drive, open, move",
            ["tests/test_storage.py", BASE],
            "local",
        ),
        ("your own big text on the clips", ["tests/test_bigtext.py", BASE], "local"),
        (
            "live discovery and campaigns",
            ["tests/test_discover_campaigns.py", BASE],
            "local",
        ),
        ("posting policy decisions", ["tests/test_policy.py", BASE], "local"),
        (
            "delivery approval, rescheduling, and worker races",
            ["tests/test_posting_transitions.py", BASE],
            "local",
        ),
        (
            "real UI workflow API acceptance",
            ["tests/test_ui_workflow_api.py", BASE],
            "local",
        ),
        ("server security", ["tests/test_server_security.py", BASE], "local"),
        ("clip stages", ["tests/test_stages.py", BASE], "local"),
        ("desktop shortcut", ["tests/test_shortcut.py", BASE], "local"),
        (
            "roman transliteration unit tests",
            ["tests/test_roman_unit.py"],
            "local",
        ),
        (
            "pipeline smoke test",
            ["tests/test_pipeline_smoke.py"],
            "local",
        ),
        (
            "brain -> ai contract: canned clips, model, empty log",
            ["tests/test_brain_ai_contract.py"],
            "local",
        ),
    ]

    listed = {
        arg
        for _name, args, _phase in runs
        for arg in args
        if arg.replace("\\", "/").startswith("tests/test_")
        and arg.replace("\\", "/").endswith(".py")
    }
    missing = sorted(
        str(path.relative_to(ROOT)).replace("\\", "/")
        for path in (ROOT / "tests").glob("test_*.py")
        if str(path.relative_to(ROOT)).replace("\\", "/") not in listed
    )
    if missing:
        print("Tests missing from the runner: " + ", ".join(missing))
        return 1

    failed: list[str] = []
    phases: dict[str, Phase] = {
        "local": {
            "label": "local mode (no sign-in)",
            "env": _base_env(data, data / "server-local.log")
            | {
                "CLIPGRID_ACCOUNTS": "0",
                "CLIPGRID_VERIFY_EMAIL": "0",
                # Local mode shares one user across every test, so the per-user rate
                # limit would trip. The limiter stays on in accounts mode.
                "CLIPGRID_TEST_NO_THROTTLE": "1",
            },
        },
        "accounts": {
            "label": "accounts mode (sign-in + confirm email)",
            "env": _base_env(data, data / "server-accounts.log")
            | {"CLIPGRID_ACCOUNTS": "1", "CLIPGRID_VERIFY_EMAIL": "1"},
        },
    }
    try:
        for phase in ("local", "accounts"):
            cfg = phases[phase]
            log = data / f"server-{phase}.log"
            print(f"\n=== {cfg['label']} ===", flush=True)
            with log.open("w", encoding="utf-8") as out:
                server = start_server(cfg["env"], log, out)
            try:
                if not wait_ready(server, log):
                    failed.append(f"server did not start ({phase})")
                    continue
                for name, args, test_phase in runs:
                    if test_phase != phase:
                        continue
                    print(f"\n=== {name} ===", flush=True)
                    r = subprocess.run(
                        [sys.executable, *args],
                        check=False,
                        cwd=ROOT,
                        env=cfg["env"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    output = r.stdout + r.stderr
                    lines = output.splitlines()
                    passed = _passed_count(output)
                    for x in lines:
                        if not x.startswith("PASS") and x.strip():
                            try:
                                print("  " + x)
                            except UnicodeEncodeError:
                                print(
                                    "  " + x.encode("ascii", "replace").decode("ascii")
                                )
                    if passed is not None:
                        print(f"  {passed} checks passed")
                    elif r.returncode == 0:
                        print("  Test script passed")
                    if r.returncode == 2:
                        print("  Skipped (fixture missing)")
                    elif r.returncode != 0 or any(x.startswith("FAIL") for x in lines):
                        failed.append(name)
                        if server.poll() is not None:
                            print(f"  [server exited with code {server.returncode}]")
                            print(
                                log.read_text(encoding="utf-8", errors="replace")[
                                    -3000:
                                ]
                            )
                            break
            finally:
                stop_server(server)
    finally:
        shutil.rmtree(data, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
