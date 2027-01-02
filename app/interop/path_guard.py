"""Path validation helpers to prevent traversal and log injection."""

from __future__ import annotations

import re
from pathlib import Path

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def validate_id(value: str, name: str = "id") -> str:
    """Ensure *value* is a safe single-path-segment identifier."""
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Invalid {name}")
    return value


def resolve_within(root: Path | str, target: Path | str) -> Path:
    """Resolve *target* and require it to be inside *root*."""
    root_path = Path(root).resolve()
    raw = Path(target)
    if raw.is_absolute():
        candidate = raw.resolve()
    else:
        candidate = (root_path / raw).resolve()
    try:
        candidate.relative_to(root_path)
    except ValueError:
        raise ValueError(f"Path escapes root: {root}") from None
    return candidate
