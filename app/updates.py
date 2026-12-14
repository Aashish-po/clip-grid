"""Background update checker for ClipGrid, querying GitHub for the latest version."""

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, TypedDict

import httpx

from . import config

logger = logging.getLogger(__name__)

REPO = (config.env("CLIPGRID_UPDATE_REPO") or "aashish-po/clip-grid").strip()
BRANCH = (config.env("CLIPGRID_UPDATE_BRANCH") or "main").strip()


def _valid_target() -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", REPO)
        and REPO.split("/")[1] not in (".", "..")
        and not BRANCH.startswith("-")
        and ".." not in BRANCH
        and all(
            re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", part)
            and not part.endswith((".", ".lock"))
            for part in BRANCH.split("/")
        )
    )


ON = config.env("CLIPGRID_UPDATE_CHECK", "1") != "0" and _valid_target()
EVERY = 60
UA = {"User-Agent": "ClipGrid-update-check"}


class _State(TypedDict):
    checked: float
    result: dict[str, Any] | None
    seen: str
    notes: tuple[int, list[dict[str, str]]] | None


_state: _State = {"checked": 0.0, "result": None, "seen": "", "notes": None}
_lock = threading.Lock()
_started = False


def _git_dir() -> Path:
    g = config.ROOT / ".git"
    if g.is_file():
        g = config.ROOT / g.read_text(encoding="utf-8").split(":", 1)[1].strip()
    return g


def current() -> str:
    """The commit this folder is on now, or "" when it was not installed with git (a downloaded zip, for example)."""
    try:
        g = _git_dir()
        head = (g / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40}", head) else ""
        ref = head.split(":", 1)[1].strip()
        if (g / "commondir").is_file():
            g = g / (g / "commondir").read_text(encoding="utf-8").strip()
        f = g / ref
        if f.is_file():
            return f.read_text(encoding="utf-8").strip()
        packed = g / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (OSError, IndexError, ValueError):
        return ""
    return ""


RUNNING = current()
_install_lock = threading.Lock()


def installing() -> bool:
    return _install_lock.locked()


def version() -> dict[str, Any]:
    installed = current()
    try:
        head = (_git_dir() / "HEAD").read_text(encoding="utf-8").strip()
        branch = (
            head.removeprefix("ref: refs/heads/")
            if head.startswith("ref: refs/heads/")
            else "HEAD"
        )
    except (OSError, IndexError, ValueError):
        branch = BRANCH
    return {
        "commit": installed[:7] or "unknown",
        "branch": branch,
        "running_commit": RUNNING[:7] or "unknown",
        "installed_commit": installed[:7] or "unknown",
        "restart_required": bool(installed and RUNNING and installed != RUNNING)
        and not (_git_dir() / "clipgrid-update-pending").exists(),
    }


class UpdateError(RuntimeError):
    pass


def _run(step: str, *args: str, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            list(args),
            cwd=cwd or config.ROOT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120 if args[0] == "git" else 900,
            check=False,
        )
    except FileNotFoundError as exc:
        tool = "Git" if args[0] == "git" else "Node.js and npm" if cwd else "Python"
        raise UpdateError(f"{step} failed. Install {tool} and retry.") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(f"{step} timed out. Retry the update.") from exc
    if result.returncode:
        raise UpdateError(f"{step} failed. Check your setup and retry the update.")
    return result.stdout.strip()


def _build_ui() -> None:
    ui = config.ROOT / "ui"
    npm = "npm.cmd" if os.name == "nt" else "npm"
    install = "ci" if (ui / "package-lock.json").is_file() else "install"
    _run("Frontend dependency installation", npm, install, "--include=dev", cwd=ui)
    # Vite empties its output directory. Keep the working bundle until the build succeeds.
    with tempfile.TemporaryDirectory(dir=ui) as folder:
        output = Path(folder) / "bundle"
        _run(
            "Frontend build", npm, "run", "build", "--", "--outDir", str(output), cwd=ui
        )
        if not (output / "index.html").is_file():
            raise UpdateError(
                "Frontend build produced no index.html. Retry the update."
            )
        dist = ui / "dist"
        dist.mkdir(exist_ok=True)
        for item in output.iterdir():
            if item.is_dir():
                shutil.copytree(item, dist / item.name, dirs_exist_ok=True)
            elif item.name != "index.html":
                shutil.copy2(item, dist)
        (output / "index.html").replace(dist / "index.html")


def clear_bytecode() -> None:
    """Remove generated Python caches only inside the application package."""
    for path in (config.ROOT / "app").rglob("__pycache__/*.pyc"):
        try:
            path.resolve().relative_to((config.ROOT / "app").resolve())
            path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            raise UpdateError(
                "Could not clear the app cache. Check permissions and retry."
            ) from exc


