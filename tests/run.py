"""Run the backend suite in isolated local and accounts modes.

    python tests/run.py

Starts ClipGrid on a spare port with an empty temporary data folder, runs the
backend tests in two phases, cleans up the folder, and optionally runs the
frontend unit tests (`npm run test` in `ui/`).
"""

from __future__ import annotations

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
# Replaced per phase with the actual bound URL (see `_pick_port`).
BASE = f"http://127.0.0.1:{PORT}"


class Phase(TypedDict):
    label: str
    env: dict[str, str]


TestEntry = tuple[str, list[str], str]


def _base_env(data: Path, port: int = PORT) -> dict[str, str]:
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
    """Return `preferred` if bindable within `wait` seconds, else an ephemeral port."""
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


def start_server(env: dict[str, str], out: IO[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "app.server"],
        cwd=ROOT,
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
    )


def wait_ready(server: subprocess.Popen[bytes], log: Path, base: str) -> bool:
    """Poll `/api/status` until the listener accepts connections or the process exits."""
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


def _print_lines(text: str, *, skip_pass_prefix: bool = False) -> None:
    for line in text.splitlines():
        if not line.strip():
            continue
        if skip_pass_prefix and line.startswith("PASS"):
            continue
        try:
            print("  " + line)
        except UnicodeEncodeError:
            print("  " + line.encode("ascii", "replace").decode("ascii"))


def _backend_runs() -> list[TestEntry]:
    return [
        # Core rendering, AI, and media contracts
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
        ("AI API protocol formats", ["tests/test_ai_protocols.py", BASE], "local"),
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
            "a day-long video in little memory",
            ["tests/test_longvideo.py", BASE],
            "local",
        ),
        # Accounts, permissions, and abuse
        (
            "permissions",
            ["tests/test_permissions.py", BASE, str(ROOT), sys.executable],
            "accounts",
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
        # Pages, workflows, and integrations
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
            "subtitle sidecar export (SRT/VTT)",
            ["tests/test_subtitles.py", BASE],
            "local",
        ),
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
        # Unit & contract suites
        ("roman transliteration unit tests", ["tests/test_roman_unit.py"], "local"),
        ("pipeline smoke test", ["tests/test_pipeline_smoke.py"], "local"),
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
        ("AI circuit breaker resilience", ["tests/test_ai_resilience.py"], "local"),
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
                "tests/test_edit_versions.py",
            ],
            "local",
        ),
        (
            "edit: timeline, operations, intents, dry run",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_edit_timeline.py",
                "tests/test_edit_operations.py",
                "tests/test_edit_intents.py",
                "tests/test_edit_dryrun.py",
            ],
            "local",
        ),
        (
            "public API: route inventory parity",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_inventory.py",
            ],
            "local",
        ),
        (
            "public API: scoped keys",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_keys.py",
            ],
            "local",
        ),
        (
            "public API: v1 auth and scope matrix",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_v1_auth.py",
            ],
            "local",
        ),
        (
            "public API: quotas and rate limits",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_quotas.py",
            ],
            "local",
        ),
        (
            "public API: idempotent job submission",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_idempotency.py",
            ],
            "local",
        ),
        (
            "public API: docs and deprecation headers",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_docs.py",
            ],
            "local",
        ),
        (
            "public API: usage endpoint",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_usage.py",
            ],
            "local",
        ),
        (
            "public API: contract fixtures",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_contract.py",
            ],
            "local",
        ),
        (
            "public API: signed webhooks",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_api_webhooks.py",
            ],
            "local",
        ),
        (
            "MCP: credit state machine",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_mcp_credits.py",
            ],
            "local",
        ),
        (
            "MCP: tool registry conformance",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_mcp_tools.py",
            ],
            "local",
        ),
        (
            "MCP: session conformance and negative paths",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_mcp_conformance.py",
            ],
            "local",
        ),
        (
            "publish: X and LinkedIn adapters and contract",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_publish_x_linkedin.py",
            ],
            "local",
        ),
        (
            "interop: OTIO document and NLE exporters contract",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_interop_otio.py",
                "tests/test_interop_export.py",
            ],
            "local",
        ),
        (
            "ingestion adapters: 8 sources contract, SSRF, caps",
            ["-m", "pytest", "-q", "tests/test_ingest_sources.py"],
            "local",
        ),
        (
            "interop: subtitle sidecar parity",
            [
                "-m",
                "pytest",
                "-q",
                "tests/test_subtitles.py",
            ],
            "local",
        ),
    ]


