"""Templates: named, reusable looks for clips.

Import graph - do not hoist:
    render -> templates (FONTS, clean_look, legacy) at module scope
    templates -> render (needed_height, font metrics) inside functions only
"""

from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import config, ctx

FONTS: dict[str, str] = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Poppins": "Poppins-ExtraBold.ttf",
    "Anton": "Anton-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
}
ANIMS: tuple[str, ...] = ("pop", "box", "fill", "none")
# Nominal sizes the UI scales font metrics from: captions render at 100
# (render.BUILTIN "Clean"), hooks at 96 (render.HOOK).
CAPTION_EM = 100
HOOK_EM = 96
LAYOUTS: dict[str, str] = {
    "blur": "Full frame with a soft background",
    "zoom": "Closer shot with a soft background",
    "crop": "Fill the screen",
    "left": "Keep the left side",
    "right": "Keep the right side",
    "fit": "Full frame on black",
    "split": "Two people, split top and bottom",
    "gameplay": "Gameplay with a facecam",
}
MAX_OWN = 30
DEFAULT_ID = "bounce"


def _num(v: Any, lo: int, hi: int, d: int) -> int:
    if isinstance(v, bool):
        return d
    try:
        n = round(float(v))
    except (TypeError, ValueError, OverflowError):
        return d
    return max(lo, min(hi, n))


def _pct(v: Any, d: int) -> int:
    return _num(v, 0, 100, d)


def _hex(v: Any, d: str) -> str:
    s = str(v).strip().upper().lstrip("#")
    if re.fullmatch(r"[0-9A-F]{6}", s):
        return s
    return d


def _bool(v: Any, d: bool) -> bool:
    return v if isinstance(v, bool) else d