def install() -> dict[str, Any]:
    if not _install_lock.acquire(blocking=False):
        raise UpdateError("An update is already running.")
    try:
        if not _valid_target():
            raise UpdateError("Invalid GitHub update repository or branch.")
        if not (config.ROOT / ".git").exists():
            raise UpdateError(
                "ZIP installations require a manual update. Use a Git clone for automatic updates."
            )
        branch = _run("Branch check", "git", "branch", "--show-current")
        if branch != BRANCH:
            raise UpdateError(
                f"Switch to the configured branch {BRANCH} before updating."
            )
        if _run(
            "Local changes check",
            "git",
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ):
            raise UpdateError(
                "Save or stash local changes, including untracked files, before updating."
            )
        before = _run("Installed commit check", "git", "rev-parse", "HEAD")
        _run(
            "GitHub fetch",
            "git",
            "fetch",
            "--no-tags",
            f"https://github.com/{REPO}.git",
            f"refs/heads/{BRANCH}",
        )
        target = _run("GitHub commit check", "git", "rev-parse", "FETCH_HEAD^{commit}")
        if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (before, target)):
            raise UpdateError("Could not verify the update commits.")
        # Keep the pre-update baseline across failed installs and process restarts.
        pending = _git_dir() / "clipgrid-update-pending"
        base = (
            pending.read_text(encoding="ascii").strip() if pending.exists() else before
        )
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            raise UpdateError(
                "Cannot verify the previous update. Check the installation manually."
            )
        if before != target:
            _run(
                "Fast-forward check (local commits or diverged history)",
                "git",
                "merge-base",
                "--is-ancestor",
                before,
                target,
            )
            if not pending.exists():
                pending.write_text(before, encoding="ascii")
            _run(
                "Fast-forward",
                "git",
                "merge",
                "--ff-only",
                "--no-overwrite-ignore",
                target,
            )
        after = _run("Updated commit check", "git", "rev-parse", "HEAD")
        if after != target:
            raise UpdateError(
                "Installed commit differs from the GitHub branch. Check local changes and retry."
            )
        changed = base != after
        if changed:
            files = _run(
                "Changed files check",
                "git",
                "diff",
                "--name-only",
                "--no-renames",
                "-z",
                base,
                after,
            ).split("\0")
            if "requirements.txt" in files:
                _run(
                    "Python dependency installation",
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "-r",
                    "requirements.txt",
                )
            if any(path.startswith("ui/") for path in files):
                _build_ui()
        pending.unlink(missing_ok=True)
        restart = bool(RUNNING and RUNNING != after)
        message = "Update installed." if changed else "Already up to date."
        if restart:
            message += " Restart ClipGrid to load the installed version."
        result = _state["result"]
        if result and _state["seen"] == after:
            _state["result"] = {**result, "restart": restart}
        return {
            "ok": True,
            "updated": changed,
            "restart_required": restart,
            "message": message,
        }
    except (OSError, UnicodeError, IndexError) as exc:
        raise UpdateError(
            "Could not access update files. Check disk space and permissions, then retry."
        ) from exc
    finally:
        _install_lock.release()


def fetch_latest() -> str:
    """Query GitHub for the latest commit ID on the target branch."""
    r = httpx.get(
        f"https://github.com/{REPO}.git/info/refs",
        params={"service": "git-upload-pack"},
        headers=UA,
        timeout=15,
    )
    if r.status_code != 200:
        return ""  # a private repository, or GitHub is having a moment
    m = re.search(
        rb"([0-9a-f]{40}) refs/heads/" + re.escape(BRANCH).encode() + rb"[\x00\n]",
        r.content,
    )
    return m.group(1).decode() if m else ""


def fetch_changelog(current_id: str) -> tuple[int, list[dict[str, str]]] | None:
    """Retrieve commit details comparing the local version against the remote."""
    r = httpx.get(
        f"https://api.github.com/repos/{REPO}/compare/{current_id}...{BRANCH}",
        timeout=20,
        headers={"Accept": "application/vnd.github+json", **UA},
    )
    if r.status_code != 200:
        return None
    d = r.json()
    notes = []
    for c in reversed(d.get("commits") or []):
        msg = str((c.get("commit") or {}).get("message") or "").strip().splitlines()
        notes.append(
            {
                "sha": str(c.get("sha") or "")[:7],
                "title": (msg[0] if msg else "")[:140],
                "date": str(
                    ((c.get("commit") or {}).get("committer") or {}).get("date") or ""
                )[:10],
            }
        )
    return int(d.get("ahead_by") or 0), notes[:20]


def check(force: bool = False) -> dict[str, Any] | None:
    """Look once. Returns what the dashboard should say, or None when this copy is up to date (or it cannot be told)."""
    if not ON:
        return None
    with _lock:
        now = time.time()
        if not force and now - _state["checked"] < EVERY:
            return _state["result"]
        _state["checked"] = now
        here, on_disk = RUNNING, current()
        try:
            top = fetch_latest() if here else ""
        except Exception:  # noqa: BLE001 - offline: what was known stays, and it is asked again in a minute
            return _state["result"]
        _state["result"] = None
        if not top or top == here:
            _state["seen"] = top
            return None
        if top != _state["seen"] or _state["notes"] is None:
            # A commit not seen before: ask what it brought, once.
            _state["seen"] = top
            try:
                _state["notes"] = fetch_changelog(here)
            except Exception:  # noqa: BLE001
                _state["notes"] = None
        got = _state["notes"]
        if got and got[0] == 0:
            _state["result"] = (
                None  # this copy has its own newer commits: nothing to fetch
            )
            return None
        _state["result"] = {
            "current": here[:7],
            "latest": top[:7],
            "behind": got[0] if got else None,
            "notes": got[1] if got else [],
            "url": f"https://github.com/{REPO}/commits/{BRANCH}",
            "restart": on_disk == top
            and not (_git_dir() / "clipgrid-update-pending").exists(),
        }
        return _state["result"]


def latest() -> dict[str, Any] | None:
    """For the pages: what the last look found. Never waits on GitHub."""
    return _state["result"] if ON else None


def start() -> None:
    """Look every minute, in the background, for as long as ClipGrid runs."""
    global _started
    if not ON or _started:
        return
    _started = True

    def loop() -> None:
        while True:
            try:
                check()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ignored exception at app/updates.py:165: %s", exc)
            time.sleep(EVERY)

    threading.Thread(target=loop, daemon=True).start()