def _check_coverage(runs: list[TestEntry], ui_root: Path) -> list[str]:
    listed = {
        arg.replace("\\", "/")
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
        return []

    if not ui_root.is_dir():
        return []
    ui_tests = sorted(
        str(path.relative_to(ui_root)).replace("\\", "/")
        for path in ui_root.rglob("*")
        if path.is_file()
        and path.name.endswith((".test.ts", ".test.tsx"))
        and "node_modules" not in path.parts
        and "dist" not in path.parts
    )
    uncovered = [path for path in ui_tests if not path.startswith("src/")]
    if uncovered:
        print("UI tests missing from the runner: " + ", ".join(uncovered))
        return []
    return ui_tests


def _run_phase(
    phase: str,
    mode: Phase,
    runs: list[TestEntry],
    data: Path,
    failed: list[str],
) -> None:
    log = data / f"server-{phase}.log"
    port = _pick_port(PORT)
    phase_base = f"http://127.0.0.1:{port}"
    env = {**_base_env(data, port), **mode["env"]}
    print(f"\n=== {mode['label']} ===", flush=True)

    with log.open("w", encoding="utf-8") as out:
        server = start_server(env, out)
    try:
        if not wait_ready(server, log, phase_base):
            failed.append(f"server did not start ({phase})")
            return

        for name, args, test_phase in runs:
            if test_phase != phase:
                continue
            print(f"\n=== {name} ===", flush=True)
            phase_args = [phase_base if arg == BASE else arg for arg in args]
            proc = subprocess.run(
                [sys.executable, *phase_args],
                check=False,
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            output = proc.stdout + proc.stderr
            _print_lines(output, skip_pass_prefix=True)

            passed = _passed_count(output)
            if passed is not None:
                print(f"  {passed} checks passed")
            elif proc.returncode == 0:
                print("  Test script passed")

            if proc.returncode == 2:
                print("  Skipped (fixture missing)")
            elif proc.returncode != 0 or any(
                line.startswith("FAIL") for line in output.splitlines()
            ):
                failed.append(name)
                if server.poll() is not None:
                    print(f"  [server exited with code {server.returncode}]")
                    print(log.read_text(encoding="utf-8", errors="replace")[-3000:])
                    break
    finally:
        stop_server(server)


def _run_frontend_tests(ui_root: Path, failed: list[str]) -> None:
    package_json = ui_root / "package.json"
    has_test_script = False
    if package_json.is_file():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8")).get(
                "scripts", {}
            )
            has_test_script = "test" in scripts
        except (OSError, ValueError):
            has_test_script = False

    npm = (
        _npm_command(["--prefix", str(ui_root), "run", "test"])
        if has_test_script
        else None
    )
    print("\n=== frontend unit tests ===", flush=True)
    if npm is None:
        print("  Skipped (Node/npm not available)")
        return
    if not (ui_root / "node_modules").is_dir():
        print("  Skipped (ui dependencies not installed; run npm ci in ui/)")
        return

    proc = subprocess.run(
        npm,
        check=False,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    _print_lines(proc.stdout + proc.stderr)
    if proc.returncode != 0:
        failed.append("frontend unit tests")


def main() -> int:
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")

    runs = _backend_runs()
    ui_root = ROOT / "ui"
    ui_tests = _check_coverage(runs, ui_root)
    if (
        not ui_tests
        and ui_root.is_dir()
        and any(
            p.name.endswith((".test.ts", ".test.tsx"))
            for p in ui_root.rglob("*")
            if p.is_file() and "node_modules" not in p.parts and "dist" not in p.parts
        )
    ):
        return 1

    # Fail early if any backend test_*.py is missing from `_backend_runs()`.
    listed = {
        arg.replace("\\", "/")
        for _name, args, _phase in runs
        for arg in args
        if arg.replace("\\", "/").startswith("tests/test_")
        and arg.replace("\\", "/").endswith(".py")
    }
    if any(
        str(path.relative_to(ROOT)).replace("\\", "/") not in listed
        for path in (ROOT / "tests").glob("test_*.py")
    ):
        return 1

    phases: dict[str, Phase] = {
        "local": {
            "label": "local mode (no sign-in)",
            "env": {
                "CLIPGRID_ACCOUNTS": "0",
                "CLIPGRID_VERIFY_EMAIL": "0",
                "CLIPGRID_TEST_NO_THROTTLE": "1",
            },
        },
        "accounts": {
            "label": "accounts mode (sign-in + confirm email)",
            "env": {"CLIPGRID_ACCOUNTS": "1", "CLIPGRID_VERIFY_EMAIL": "1"},
        },
    }

    data = Path(tempfile.mkdtemp(prefix="clipgrid-test-"))
    failed: list[str] = []
    try:
        for phase, mode in phases.items():
            _run_phase(phase, mode, runs, data, failed)
        if ui_tests:
            _run_frontend_tests(ui_root, failed)
    finally:
        shutil.rmtree(data, ignore_errors=True)

    print("\nFAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
