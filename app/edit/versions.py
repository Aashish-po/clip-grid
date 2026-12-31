"""Clip version listing helpers for edit workflows."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def list_versions(job_dir: str | Path | None, clip_id: str) -> list[dict[str, Any]]:
    """Return available version metadata for a clip inside a job directory.

    Args:
        job_dir: Job directory path, or None if unavailable.
        clip_id: Clip identifier to filter version files.

    Returns:
        A list of version records sorted by modified time and name.
    """
    if not job_dir or not clip_id:
        return []

    root = Path(job_dir)
    if not root.exists() or not root.is_dir():
        return []

    candidate_dirs = [root / "versions", root / "clips" / clip_id / "versions", root]
    records: list[dict[str, Any]] = []
    seen: set[Path] = set()

    for base in candidate_dirs:
        if not base.exists() or not base.is_dir():
            continue
        for path in base.iterdir():
            if not path.is_file() or path in seen:
                continue
            if clip_id not in path.stem:
                continue
            seen.add(path)
            stat = path.stat()
            records.append(
                {
                    "clip_id": clip_id,
                    "name": path.name,
                    "path": str(path),
                    "size": stat.st_size,
                    "modified": stat.st_mtime,
                }
            )

    records.sort(key=lambda item: (item["modified"], item["name"]))
    return records
