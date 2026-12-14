"""Put a Clipgrid icon on the desktop (and in the Start menu), so it opens like any app."""

import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from . import config

ICON = config.ROOT / "ui" / "brand" / "clipgrid.ico"

# Everything is handed to PowerShell through environment variables, so no folder name is ever read as a command.
_WINDOWS = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$made = @()
foreach ($folder in ([string]$env:PC_FOLDERS).Split('|')) {
  if (-not $folder) { $folder = [Environment]::GetFolderPath('Desktop'); $menu = [Environment]::GetFolderPath('Programs'); $list = @($folder, $menu) } else { $list = @($folder) }
  foreach ($f in $list) {
    $path = Join-Path $f 'Clipgrid.lnk'
    $link = $shell.CreateShortcut($path)
    $link.TargetPath = $env:PC_TARGET
    $link.Arguments = $env:PC_ARGS
    $link.WorkingDirectory = $env:PC_ROOT
    $link.IconLocation = $env:PC_ICON
    $link.Description = 'Clipgrid'
    $link.Save()
    $made += $path
  }
}
$made -join "`n"
"""


def _target() -> str:
    p = Path(sys.executable)
    quiet = p.with_name("pythonw.exe")  # no black window when the icon is clicked
    return str(quiet if quiet.is_file() else p)


def _arguments(port: int) -> list[str]:
    """What the icon runs. A data or models folder given only to this run (not written in .env or storage.json) is
    written into the icon, or it would open an empty Clipgrid with none of the videos or keys."""
    args = ["-m", "app.server", "--port", str(int(port)), "--open-browser"]
    try:
        written = (config.ROOT / ".env").read_text(encoding="utf-8")
    except OSError:
        written = ""
    configured = {}
    for line in written.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            configured[name.strip()] = value.strip().strip('"').strip("'")
    for name, flag in (("CLIPGRID_DATA", "--data"), ("CLIPGRID_MODELS", "--models")):
        value = os.environ.get(name, "")
        if value and value != configured.get(name):
            args += [flag, str(Path(value).resolve())]
    return args


def loopback() -> str:
    return "[::1]" if config.HOST in ("::", "::1") else "127.0.0.1"


def site_answering(port: int) -> bool:
    """Only reuse a healthy ClipGrid instance. Never follow redirects or proxies."""
    port_int = int(port)
    if port_int < 1 or port_int > 65535:
        raise ValueError(f"Invalid port: {port}")

    conn = HTTPConnection(loopback().strip("[]"), port_int, timeout=2)
    try:
        conn.request("GET", "/healthz")
        with conn.getresponse() as response:
            return response.status == 200 and response.getheader("X-ClipGrid") == "1"
    except (HTTPException, OSError):
        return False
    finally:
        conn.close()


def open_clipgrid_when_ready(port: int, url: str) -> bool:
    """Icon-click behaviour: open the app in the browser, starting nothing twice.

    Returns True when the app is already running (browser opened here, the
    caller must not start a second server). Otherwise returns False and a
    background thread opens the browser once this process starts serving.
    """
    if site_answering(port):
        webbrowser.open(url)
        return True

    def _wait_and_open() -> None:
        for _ in range(120):
            if site_answering(port):
                webbrowser.open(url)
                return
            time.sleep(0.5)

    threading.Thread(target=_wait_and_open, daemon=True).start()
    return False


def create(port: int, folder: str = "") -> list[str]:
    """Make the icon; returns where it was put. `folder` is only for testing."""
    parts = _arguments(port)
    args = subprocess.list2cmdline(parts)
    if os.name == "nt":
        env = {
            **os.environ,
            "PC_FOLDERS": folder,
            "PC_TARGET": _target(),
            "PC_ARGS": args,
            "PC_ROOT": str(config.ROOT),
            "PC_ICON": str(ICON if ICON.is_file() else _target()),
        }
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS],
            check=False,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if r.returncode != 0:
            raise RuntimeError("Windows didn't let Clipgrid make the icon.")
        made = [line.strip() for line in r.stdout.splitlines() if line.strip()]
        if not made:
            raise RuntimeError("Windows didn't return the new shortcut location.")
        return made
    import shlex

    if sys.platform == "darwin":
        run = f"cd {shlex.quote(str(config.ROOT))} && exec {shlex.quote(sys.executable)} {shlex.join(parts)}"
        out = Path(folder or Path.home() / "Desktop") / "Clipgrid.command"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"#!/bin/sh\n{run}\n", encoding="utf-8")
    else:
        out = (
            Path(folder or Path.home() / ".local/share/applications")
            / "clipgrid.desktop"
        )
        out.parent.mkdir(parents=True, exist_ok=True)

        # Desktop entries parse escapes twice and expand percent field codes.
        def quote_arg(value: str) -> str:
            for char in ("\\", '"', "`", "$"):
                value = value.replace(char, "\\" + char)
            return '"' + value.replace("\\", "\\\\").replace("%", "%%") + '"'

        run = " ".join(quote_arg(part) for part in [sys.executable, *parts])
        root = str(config.ROOT).replace("\\", "\\\\")
        if "\n" in run + root or "\r" in run + root:
            raise RuntimeError("Unsupported newline in shortcut path.")
        out.write_text(
            "[Desktop Entry]\nType=Application\nName=Clipgrid\n"
            f"Path={root}\nExec={run}\n"
            f"Icon={root}/ui/brand/favicon.svg\n"
            "Terminal=false\n",
            encoding="utf-8",
        )
    out.chmod(0o755)
    return [str(out)]
