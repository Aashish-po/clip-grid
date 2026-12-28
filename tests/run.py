"""Run the backend suite in isolated local and accounts modes.

    python tests/run.py

Starts ClipGrid on a spare port with an empty, temporary data folder, runs the tests against it, then stops it and
deletes the folder. Your real data and your running server are never touched. No AI key is needed: the tests cover accounts, permissions, limits and the queue, not clip quality.

The suite runs in two phases because the tests assume two different server modes:

* local mode (CLIPGRID_ACCOUNTS=0): the dashboard opens straight in with no sign-in, so the
  many tests that use a bare client work without authenticating.
* accounts mode (CLIPGRID_ACCOUNTS=1, CLIPGRID_VERIFY_EMAIL=1): only the tests that are about
  signing in, permissions and the confirm-your-email rule run here.

After the two server phases it also runs the frontend unit tests (`npm run test` in ui/,
vitest over ui/src/**/*.test.*) when Node and the installed ui dependencies are present;
otherwise that phase is skipped, like a missing fixture, so a Python-only checkout can
still run the backend suite.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO, TypedDict

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("CLIPGRID_TEST_PORT", "8799"))
# Template value in `runs` below: replaced with the phase's actual base URL
# at run time (each phase may end up on a different port, see _pick_port).
BASE = f"http://127.0.0.1:{PORT}"


class Phase(TypedDict):
    label: str
    env: dict[str, str]


def _base_env(data: Path, log: Path, port: int = PORT) -> dict[str, str]:
    base = f"http://127.0.0.1:{port}"
    return {
        **os.environ,
        "CLIPGRID_DATA": str(data),
        "CLIPGRID_PORT": str(port),
        "CLIPGRID_PUBLIC_URL": base,
        "CLIPGRID_HOST": "127.0.0.1",
        "CLIPGRID_AUTO_RELOAD": "0",
        "PYTHONPATH": str(ROOT),
    }


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _pick_port(preferred: int, wait: float = 5.0) -> int:
    """Preferred port if bindable, else a fresh ephemeral one.

    Reusing one fixed port across both phases is fragile: after the local
    phase is terminated its sockets linger (TIME_WAIT on Windows) and the
    accounts server dies at bind time with Errno 10048 -- after printing
    "ClipGrid is running:", which used to pass the readiness check and
    leave the tests talking to a dead port (WinError 10061). A stale dev
    server on the preferred port causes the same cascade.
    """
    deadline = time.monotonic() + wait
    while True:
        if _port_free(preferred):
            return preferred
        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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


def wait_ready(server: subprocess.Popen[bytes], log: Path, base: str) -> bool:
    # The "ClipGrid is running:" log line is printed before uvicorn binds
    # the port, so it cannot prove the server is accepting connections.
    # Poll an actual HTTP endpoint instead; any HTTP status (even a 401 in
    # accounts mode) means the listener is up.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(90):
        if server.poll() is not None:
            print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
            return False
        try:
            with opener.open(f"{base}/api/status", timeout=2) as response:
                response.read(1)
            return True
        except urllib.error.HTTPError:
            return True
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(1)
    print("The test server did not start.")
    print(log.read_text(encoding="utf-8", errors="replace")[-4000:])
    return False


def stop_server(server: subprocess.Popen[bytes]) -> None:
    if server.poll() is not None:
        return
    server.terminate()
    try:
        server.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server.kill()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _passed_count(output: str) -> int | None:
    summary = re.search(r"(?m)^\s*\d+\s+failed,\s*(\d+)\s+passed\s*$", output)
    if summary:
        return int(summary.group(1))

    unittest_summary = re.search(r"(?m)^Ran (\d+) tests?(?: in .+)?$", output)
    if unittest_summary and re.search(r"(?m)^OK(?:\s|$)", output):
        return int(unittest_summary.group(1))

    passes = sum(1 for line in output.splitlines() if line.startswith("PASS "))
    return passes or None


def _npm_command(args: list[str]) -> list[str] | None:
    npm = shutil.which("npm")
    if not npm:
        return None
    if npm.lower().endswith(".cmd"):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", npm, *args]
    return [npm, *args]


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
        (
            "account and public pages",
            [
                "-m",
                "pytest",
                "-v",
                "tests/test_admin.py",
                "tests/test_login.py",
                "tests/test_signup.py",
                "tests/test_reset.py",
                "tests/test_logout.py",
                "tests/test_landing.py",
            ],
            "accounts",
        ),
        (
            "settings, legal pages and SPA fallback",
            [
                "-m",
                "pytest",
                "-v",
                "tests/test_settings.py",
                "tests/test_legal.py",
                "tests/test_not_found.py",
            ],
            "local",
        ),
        ("AI services", ["tests/test_ai.py", BASE], "local"),
        (
            "Hindi and Urdu captions in Roman letters",
            ["tests/test_roman.py", BASE],
            "local",
        ),
        (
            "dashboard uploads and workflow pages",
            [
                "-m",
                "pytest",
                "-v",
                "tests/test_dashboard.py",
                "tests/test_inbox.py",
                "tests/test_studio.py",
                "tests/test_discover.py",
                "tests/test_campaigns.py",
                "tests/test_campaign_clips.py",
                "tests/test_campaign_providers.py",
                "tests/test_campaign_v2.py",
                "tests/test_transcript_edit.py",
            ],
            "local",
        ),
        (
            "connecting YouTube, Instagram and TikTok",
            ["tests/test_connect.py", BASE],
            "local",
        ),
        (
            "multiple publishing accounts",
            ["-m", "pytest", "-q", "tests/test_multi_accounts.py"],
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
        ("video job recovery", ["tests/test_job_recovery.py"], "local"),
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
        (
            "eval harness: metric arithmetic, dataset rules, kappa, --strict",
            ["tests/test_eval_metrics.py"],
            "local",
        ),
        (
            "audio events: YAMNet scores, hysteresis, determinism",
            ["tests/test_audio_events.py"],
            "local",
        ),
        (
            "contact sheets: rate clamp, real cells, -t before -i",
            ["tests/test_frames.py"],
            "local",
        ),
        (
            "scoring: fuse/normalize/rank exports, weights, equivalence, leaf package",
            ["tests/test_scoring.py"],
            "local",
        ),
        (
            "boundaries: 0.15 tolerance, MSR classification, audit JSON",
            ["tests/test_boundary.py"],
            "local",
        ),
        (
            "AI budgets: zero overrun, 0 = unlimited, degradation, per-purpose",
            ["tests/test_budget.py"],
            "local",
        ),
        (
            "review gate & quorum: two passes, coverage 0.9 floor, truth table",
            ["tests/test_review_gate.py"],
            "local",
        ),
        (
            "live stream router, HLS proxy SSRF, and rolling-buffer clip endpoints",
            ["tests/test_live_console.py"],
            "local",
        ),
        (
            "ponytail audit fixes: ownership scoping, lease reclaim, bounded caches",
            ["tests/test_audit_fixes.py"],
            "local",
        ),
        (
            "remote ASR GPU worker auth, language routing, and batch decoding",
            ["tests/test_asr_worker.py"],
            "local",
        ),
        (
            "AI circuit breaker resilience",
            ["tests/test_ai_resilience.py"],
            "local",
        ),
        (
            "AI telemetry attempts",
            ["-m", "pytest", "-q", "tests/test_ai_telemetry_attempts.py"],
            "local",
        ),
        (
            "library route ownership and clip data",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_library.py",
                "tests/test_creators.py",
                "tests/test_scheduler.py",
            ],
            "local",
        ),
        ("alerts configuration and delivery", ["tests/test_alerts.py"], "local"),
        ("disk/memory cache behavior", ["tests/test_cache.py"], "local"),
        (
            "environment variable parsing and config defaults",
            ["tests/test_config.py"],
            "local",
        ),
        (
            "request-scoped user context and bump counters",
            ["tests/test_ctx.py"],
            "local",
        ),
        (
            "speech-to-text model registry and download readiness",
            ["tests/test_fetch_model.py"],
            "local",
        ),
        (
            "yt-dlp retries and download pacing",
            ["-m", "pytest", "-q", "tests/test_media.py"],
            "local",
        ),
        ("server module exports and entrypoints", ["tests/test_launch.py"], "local"),
        (
            "HTTP request/response header and URL redaction",
            ["tests/test_logging_redaction.py"],
            "local",
        ),
        (
            "SMTP mailer preview, send, and background delivery",
            ["tests/test_mailer.py"],
            "local",
        ),
        (
            "in-app notification add, trim, read, and unread counts",
            ["tests/test_notices.py"],
            "local",
        ),
        (
            "motion-map, static-range, and overlap detection quality checks",
            ["tests/test_quality.py"],
            "local",
        ),
        ("user-facing error message sanitization", ["tests/test_safe.py"], "local"),
        (
            "job, creator, campaign, template, settings, AI, and autonomy schemas",
            ["tests/test_schemas.py"],
            "local",
        ),
        (
            "Twitch ad detection, HLS segment parsing, and ad relay",
            ["tests/test_skip_ad.py"],
            "local",
        ),
        (
            "template fonts, animations, layouts, caps, and built-in looks",
            ["tests/test_templates_unit.py"],
            "local",
        ),
        (
            "token usage metrics, aggregation, and daily summaries",
            ["tests/test_usage.py"],
            "local",
        ),
        (
            "compliance: licence gate, claims register, docs consistency",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_claims_register.py",
                "tests/test_compliance.py",
                "tests/test_docs_consistency.py",
                "tests/test_licence_gate.py",
            ],
            "local",
        ),
        (
            "reframe: shot cuts, tracking, speaker, camera, plan",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_reframe_shots.py",
                "tests/test_reframe_track.py",
                "tests/test_reframe_speaker.py",
                "tests/test_reframe_camera.py",
                "tests/test_reframe_plan.py",
            ],
            "local",
        ),
        (
            "speech: word contract, diarization, remote ASR",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_speech_model.py",
                "tests/test_transcribe_probs.py",
                "tests/test_remote_probs.py",
                "tests/test_speech_config.py",
                "tests/test_diarize.py",
                "tests/test_asr_remote.py",
                "tests/test_edit.py",
            ],
            "local",
        ),
        (
            "speech: ducking, diarization, mastering, tight edit",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_ducking.py",
                "tests/test_diarize.py",
                "tests/test_master.py",
                "tests/test_tight_edit.py",
            ],
            "local",
        ),
        (
            "presentation: aspects, styles, grouping, keywords, speakers",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_presentation_aspects.py",
                "tests/test_presentation_grouping.py",
                "tests/test_presentation_keywords.py",
                "tests/test_presentation_speakers.py",
                "tests/test_presentation_styles.py",
            ],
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

    # Same guard for the frontend: vitest (ui/vitest.config.ts) only discovers
    # ui/src/**/*.test.{ts,tsx}, so a test file anywhere else would never run.
    ui_root = ROOT / "ui"
    ui_test_files = (
        sorted(
            str(path.relative_to(ui_root)).replace("\\", "/")
            for path in ui_root.rglob("*")
            if path.is_file()
            and path.name.endswith((".test.ts", ".test.tsx"))
            and "node_modules" not in path.parts
            and "dist" not in path.parts
        )
        if ui_root.is_dir()
        else []
    )
    uncovered_ui = [path for path in ui_test_files if not path.startswith("src/")]
    if uncovered_ui:
        print("UI tests missing from the runner: " + ", ".join(uncovered_ui))
        return 1

    failed: list[str] = []
    phase_modes: dict[str, Phase] = {
        "local": {
            "label": "local mode (no sign-in)",
            "env": {
                "CLIPGRID_ACCOUNTS": "0",
                "CLIPGRID_VERIFY_EMAIL": "0",
                # Local mode shares one user across every test, so the per-user rate
                # limit would trip. The limiter stays on in accounts mode.
                "CLIPGRID_TEST_NO_THROTTLE": "1",
            },
        },
        "accounts": {
            "label": "accounts mode (sign-in + confirm email)",
            "env": {"CLIPGRID_ACCOUNTS": "1", "CLIPGRID_VERIFY_EMAIL": "1"},
        },
    }
    try:
        for phase in ("local", "accounts"):
            mode = phase_modes[phase]
            log = data / f"server-{phase}.log"
            # Each phase binds its own port: the previous phase's sockets
            # may not be released yet (see _pick_port).
            port = _pick_port(PORT)
            phase_base = f"http://127.0.0.1:{port}"
            env = _base_env(data, log, port) | mode["env"]
            cfg: Phase = {"label": mode["label"], "env": env}
            print(f"\n=== {cfg['label']} ===", flush=True)
            with log.open("w", encoding="utf-8") as out:
                server = start_server(cfg["env"], log, out)
            try:
                if not wait_ready(server, log, phase_base):
                    failed.append(f"server did not start ({phase})")
                    continue
                for name, args, test_phase in runs:
                    if test_phase != phase:
                        continue
                    print(f"\n=== {name} ===", flush=True)
                    # Substitute this phase's base URL for the template in
                    # `runs` (which holds the preferred-port BASE).
                    phase_args = [phase_base if arg == BASE else arg for arg in args]
                    r = subprocess.run(
                        [sys.executable, *phase_args],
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

        # Frontend unit tests (vitest). Skipped, like a missing fixture,
        # when Node or the installed ui dependencies are absent.
        if ui_test_files:
            test_script = False
            package_json = ui_root / "package.json"
            if package_json.is_file():
                try:
                    scripts = json.loads(package_json.read_text(encoding="utf-8")).get(
                        "scripts", {}
                    )
                    test_script = "test" in scripts
                except (OSError, ValueError):
                    test_script = False
            npm = (
                _npm_command(["--prefix", str(ui_root), "run", "test"])
                if test_script
                else None
            )
            print("\n=== frontend unit tests ===", flush=True)
            if npm is None:
                print("  Skipped (Node/npm not available)")
            elif not (ui_root / "node_modules").is_dir():
                print("  Skipped (ui dependencies not installed; run npm ci in ui/)")
            else:
                r = subprocess.run(
                    npm,
                    check=False,
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                for x in (r.stdout + r.stderr).splitlines():
                    if x.strip():
                        try:
                            print("  " + x)
                        except UnicodeEncodeError:
                            print("  " + x.encode("ascii", "replace").decode("ascii"))
                if r.returncode != 0:
                    failed.append("frontend unit tests")
    finally:
        shutil.rmtree(data, ignore_errors=True)
    print("\nFAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
