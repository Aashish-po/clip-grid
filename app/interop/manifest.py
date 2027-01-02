"""Media manifest and cut-window SRT helper for NLE export bundles .

Every export writes ``media_manifest.json`` beside the exported timeline so a
missing original media file is detected immediately rather than silently showing
"media offline" in Premiere or Resolve.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.interop import otio_doc
from app.interop.path_guard import resolve_within


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of *path* in bounded memory."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel_or_abs(path: Path, export_dir: Path) -> str:
    try:
        return Path(os.path.relpath(str(path), str(export_dir))).as_posix()
    except (OSError, ValueError):
        return str(path)


def manifest_item(
    path: Path | str, *, export_dir: Path, kind: str, allowed_root: Path | None = None
) -> dict[str, Any]:
    """Build one manifest item entry for ``media_manifest.json``.

    If *allowed_root* is given, resolve *path* inside it before inspecting.
    """
    p = Path(path)
    if allowed_root is not None:
        p = resolve_within(allowed_root, p)
    exists = p.is_file()
    return {
        "path": str(p) if p.exists() else str(p),  # noqa: RUF034
        "relative_path": _rel_or_abs(p, export_dir),
        "size": p.stat().st_size if exists else 0,
        "sha256": sha256_file(p) if exists else "",
        "kind": kind,
    }


def write_manifest(
    export_dir: Path,
    *,
    timeline_digest: str,
    items: Sequence[dict[str, Any]],
    filename: str = "media_manifest.json",
    allowed_root: Path | None = None,
) -> Path:
    """Write ``media_manifest.json`` atomically inside *export_dir*.

    Verifies containment inside *allowed_root* (when provided) and *export_dir*
    before creating directories or writing, then writes to a unique temporary
    file in ``dest.parent`` via ``NamedTemporaryFile`` with ``fsync`` and
    replaces *dest* atomically.
    """
    export_resolved = export_dir.resolve()
    root_resolved = (
        allowed_root.resolve() if allowed_root is not None else export_resolved
    )
    dest = resolve_within(root_resolved, export_dir / filename)
    if not dest.is_relative_to(root_resolved):
        raise ValueError("Refusing to write outside allowed root")
    if not dest.is_relative_to(export_resolved):
        raise ValueError("Refusing to write outside export directory")

    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "exported_at": datetime.now(UTC).isoformat(),
        "timeline_digest": str(timeline_digest),
        "items": list(items),
    }
    data = json.dumps(payload, indent=2) + "\n"

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
    return dest


def _srt_ts(seconds: float) -> str:
    ms_total = max(0, round(float(seconds) * 1000.0))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def cut_window_srt(
    words: Sequence[Mapping[str, Any]],
    cut_start: float,
    cut_end: float,
    *,
    per: int = 3,
) -> str:
    """Render cut-window SRT cues using the exact ``otio_doc.caption_cues`` timings.

    Handles are media-only; SRT timings are never shifted by handle padding.
    """
    cues = otio_doc.caption_cues(words, cut_start, cut_end, per=per)
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n{_srt_ts(cue['start'])} --> {_srt_ts(cue['end'])}\n{cue['text']}\n"
        )
    return "\n".join(blocks)
