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
    """Resolve *target* and require it to stay within *root*."""
    resolved_root = Path(root).resolve()
    raw = Path(target)
    # Combine before resolving so an absolute `target` cannot escape `root`.
    candidate = raw if raw.is_absolute() else resolved_root / raw
    resolved_target = candidate.resolve(strict=False)
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError("Path escapes allowed root") from None
    return resolved_target
