"""Background update checker for ClipGrid, querying GitHub for the latest version."""

import logging
import re
import threading
import time
from typing import Any, TypedDict

import httpx

from . import config

logger = logging.getLogger(__name__)

REPO = (config.env("CLIPGRID_UPDATE_REPO") or "aashish-po/clip-grid").strip().strip("/")
BRANCH = (config.env("CLIPGRID_UPDATE_BRANCH") or "main").strip()
ON = config.env("CLIPGRID_UPDATE_CHECK", "1") != "0" and bool(
    re.fullmatch(r"[\w.\-]+/[\w.\-]+", REPO)
)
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


def current() -> str:
    """The commit this folder is on now, or "" when it was not installed with git (a downloaded zip, for example)."""
    g = config.ROOT / ".git"
    try:
        if g.is_file():  # a worktree or submodule: .git points somewhere else
            g = (
                config.ROOT / g.read_text(encoding="utf-8").split(":", 1)[1].strip()
            ).resolve()
        head = (g / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40}", head) else ""
        ref = head.split(":", 1)[1].strip()
        f = g / ref
        if f.is_file():
            return f.read_text(encoding="utf-8").strip()
        packed = g / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (OSError, IndexError):
        pass
    return ""


RUNNING = (
    current()
)  # the code in memory: what ClipGrid is actually running until it is restarted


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
            # the new files are already in the folder (git pull was run): only a restart is left
            "restart": on_disk == top,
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
