"""Caption style catalogue loader and validator (data, not code)."""

from __future__ import annotations

import copy
import json
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# Must stay a subset of templates.FONTS: a style cannot name a font we do not bundle.
FONTS: tuple[str, ...] = ("Poppins ExtraBold", "Poppins", "Anton", "Archivo Black")
HEX_RE = re.compile(r"^[0-9A-F]{6}$")
ID_RE = re.compile(r"^[a-z0-9-]{2,32}$")
ANIMATIONS = ("pop", "slide", "fade", "karaoke", "none")
POSITIONS = ("lower", "middle", "upper", "top")
MODES = ("word", "phrase", "sentence")
ANIM_ALIASES = {"box": "fill"}  # legacy look values map onto a catalogue animation

_DEFAULT_DIR = Path(__file__).resolve().parent / "styles"
_cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_lock = threading.Lock()


def _check_hex(doc: Mapping[str, Any], key: str) -> None:
    value = doc.get(key)
    if not isinstance(value, str) or not HEX_RE.match(value):
        raise ValueError(f"style {doc.get('id')!r}: {key} must be upper-case 6-hex")


def _check_int(doc: Mapping[str, Any], key: str, lo: int, hi: int) -> None:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ValueError(f"style {doc.get('id')!r}: {key} must be an int in {lo}..{hi}")


def _validate_style(doc: Mapping[str, Any]) -> None:
    sid = doc.get("id")
    if not isinstance(sid, str) or not ID_RE.match(sid):
        raise ValueError(f"style id {sid!r} must match {ID_RE.pattern}")
    if not isinstance(doc.get("label"), str) or not doc["label"]:
        raise ValueError(f"style {sid!r}: label is required")
    if doc.get("font") not in FONTS:
        raise ValueError(f"style {sid!r}: font must be one of {FONTS}")
    for key, lo, hi in (
        ("version", 1, 99),
        ("size_px", 24, 200),
        ("stroke_px", 0, 20),
        ("shadow_px", 0, 20),
        ("pop", 100, 130),
        ("group_max_words", 1, 6),
        ("group_max_chars", 6, 48),
    ):
        _check_int(doc, key, lo, hi)
    gap = doc.get("group_gap_s")
    if (
        isinstance(gap, bool)
        or not isinstance(gap, (int, float))
        or not 0.05 <= gap <= 2.0
    ):
        raise ValueError(f"style {sid!r}: group_gap_s must be in 0.05..2.0")
    if not isinstance(doc.get("upper"), bool):
        raise TypeError(f"style {sid!r}: upper must be a bool")
    for key in ("fill", "highlight", "keyword"):
        _check_hex(doc, key)
    if doc.get("animation") not in ANIMATIONS:
        raise ValueError(f"style {sid!r}: animation must be one of {ANIMATIONS}")
    if doc.get("position", "lower") not in POSITIONS:
        raise ValueError(f"style {sid!r}: position must be one of {POSITIONS}")
    if doc.get("mode", "phrase") not in MODES:
        raise ValueError(f"style {sid!r}: mode must be one of {MODES}")


def validate_document(doc: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if doc.get("schema_version") != 1:
        raise TypeError("catalogue schema_version must be 1")
    styles = doc.get("styles")
    if not isinstance(styles, list):
        raise TypeError("catalogue styles must be a list")
    seen: set[str] = set()
    for item in styles:
        if not isinstance(item, Mapping):
            raise TypeError("each style must be an object")
        _validate_style(item)
        if item["id"] in seen:
            raise ValueError(f"duplicate style id {item['id']!r}")
        seen.add(item["id"])
    return styles


def load(directory: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load and validate the style catalogue, returning id -> style dict."""
    root = Path(directory) if directory is not None else _DEFAULT_DIR
    path = root / "catalogue.json"
    mtime = path.stat().st_mtime
    key = str(path)
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] == mtime:
            return copy.deepcopy(cached[1])
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = validate_document(raw)
    table = {str(row["id"]): copy.deepcopy(dict(row)) for row in rows}
    with _lock:
        _cache[key] = (mtime, table)
    return copy.deepcopy(table)


def builtin_catalogue() -> dict[str, dict[str, Any]]:
    """The three shipped styles, in render.STYLES order of importance."""
    table = load()
    return {name: table[name] for name in ("bounce", "hype", "clean") if name in table}


def to_legacy(style: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a catalogue entry to the flat caption dict build_ass() expects."""
    return {
        "font": style["font"],
        "size": int(style["size_px"]),
        "base": str(style["fill"]),
        "active": str(style["highlight"]),
        "strong": str(style["keyword"]),
        "outline": int(style["stroke_px"]),
        "shadow": int(style.get("shadow_px", 0)),
        "pop": int(style["pop"]),
        "upper": bool(style["upper"]),
        "per": int(style["group_max_words"]),
        "mode": str(style.get("mode", "phrase")),
        "max_chars": int(style.get("group_max_chars", 18)),
        "gap_s": float(style.get("group_gap_s", 0.5)),
        "animation": str(style.get("animation", "pop")),
    }