def _platform_y(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    return {p: _pct(raw[p], 72) for p in ("tiktok", "reels", "shorts") if p in raw}


def _cap(raw: Mapping[str, Any]) -> dict[str, Any]:
    font = str(raw.get("font", "Poppins ExtraBold"))
    if font not in FONTS:
        font = "Poppins ExtraBold"
    anim = str(raw.get("anim", "pop"))
    if anim not in ANIMS:
        anim = "pop"
    return {
        "show": _bool(raw.get("show"), True),
        "anim": anim,
        "font": font,
        "color": _hex(raw.get("color"), "FFFFFF"),
        "hi": _hex(raw.get("hi"), "00F0FF"),
        "key": _hex(raw.get("key"), "FFFFFF"),
        "outline": _num(raw.get("outline"), 0, 20, 7),
        "shadow": _num(raw.get("shadow"), 0, 20, 0),
        "size": _num(raw.get("size"), 44, 200, 132),
        "per": _num(raw.get("per"), 1, 6, 3),
        "upper": _bool(raw.get("upper"), True),
        "pop": _num(raw.get("pop"), 100, 130, 112),
        "y": _pct(raw.get("y"), 72),
        "platform_y": _platform_y(raw.get("platform_y")),
        "bg": _bool(raw.get("bg"), False),
        "bgc": _hex(raw.get("bgc"), "000000"),
    }


def _hook(raw: Mapping[str, Any]) -> dict[str, Any]:
    font = str(raw.get("font", "Poppins ExtraBold"))
    if font not in FONTS:
        font = "Poppins ExtraBold"
    return {
        "show": _bool(raw.get("show"), True),
        "y": _pct(raw.get("y"), 16),
        "font": font,
        "color": _hex(raw.get("color"), "14100E"),
        "bg": _bool(raw.get("bg"), True),
        "bgc": _hex(raw.get("bgc"), "FFFFFF"),
        "outline": _num(raw.get("outline"), 0, 20, 0),
        "size": _num(raw.get("size"), 40, 180, 96),
        "upper": _bool(raw.get("upper"), False),
    }


def _box(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, Mapping):
        return None
    return {
        "x": _pct(raw.get("x"), 70),
        "y": _pct(raw.get("y"), 5),
        "w": _pct(raw.get("w"), 25),
        "h": _pct(raw.get("h"), 18),
    }


def _src(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, Mapping):
        return None
    return {
        "x": _pct(raw.get("x"), 0),
        "y": _pct(raw.get("y"), 0),
        "w": _pct(raw.get("w"), 100),
        "h": _pct(raw.get("h"), 100),
    }


DEFAULT_LOOK: dict[str, Any] = {
    "auto_reframe": False,
    "brand_overlay": "",
    "cap": _cap({}),
    "hook": _hook({}),
    "cam": None,
    "cam_style": {"r": 12, "bw": 0, "bc": "FFFFFF"},
    "cam_src": None,
    "game_src": None,
    "layout": "blur",
}

BUILTIN: list[dict[str, Any]] = [
    {"id": "bounce", "name": "Bounce", "look": copy.deepcopy(DEFAULT_LOOK)},
    {
        "id": "hype",
        "name": "Hype",
        "look": {
            **copy.deepcopy(DEFAULT_LOOK),
            "cap": _cap(
                {
                    "font": "Anton",
                    "size": 152,
                    "per": 2,
                    "hi": "3C3CFF",
                    "key": "00D7FF",
                }
            ),
            "layout": "zoom",
        },
    },
    {
        "id": "clean",
        "name": "Clean",
        "look": {
            **copy.deepcopy(DEFAULT_LOOK),
            "cap": _cap(
                {"size": 100, "per": 4, "hi": "7BC317", "upper": False, "outline": 5}
            ),
        },
    },
]


def clean_look(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return copy.deepcopy(DEFAULT_LOOK)
    cap = raw.get("cap")
    hook = raw.get("hook")
    layout = str(raw.get("layout", "blur"))
    if layout not in LAYOUTS:
        layout = "blur"
    cam_style = raw.get("cam_style")
    cs = cam_style if isinstance(cam_style, Mapping) else {}
    return {
        "auto_reframe": _bool(raw.get("auto_reframe"), False),
        "brand_overlay": str(raw.get("brand_overlay") or "").strip()[:40],
        "cap": _cap(cap if isinstance(cap, Mapping) else {}),
        "hook": _hook(hook if isinstance(hook, Mapping) else {}),
        "cam": _box(raw.get("cam")),
        "cam_style": {
            "r": _num(cs.get("r"), 0, 50, 12),
            "bw": _num(cs.get("bw"), 0, 20, 0),
            "bc": _hex(cs.get("bc"), "FFFFFF"),
        },
        "cam_src": _src(raw.get("cam_src")),
        "game_src": _src(raw.get("game_src")),
        "layout": layout,
    }


_lock = threading.RLock()
_cache: dict[str, dict[str, Any]] = {}


def _path(uid: str) -> Path:
    d = config.user_dir(uid)
    d.mkdir(parents=True, exist_ok=True)
    return d / "templates.json"


def _read(uid: str) -> dict[str, Any]:
    with _lock:
        if uid in _cache:
            return copy.deepcopy(_cache[uid])
        loaded: dict[str, Any] = {}
        try:
            got = json.loads(_path(uid).read_text(encoding="utf-8"))
            if isinstance(got, dict):
                loaded = got
        except (OSError, ValueError):
            pass
        data = {"own": [], "default": DEFAULT_ID}
        data = {**data, **loaded}
        data["own"] = [item for item in data.get("own", []) if isinstance(item, dict)]
        data["default"] = str(data.get("default") or DEFAULT_ID)
        _cache[uid] = copy.deepcopy(data)
        return copy.deepcopy(data)


def _write(uid: str, data: dict[str, Any]) -> None:
    with _lock:
        d = config.user_dir(uid)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "templates.json.tmp"
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(d / "templates.json")
        _cache[uid] = copy.deepcopy(data)
    ctx.bump(uid)


def all_templates() -> dict[str, Any]:
    uid = ctx.uid()
    data = _read(uid)
    own = [copy.deepcopy(item) for item in data["own"]]
    rows = copy.deepcopy(BUILTIN) + own
    default = data["default"]
    if not any(row["id"] == default for row in rows):
        default = DEFAULT_ID
    for row in rows:
        row["look"] = clean_look(row.get("look"))

    em: dict[str, float] = {}
    hk: dict[str, float] = {}
    try:
        from . import render

        for name in FONTS:
            font = render._Font.get(name)
            em[name] = font.em(CAPTION_EM) / 100.0
            hk[name] = font.em(HOOK_EM) / 100.0
    except (OSError, AttributeError):
        em = {name: 1.0 for name in FONTS}
        hk = {name: 1.0 for name in FONTS}
    hq = False
    try:
        hq = bool(config.HQ_SOURCE)
    except AttributeError:
        pass
    return {
        "templates": rows,
        "default": default,
        "fonts": FONTS,
        "em": em,
        "hk": hk,
        "anims": list(ANIMS),
        "layouts": LAYOUTS,
        "hq": hq,
    }


def get(tid: str) -> dict[str, Any] | None:
    data = _read(ctx.uid())
    builtin_rows: list[dict[str, Any]] = copy.deepcopy(BUILTIN)
    own_rows: list[dict[str, Any]] = data["own"]
    for row in [*builtin_rows, *own_rows]:
        if row.get("id") == tid:
            row["look"] = clean_look(row.get("look"))
            return row
    return None


def pick(tid: str | None = None) -> dict[str, Any]:
    if tid:
        found = get(tid)
        if found:
            return copy.deepcopy(found["look"])
    data = _read(ctx.uid())
    found = get(data["default"])
    return copy.deepcopy(found["look"] if found else DEFAULT_LOOK)


def add(name: str, look: Any) -> dict[str, Any]:
    uid = ctx.uid()
    data = _read(uid)
    own = data["own"]
    if len(own) >= MAX_OWN:
        raise ValueError("You already have 30 styles.")
    clean_name = str(name or "").strip()[:40]
    if not clean_name:
        raise ValueError("Give the style a name.")
    tid = uuid.uuid4().hex[:12]
    row = {"id": tid, "name": clean_name, "look": clean_look(look)}
    data["own"] = [*own, row]
    _write(uid, data)
    return row


def edit(tid: str, name: str, look: Any) -> dict[str, Any]:
    uid = ctx.uid()
    data = _read(uid)
    own_rows: list[dict[str, Any]] = data["own"]
    for index, row in enumerate(own_rows):
        if row.get("id") == tid:
            clean_name = str(name or row.get("name", "")).strip()[:40]
            if not clean_name:
                raise ValueError("Give the style a name.")
            row = {"id": tid, "name": clean_name, "look": clean_look(look)}
            data["own"][index] = row
            _write(uid, data)
            return row
    raise KeyError(tid)


def drop(tid: str) -> None:
    uid = ctx.uid()
    data = _read(uid)
    if tid not in {row["id"] for row in data["own"]}:
        raise KeyError(tid)
    data["own"] = [row for row in data["own"] if row.get("id") != tid]
    if data["default"] == tid:
        data["default"] = DEFAULT_ID
    _write(uid, data)


def set_default(tid: str) -> dict[str, Any]:
    uid = ctx.uid()
    data = _read(uid)
    if get(tid) is None:
        raise KeyError(tid)
    data["default"] = tid
    _write(uid, data)
    return all_templates()


def for_legacy(
    style: str = "bounce", layout: str = "blur", hook: str = ""
) -> dict[str, Any]:
    """Map a legacy flat (style, layout) pair onto a full look.

    Built-in styles are resolved from BUILTIN directly so this works without a
    signed-in user context (the renderer calls it while building ASS, where no
    user is bound). Custom own templates cannot override a built-in id, so this
    is complete for legacy clips.
    """
    look = copy.deepcopy(DEFAULT_LOOK)
    builtin_ids = {row["id"] for row in BUILTIN}
    if style in builtin_ids:
        found = next((row for row in BUILTIN if row["id"] == style), None)
        if found:
            look = copy.deepcopy(found["look"])
    look["layout"] = layout if layout in LAYOUTS else "blur"
    return clean_look(look)
