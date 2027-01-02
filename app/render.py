"""Turns a time range into a vertical clip: 9:16 layout, bouncy word captions, hook title, cover."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

from app import templates

from . import config, roman
from .media import NO_WINDOW, run
from .presentation import aspects

logger = logging.getLogger(__name__)

W, H = config.OUT_W, config.OUT_H
DEFAULT_OUT_FPS = 30

# ASS colours are &HBBGGRR. `size` is the ASS font size (line height); _Font turns it into real pixels.
STYLES: dict[str, dict[str, Any]] = {
    "bounce": {
        "label": "Bounce",
        "font": "Poppins ExtraBold",
        "size": 132,
        "base": "FFFFFF",
        "active": "00F0FF",
        "strong": "FFFFFF",
        "outline": 7,
        "pop": 112,
        "upper": True,
        "per": 3,
    },
    "hype": {
        "label": "Hype",
        "font": "Anton",
        "size": 152,
        "base": "FFFFFF",
        "active": "3C3CFF",
        "strong": "00D7FF",
        "outline": 7,
        "pop": 114,
        "upper": True,
        "per": 2,
    },
    "clean": {
        "label": "Clean",
        "font": "Poppins ExtraBold",
        "size": 100,
        "base": "FFFFFF",
        "active": "7BC317",
        "strong": "FFFFFF",
        "outline": 5,
        "pop": 106,
        "upper": False,
        "per": 4,
    },
}
HOOK: dict[str, Any] = {
    "font": "Poppins ExtraBold",
    "size": 96,
    "ink": "14100E",
    "box": "FFFFFF",
    "pad_x": 36,
    "pad_y": 22,
    "radius": 26,
    "max_w": 900,
}
FONT_FILES: dict[str, str] = {
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Anton": "Anton-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
}
CAP_MAX_W = 960  # captions never run wider than this, whatever is said


def _safe_variant_key(key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(key)).strip("_")
    return cleaned or "variant"


class _Font:
    """Measures text exactly as the renderer will draw it, so every word can be placed by hand: the highlighted
    word can grow without pushing its neighbours, and the heading box fits its text."""

    _cache: ClassVar[dict[str, _Font]] = {}

    def __init__(self, name: str) -> None:
        import struct

        path = (
            Path(__file__).resolve().parent
            / "fonts"
            / FONT_FILES.get(name, FONT_FILES["Poppins ExtraBold"])
        )
        d = path.read_bytes()
        tables: dict[bytes, int] = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i : 28 + 16 * i])
            tables[tag] = off
        self.upm: int = struct.unpack(
            ">H", d[tables[b"head"] + 18 : tables[b"head"] + 20]
        )[0]
        o = tables[b"OS/2"]
        self.asc: int
        self.desc: int
        self.asc, self.desc = struct.unpack(
            ">HH", d[o + 74 : o + 78]
        )  # what the renderer sizes the font by
        self.cap: int = struct.unpack(">h", d[o + 88 : o + 90])[0] or int(
            self.upm * 0.7
        )
        self.path = str(path)
        self._pil: dict[str, Any] = {}

    @classmethod
    def get(cls, name: str) -> _Font:
        if name not in cls._cache:
            cls._cache[name] = cls(name)
        return cls._cache[name]

    def em(self, size: float) -> float:
        return size * self.upm / (self.asc + self.desc)

    def width(self, text: str, size: float) -> float:
        """Pixels wide at this ASS size."""
        try:
            from PIL import ImageFont

            if "f" not in self._pil:
                self._pil["f"] = ImageFont.truetype(self.path, 200)
            return float(self._pil["f"].getlength(text)) * self.em(size) / 200.0
        except Exception:  # noqa: BLE001 - no measuring library: a fair estimate keeps clips rendering
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size: float) -> float:
        """How far below the anchor the middle of a capital letter sits when text is centred on a point."""
        return (
            ((self.asc - self.desc) / 2.0 - self.cap / 2.0)
            * size
            / (self.asc + self.desc)
        )


CAPTION_LEAD = (
    0.0  # measured: word stamps are within 0.15 s of the voice, so no shift is needed
)


QUALITIES = (360, 540, 720, 1080)
SLACK = 1.08


def needed_height(look: Mapping[str, Any] | None) -> int:
    if not isinstance(look, Mapping):
        return 720
    cap = look.get("cap") if isinstance(look.get("cap"), Mapping) else {}
    size = int(cap.get("size", 132)) if isinstance(cap, Mapping) else 132
    zoom = str(look.get("layout")) == "zoom"
    height = round(H * (size / 132.0) * (1.35 if zoom else 1.0) * SLACK)
    if height >= 1500:
        return 1080
    if height >= 1000:
        return 720
    if height >= 700:
        return 540
    return 360


def install_fonts() -> None:
    """Copy the bundled caption fonts next to the data, so captions look the same on every machine and server."""
    src = Path(__file__).resolve().parent / "fonts"
    config.FONTS_DIR.mkdir(parents=True, exist_ok=True)
    for f in src.glob("*.ttf"):
        dst = config.FONTS_DIR / f.name
        if not dst.exists():
            try:
                shutil.copyfile(f, dst)
            except OSError as exc:
                logger.warning("Failed to install font %s: %s", f.name, exc)


LAYOUTS: dict[str, str] = {
    "blur": "Full frame + blurred fill",
    "zoom": "Zoomed in + blurred fill",
    "crop": "Fill the screen (centre crop)",
    "left": "Fill the screen, keep the left side",
    "right": "Fill the screen, keep the right side",
    "fit": "Full frame on black",
    "split": "Split screen: left half on top, right half below (two people)",
    "gameplay": "Gameplay fills the screen, facecam in the corner",
}
_FILLS = (
    "crop",
    "left",
    "right",
    "gameplay",
)  # layouts where the picture covers the whole frame
# Caption height per platform, as a percent of the frame: higher up the frame clears the
# platform's bottom UI. One "bundle" render writes a clip for each of these.
PLATFORM_CAP_Y: dict[str, float] = {"tiktok": 68.0, "reels": 74.0, "shorts": 77.0}


def _ts(t: float) -> str:
    val = max(0.0, float(t))
    h, m = int(val // 3600), int(val % 3600 // 60)
    return f"{h}:{m:02d}:{val % 60:05.2f}"


def _clean(text: Any) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word: str) -> str:
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words: Sequence[Mapping[str, Any]], per: int) -> list[list[dict[str, Any]]]:
    step = max(1, int(per))
    grouped: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []

    for word in words:
        item = dict(word)
        word_text = str(item.get("w", ""))
        word_start = float(item.get("s", 0.0))
        if current and (
            len(current) >= step
            or sum(len(str(entry.get("w", ""))) for entry in current) + len(word_text)
            > config.CAPTION_GROUP_CHARS
            or word_start - float(current[-1].get("e", 0.0))
            > config.CAPTION_GROUP_GAP_S
            or str(current[-1].get("w", ""))[-1:] in ".?!"
        ):
            grouped.append(current)
            current = []
        current.append(item)

    if current:
        grouped.append(current)

    return grouped


def geometry(
    src_w: int,
    src_h: int,
    layout: str,
    out_w: int = config.OUT_W,
    out_h: int = config.OUT_H,
) -> tuple[str, int, int, int]:
    """Where the video sits in the frame, and where hook and captions go."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"Invalid source dimensions: {src_w}x{src_h}")
    chosen = layout
    if src_h >= src_w and chosen != "crop":
        chosen = (
            "crop"  # already vertical or square: nothing to gain from a blurred fill
        )
    if chosen not in LAYOUTS:
        chosen = "blur"
    if chosen in ("blur", "fit"):
        fg_h = min(out_h, round(out_w * src_h / src_w / 2.0) * 2)
    elif chosen == "zoom":
        fg_h = out_h if out_h <= out_w else min(out_h, round(out_h * 0.52 / 2.0) * 2)
    else:
        fg_h = out_h
    top = (out_h - fg_h) // 2
    if chosen in _FILLS:
        return chosen, fg_h, int(300 * out_h / 1920), int(1380 * out_h / 1920)
    if chosen == "split":
        return (
            chosen,
            fg_h,
            int(230 * out_h / 1920),
            out_h // 2,
        )  # captions sit on the line between the two people
    return (
        chosen,
        fg_h,
        max(int(230 * out_h / 1920), top - int(190 * out_h / 1920)),
        min(int(1640 * out_h / 1920), top + fg_h + int(180 * out_h / 1920)),
    )


_HEX6_RE = re.compile(r"^[0-9A-Fa-f]{6}$")


def _ass_hex6(value: Any, fallback: str) -> str:
    s = str(value or "").strip().lstrip("#")
    if s.lower().startswith("&h"):
        s = s[2:]
    return s.upper() if _HEX6_RE.match(s) else fallback


def _hook_events(
    hook: str,
    dur: float,
    y: float,
    look: Mapping[str, Any] | None = None,
    out_w: int = config.OUT_W,
    out_h: int = config.OUT_H,
) -> list[str]:
    """The heading: dark text in a white rounded box that fits it, on one line or two balanced ones."""
    del out_h
    if isinstance(look, Mapping) and not bool(look.get("show", True)):
        return []
    hk = look if isinstance(look, Mapping) else {}
    font_name = str(hk.get("font", HOOK["font"]))
    if font_name not in templates.FONTS:
        font_name = str(HOOK["font"])
    f = _Font.get(font_name)
    size: int = int(hk.get("size", HOOK["size"]))
    words = hook.split()
    if not words:
        return []
    lines = [" ".join(words)]
    max_w = float(HOOK["max_w"]) * (out_w / 1080.0)
    if (
        f.width(lines[0], size) > max_w and len(words) > 1
    ):  # two lines, split where they come out most even
        cut = min(
            range(1, len(words)),
            key=lambda i: max(
                f.width(" ".join(words[:i]), size), f.width(" ".join(words[i:]), size)
            ),
        )
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(ln, size) for ln in lines)
    if widest > max_w and widest > 0:
        size = max(40, int(size * max_w / widest))
        widest = max(f.width(ln, size) for ln in lines)
    line_h = f.em(size) * 1.16
    pad_x = float(HOOK["pad_x"])
    pad_y = float(HOOK["pad_y"])
    bw, bh = widest + 2.0 * pad_x, line_h * len(lines) + 2.0 * pad_y
    x0, y0 = (out_w - bw) / 2.0, y - bh / 2.0
    r = min(float(HOOK["radius"]), bh / 2.0)
    x1, y1 = x0 + bw, y0 + bh

    def fmt_pt(v: float) -> str:
        return f"{v:.0f}"

    box = (
        f"m {fmt_pt(x0 + r)} {fmt_pt(y0)} l {fmt_pt(x1 - r)} {fmt_pt(y0)} "
        f"b {fmt_pt(x1)} {fmt_pt(y0)} {fmt_pt(x1)} {fmt_pt(y0)} {fmt_pt(x1)} {fmt_pt(y0 + r)} "
        f"l {fmt_pt(x1)} {fmt_pt(y1 - r)} b {fmt_pt(x1)} {fmt_pt(y1)} {fmt_pt(x1)} {fmt_pt(y1)} {fmt_pt(x1 - r)} {fmt_pt(y1)} "
        f"l {fmt_pt(x0 + r)} {fmt_pt(y1)} b {fmt_pt(x0)} {fmt_pt(y1)} {fmt_pt(x0)} {fmt_pt(y1)} {fmt_pt(x0)} {fmt_pt(y1 - r)} "
        f"l {fmt_pt(x0)} {fmt_pt(y0 + r)} b {fmt_pt(x0)} {fmt_pt(y0)} {fmt_pt(x0)} {fmt_pt(y0)} {fmt_pt(x0 + r)} {fmt_pt(y0)}"
    )
    span = f"{_ts(0.0)},{_ts(dur)}"
    box_on = bool(hk.get("bg", True))
    box_col = _ass_hex6(hk.get("bgc", "FFFFFF"), "FFFFFF")
    ink_col = _ass_hex6(hk.get("color", HOOK["ink"]), str(HOOK["ink"]))
    ev: list[str] = []
    if box_on:
        ev.append(
            f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0)\\fad(160,0)\\c&H{box_col}&\\p1}}{box}{{\\p0}}"
        )
    for i, line in enumerate(lines):
        if bool(hk.get("upper", False)):
            line = line.upper()
        cy = y - line_h * (len(lines) - 1) / 2.0 + i * line_h - f.cap_shift(size)
        ev.append(
            f"Dialogue: 4,{span},Hook,,0,0,0,,{{\\an5\\pos({out_w // 2},{cy:.0f})\\fad(160,0)\\fs{size}\\c&H{ink_col}&}}{line}"
        )
    return ev


def build_ass(
    words: Sequence[Mapping[str, Any]],
    start: float,
    end: float,
    hook: str,
    style_name: str | Mapping[str, Any],
    highlight: Iterable[str],
    hook_y: float,
    cap_y: float,
    hook_look: Mapping[str, Any] | None = None,
    out_w: int = config.OUT_W,
    out_h: int = config.OUT_H,
) -> str:
    if isinstance(style_name, Mapping):
        cap = templates.clean_look({"cap": style_name}).get("cap", {})
    else:
        cap = templates.clean_look(
            {"layout": "blur", "cap": templates.for_legacy(style_name)["cap"]}
        ).get("cap", {})
    st = {
        "font": cap["font"],
        "size": cap["size"],
        "base": cap["color"],
        "active": cap["hi"],
        "strong": cap["key"],
        "outline": cap["outline"],
        "shadow": cap["shadow"],
        "pop": cap["pop"],
        "upper": cap["upper"],
        "per": cap["per"],
    }
    shifted_words = [
        {
            **w,
            "s": float(w["s"]) - CAPTION_LEAD,
            "e": float(w["e"]) - CAPTION_LEAD,
        }
        for w in words
    ]
    strong = {_key(h) for h in highlight if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {out_w}
PlayResY: {out_h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st["font"]},{st["size"]},&H00{st["base"]},&H00{st["base"]},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{st["outline"]},{st["shadow"]},5,0,0,0,1
Style: Hook,{HOOK["font"]},{HOOK["size"]},&H00{HOOK["ink"]},&H00{HOOK["ink"]},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = end - start
    ev = _hook_events(_clean(hook), dur, hook_y, hook_look, out_w, out_h)
    f = _Font.get(str(st["font"]))
    inside = [
        {**w, "w": _clean(w["w"])}
        for w in shifted_words
        if float(w["s"]) >= start - 0.05 and float(w["s"]) < end
    ]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: float(w["s"]))
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(float(w["s"]), min(float(w["e"]), float(inside[i + 1]["s"])))
    per = int(st["per"])
    groups = _groups(inside, per)
    base_size = int(st["size"])
    outline = float(st["outline"])
    pop_max = int(st["pop"])
    drawable_fn = getattr(roman, "drawable", None)
    max_cap_w = CAP_MAX_W * (out_w / 1080.0)
    for gi, g in enumerate(groups):
        g_start = max(0.0, float(g[0]["s"]) - start)
        next_start = float(groups[gi + 1][0]["s"]) if gi + 1 < len(groups) else end
        g_end = min(float(g[-1]["e"]) + 0.25, next_start) - start
        if g_end - g_start < 0.02:
            continue
        texts: list[str] = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", str(x["w"]))
            texts.append(t.upper() if st["upper"] else t)
        can_draw_roman = (
            all(drawable_fn(t) for t in texts) if callable(drawable_fn) else True
        )
        if not can_draw_roman:
            # A script the caption font cannot draw (Japanese, Thai, Chinese...): its words cannot be measured, so
            # they are not placed one by one. The line is drawn whole and centred, in a font the system has for it.
            line = " ".join(texts)
            fs = max(44, min(int(base_size * 0.7), int(1500 / max(1, len(line)) * 1.6)))
            ev.append(
                f"Dialogue: 1,{_ts(g_start)},{_ts(g_end)},Cap,,60,60,0,,{{\\an5\\pos({out_w // 2},{cap_y:.0f})\\q0\\fs{fs}}}{line}"
            )
            continue
        size = base_size
        gap = max(
            0.0,
            f.width("n n", size)
            - 2.0 * f.width("n", size)
            + (2.0 * outline + 6.0) * size / base_size,
        )  # a space, plus room for both outlines
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if (
            total > max_cap_w and total > 0
        ):  # a long phrase: shrink it to fit, never run off the frame
            size = max(36, int(size * max_cap_w / total))
            gap = max(
                0.0,
                f.width("n n", size)
                - 2.0 * f.width("n", size)
                + (2.0 * outline + 6.0) * size / base_size,
            )  # a space, plus room for both outlines
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy: float = cap_y - f.cap_shift(size)
        cursor_x: float = (out_w - total) / 2.0
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(
                104, min(pop_max, 100 + int(2200 / max(wd, 1.0)))
            )  # long words grow less, so they never touch their neighbours
            pos = f"\\an5\\pos({cursor_x + wd / 2.0:.0f},{cy:.0f})\\fs{size}"
            cursor_x = cursor_x + wd + gap
            a = max(g_start, float(w["s"]) - start)
            b = (float(g[i + 1]["s"]) - start) if i + 1 < len(g) else g_end
            base_col = st["strong"] if _key(str(w["w"])) in strong else st["base"]
            if a - g_start >= 0.02:  # waiting to be said
                ev.append(
                    f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,{{{pos}\\c&H{base_col}&}}{t}"
                )
            if b - a >= 0.02:  # being said: colour and a quick pop, in front
                ev.append(
                    f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                    f"\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,\\fscx{p - 5}\\fscy{p - 5})}}{t}"
                )
            if g_end - b >= 0.02:  # said
                ev.append(
                    f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,{{{pos}\\c&H{base_col}&\\fscx{p - 5}\\fscy{p - 5}"
                    f"\\t(0,90,\\fscx100\\fscy100)}}{t}"
                )
    return head + "\n".join(ev) + "\n"


PIP_W = 380  # how wide the facecam is in the 1080-wide frame
PIP_MARGIN = 26


def _speaker_center(src: Path, start: float, end: float) -> float:
    """Estimate the dominant speaker from lower-face motion in a bounded sample."""
    import cv2
    from cv2.data import haarcascades

    detector = cv2.CascadeClassifier(
        haarcascades + "haarcascade_frontalface_default.xml"
    )
    video = cv2.VideoCapture(str(src))
    centers = []
    try:
        for i in range(12):
            video.set(cv2.CAP_PROP_POS_MSEC, (start + (end - start) * i / 12) * 1000)
            ok, frame = video.read()
            if not ok or detector.empty():
                break
            ok, following = video.read()
            if not ok:
                break
            size = (480, max(1, round(480 * frame.shape[0] / frame.shape[1])))
            gray = cv2.cvtColor(cv2.resize(frame, size), cv2.COLOR_BGR2GRAY)
            diff = cv2.absdiff(
                gray, cv2.cvtColor(cv2.resize(following, size), cv2.COLOR_BGR2GRAY)
            )
            candidates = []
            for x, y, w, h in detector.detectMultiScale(gray, minNeighbors=5):
                mouth = diff[y + h * 2 // 3 : y + h, x + w // 4 : x + 3 * w // 4]
                candidates.append((float(mouth.mean()), (x + w / 2) / size[0]))
            if candidates:
                centers.append(max(candidates)[1])
    finally:
        video.release()
    return sorted(centers)[len(centers) // 2] if centers else 0.5


def _resolve_out_fps() -> int:
    raw = getattr(config, "OUT_FPS", DEFAULT_OUT_FPS)
    try:
        fps = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Invalid config.OUT_FPS=%r; falling back to %d", raw, DEFAULT_OUT_FPS
        )
        return DEFAULT_OUT_FPS
    if fps <= 0:
        logger.warning(
            "Non-positive config.OUT_FPS=%r; falling back to %d", raw, DEFAULT_OUT_FPS
        )
        return DEFAULT_OUT_FPS
    return fps


def _filter(
    layout: str,
    fg_h: int,
    facecam: Sequence[int | float] | None = None,
    out_w: int = config.OUT_W,
    out_h: int = config.OUT_H,
    speaker: float | None = None,
    out_fps: int = DEFAULT_OUT_FPS,
) -> str:
    if speaker is not None:
        return (
            f"[0:v]fps={out_fps},scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h}:'clip(iw*{speaker:.6f}-ow/2,0,iw-ow)':(ih-oh)/2,setsar=1[v0];"
        )
    if layout == "gameplay" and facecam:
        # The game fills the screen, and the webcam sits in the top corner of it, so a viewer sees
        # the play and the face at the same time.
        fx, fy, fw, fh = (int(v) for v in facecam)
        if fw > 8 and fh > 8:
            pip_h = max(2, round(PIP_W * fh / fw))
            return (
                f"[0:v]fps={out_fps},split=2[base][fc];"
                f"[base]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},setsar=1[b];"
                f"[fc]crop={fw}:{fh}:{fx}:{fy},scale={PIP_W}:{pip_h},setsar=1[p];"
                f"[b][p]overlay={out_w - PIP_W - PIP_MARGIN}:{PIP_MARGIN}[v0];"
            )
    fill = (
        f"[0:v]fps={out_fps},scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
        f"crop={out_w}:{out_h}"
    )
    if layout == "crop" or (layout == "gameplay" and not facecam):
        return fill + ",setsar=1[v0];"
    if layout == "left":
        return fill + ":0:0,setsar=1[v0];"
    if layout == "right":
        return fill + ":in_w-out_w:0,setsar=1[v0];"
    if layout == "fit":
        return (
            f"[0:v]fps={out_fps},scale={out_w}:{fg_h},"
            f"pad={out_w}:{out_h}:0:(oh-ih)/2:black,setsar=1[v0];"
        )
    if layout == "split":
        half = (
            f"scale={out_w}:{out_h // 2}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h // 2}"
        )
        return (
            f"[0:v]fps={out_fps},split=2[l][r];[l]crop=iw/2:ih:0:0,{half}[t];"
            f"[r]crop=iw/2:ih:iw/2:0,{half}[u];[t][u]vstack,setsar=1[v0];"
        )
    bg_w = max(16, round(out_w / 4.0))
    bg_h = max(16, round(out_h / 4.0))
    return (
        f"[0:v]fps={out_fps},split=2[a][b];"
        f"[a]scale={bg_w}:{bg_h}:force_original_aspect_ratio=increase,crop={bg_w}:{bg_h},boxblur=6:2,"
        f"scale={out_w}:{out_h},eq=brightness=-0.14:saturation=1.15[bg];"
        f"[b]scale={out_w}:{fg_h}:force_original_aspect_ratio=increase,crop={out_w}:{fg_h}[fg];"
        f"[bg][fg]overlay=0:(H-h)/2,setsar=1[v0];"
    )


def _hook_y(
    layout: str, hook_y: float, facecam: Sequence[int | float] | None = None
) -> float:
    """Where the heading goes. In the gameplay layout the webcam sits in the top corner, so a heading
    across the top would run under it: it goes just below the picture instead."""
    if layout == "gameplay" and facecam and len(facecam) == 4 and float(facecam[2]) > 8:
        return PIP_MARGIN + round(PIP_W * float(facecam[3]) / float(facecam[2])) + 32
    return hook_y


_encoder_ok: dict[str, bool | None] = {"qsv": None, "nvenc": None}
# A failed hardware encoder is skipped for the clips that follow, but only for a while: a transient error
# (driver reset, too many concurrent NVENC sessions) should not push every later clip onto CPU until restart.
ENCODER_RETRY_SECONDS = 60.0
ENCODER_MAX_RETRY_SECONDS = 300.0
_encoder_failures: dict[str, int] = {"qsv": 0, "nvenc": 0}
_encoder_retry_at: dict[str, float] = {}
RENDER_SECONDS = 600  # one clip's video encode; far beyond normal, so a frozen encoder is stopped, not waited on


def _encoder_ready(label: str) -> bool:
    """Whether this hardware encoder may be tried now, re-enabling it once its retry cooldown passes."""
    if _encoder_ok.get(label) is not False:
        return True
    retry_at = _encoder_retry_at.get(label)
    if retry_at is None or time.monotonic() < retry_at:
        return False
    _encoder_ok[label] = None
    return True


def _encoder_succeeded(label: str) -> None:
    _encoder_ok[label] = True
    _encoder_failures[label] = 0
    _encoder_retry_at.pop(label, None)


def _encoder_failed(label: str) -> None:
    """Skip a failed hardware encoder for a growing cooldown, while the current clip falls back to CPU."""
    _encoder_ok[label] = False
    failures = _encoder_failures.get(label, 0) + 1
    _encoder_failures[label] = failures
    delay = min(
        ENCODER_RETRY_SECONDS * (2 ** (failures - 1)), ENCODER_MAX_RETRY_SECONDS
    )
    _encoder_retry_at[label] = time.monotonic() + delay


def _render_in(
    work: Path,
    src: Path,
    out_dir: Path,
    name: str,
    start: float,
    end: float,
    layout: str,
    fg_h: int,
    ass: str,
    face: Sequence[int | float] | None = None,
    meta: Mapping[str, str] | None = None,
    out_w: int = config.OUT_W,
    out_h: int = config.OUT_H,
    speaker: float | None = None,
    variants: Mapping[str, str] | None = None,
    out_fps: int | None = None,
) -> dict[str, Any]:
    # variants: platform -> its own ass text. The picture is decoded and laid out once, then each
    # variant burns its captions and encodes from the same layout output.
    safe_variants = (
        {_safe_variant_key(p): t for p, t in variants.items()} if variants else None
    )
    asses = (
        {f"{name}_{p}": t for p, t in safe_variants.items()}
        if safe_variants
        else {name: ass}
    )
    for suffix, text in asses.items():
        (work / f"{suffix}.ass").write_text(text, encoding="utf-8")
    fonts_work = work / "f"
    fonts_work.mkdir(parents=True, exist_ok=True)
    for font_file in config.FONTS_DIR.glob("*.ttf"):
        try:
            shutil.copyfile(font_file, fonts_work / font_file.name)
        except OSError as exc:
            logger.warning("Failed to copy font %s: %s", font_file.name, exc)
    names = list(asses)
    fps = _resolve_out_fps() if out_fps is None else max(1, int(out_fps))
    if safe_variants:
        fc = _filter(layout, fg_h, face, out_w, out_h, speaker, out_fps=fps).rstrip(";")
        fc += f";[v0]split={len(names)}" + "".join(f"[s{i}]" for i in range(len(names)))
        for i, suffix in enumerate(names):
            fc += f";[s{i}]ass={suffix}.ass:fontsdir=f[o{i}]"
    else:
        fc = (
            _filter(layout, fg_h, face, out_w, out_h, speaker, out_fps=fps)
            + f"[v0]ass={name}.ass:fontsdir=f[v]"
        )
    base = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{start:.2f}",
        "-t",
        f"{end - start:.2f}",
        "-i",
        str(src),
        "-filter_complex",
        fc,
    ]

    def one_output(i: int, suffix: str, enc: list[str]) -> list[str]:
        out = [
            "-map",
            f"[o{i}]" if safe_variants else "[v]",
            "-map",
            "0:a:0",
            "-af",
            "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-ar",
            "48000",
        ]
        for k, v in (meta or {}).items():
            if v:
                out += ["-metadata", f"{k}={v}"]
        return out + ["-movflags", "+faststart", "-pix_fmt", *enc, f"{suffix}.mp4"]

    encoders: list[tuple[str, list[str]]] = []
    if _encoder_ready("nvenc"):
        encoders.append(
            (
                "nvenc",
                [
                    "yuv420p",
                    "-c:v",
                    "h264_nvenc",
                    "-preset",
                    "p4",
                    "-rc",
                    "vbr",
                    "-cq",
                    "23",
                    "-b:v",
                    "0",
                ],
            )
        )
    if _encoder_ready("qsv"):
        encoders.append(
            (
                "qsv",
                [
                    "nv12",
                    "-c:v",
                    "h264_qsv",
                    "-global_quality",
                    "23",
                    "-preset",
                    "fast",
                ],
            )
        )
    encoders.append(
        ("x264", ["yuv420p", "-c:v", "libx264", "-crf", "21", "-preset", "veryfast"])
    )
    err: str | None = None
    total = RENDER_SECONDS * len(names)
    deadline = time.monotonic() + total
    for label, enc in encoders:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("ffmpeg", total)
        began = time.monotonic()
        logger.info(
            "Clip encode started: clip=%s encoder=%s duration=%.2fs",
            name,
            label,
            end - start,
        )
        command = base + [
            arg for i, suffix in enumerate(names) for arg in one_output(i, suffix, enc)
        ]
        try:
            p = subprocess.run(
                command,
                cwd=work,
                capture_output=True,
                check=False,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=NO_WINDOW,
                timeout=min(remaining, total / 3) if label != "x264" else remaining,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Clip encode timed out: clip=%s encoder=%s elapsed=%.2fs",
                name,
                label,
                time.monotonic() - began,
            )
            if label in _encoder_ok:
                _encoder_failed(label)
            else:
                raise
            err = f"{label} encoder timed out"
            continue
        elapsed = time.monotonic() - began
        speed = (end - start) / elapsed if elapsed > 0 else 0.0
        logger.info(
            "Clip encode finished: clip=%s encoder=%s elapsed=%.2fs speed=%.2fx returncode=%s",
            name,
            label,
            elapsed,
            speed,
            p.returncode,
        )
        if p.returncode == 0:
            if label in _encoder_ok:
                _encoder_succeeded(label)
            break
        err = p.stderr[-1200:]
        logger.warning(
            "Clip encode failed: clip=%s encoder=%s returncode=%s",
            name,
            label,
            p.returncode,
        )
        if label in _encoder_ok:
            _encoder_failed(label)
    else:
        raise RuntimeError(f"Render failed: {err}")
    primary_mp4 = f"{names[0]}.mp4"
    cover_t = min(1.2, (end - start) / 2.0)
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{cover_t:.2f}",
            "-i",
            primary_mp4,
            "-frames:v",
            "1",
            "-q:v",
            "3",
            f"{name}.jpg",
        ],
        cwd=work,
    )

    def _move_if_exists(src_file: Path, dst_file: Path) -> None:
        if src_file.exists():
            shutil.move(str(src_file), str(dst_file))

    def _copy_if_exists(src_file: Path, dst_file: Path) -> None:
        if src_file.exists() and not dst_file.exists():
            shutil.copyfile(str(src_file), str(dst_file))

    _move_if_exists(work / f"{name}.jpg", out_dir / f"{name}.jpg")
    out: dict[str, Any] = {
        "file": f"{name}.mp4",
        "cover": f"{name}.jpg",
        "layout": layout,
    }
    if safe_variants:
        out["variants"] = {p: f"{name}_{p}.mp4" for p in safe_variants}
        for platform in safe_variants:
            suffix = f"{name}_{platform}"
            _move_if_exists(work / f"{suffix}.mp4", out_dir / f"{suffix}.mp4")
            _move_if_exists(work / f"{suffix}.ass", out_dir / f"{suffix}.ass")
        _copy_if_exists(out_dir / f"{names[0]}.mp4", out_dir / f"{name}.mp4")
        _copy_if_exists(out_dir / f"{names[0]}.ass", out_dir / f"{name}.ass")
    else:
        for ext in ("mp4", "ass"):
            _move_if_exists(work / f"{name}.{ext}", out_dir / f"{name}.{ext}")
    return out


def render_clip(
    src: Path,
    out_dir: Path,
    name: str,
    clip: Mapping[str, Any],
    words: Sequence[Mapping[str, Any]],
    src_w: int,
    src_h: int,
) -> dict[str, Any]:
    """Writes <name>.mp4, <name>.jpg and <name>.ass into out_dir. Returns file names."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start, end = float(clip["start"]), float(clip["end"])
    look = clip.get("look")

    # Handle aspect ratio - default to 9:16 (1080x1920)
    aspect_ratio = str(clip.get("aspectRatio", "9:16"))
    profile = aspects.profile_for(aspect_ratio)
    out_w, out_h = int(profile["w"]), int(profile["h"])

    if isinstance(look, Mapping):
        look = templates.clean_look(look)
        layout_override = str(look["layout"])
        clip_layout = layout_override or str(clip.get("layout", "blur"))
    else:
        look = None
        clip_layout = str(clip.get("layout", "blur"))
    layout, fg_h, hook_y, cap_y = geometry(src_w, src_h, clip_layout, out_w, out_h)
    if isinstance(look, Mapping):
        hook_y = round(out_h * float(look["hook"]["y"]) / 100.0)
        cap_y = round(out_h * float(look["cap"]["y"]) / 100.0)
    raw_face = clip.get("facecam")
    face: Sequence[int | float] | None = (
        raw_face
        if isinstance(raw_face, Sequence) and not isinstance(raw_face, (str, bytes))
        else None
    )
    if layout == "gameplay" and not (face and len(face) == 4):
        layout = "crop"  # no webcam found: the game fills the screen, which is still the right shape
    resolved_hook_y = _hook_y(layout, hook_y, face)
    speaker = (
        _speaker_center(src, start, end) if look and look["auto_reframe"] else None
    )
    caption_began = time.monotonic()

    def ass_for(cap: float) -> str:
        show_caps = (
            bool(look["cap"]["show"])
            if isinstance(look, Mapping)
            else bool(clip.get("captions", True))
        )
        hook_text = str(clip.get("hook", "")) if show_caps else ""
        words_arg = words if show_caps else ()
        style_arg: str | Mapping[str, Any] = (
            look["cap"]
            if isinstance(look, Mapping)
            else str(clip.get("style", "bounce"))
        )
        highlight_arg = (
            clip.get("highlight", ())
            if isinstance(clip.get("highlight"), Iterable)
            and not isinstance(clip.get("highlight"), (str, bytes))
            else ()
        )
        hook_look_arg = look.get("hook") if isinstance(look, Mapping) else None
        return build_ass(
            words_arg,
            start,
            end,
            hook_text,
            style_arg,
            highlight_arg,
            resolved_hook_y,
            cap,
            hook_look=hook_look_arg,
            out_w=out_w,
            out_h=out_h,
        )

    base_ass = ass_for(float(cap_y))
    bundle = bool(clip.get("bundle", False))
    variants = (
        {
            platform: ass_for(out_h * pct / 100.0)
            for platform, pct in PLATFORM_CAP_Y.items()
        }
        if bundle
        else None
    )
    meta = {
        "title": str(clip.get("title", name)),
        "comment": str(clip.get("comment", "")),
    }
    install_fonts()
    logger.info(
        "Built captions for clip=%s in %.3fs (bundle=%s)",
        name,
        time.monotonic() - caption_began,
        bundle,
    )
    with tempfile.TemporaryDirectory(prefix=f"clip_{name}_") as tmp:
        return _render_in(
            Path(tmp),
            src,
            out_dir,
            name,
            start,
            end,
            layout,
            fg_h,
            base_ass,
            face=face,
            meta=meta,
            out_w=out_w,
            out_h=out_h,
            speaker=speaker,
            variants=variants,
            out_fps=_resolve_out_fps(),
        )


def render_extended_clip(
    src: Path,
    out_dir: Path,
    name: str,
    *,
    start: float,
    end: float,
    layout: str = "blur",
    aspect_ratio: str = "9:16",
    face: Sequence[int | float] | None = None,
    src_w: int = 0,
    src_h: int = 0,
    speaker: float | None = None,
) -> Path:
    """Render an extended handle window without caption burn-in (DS-10).

    Runs inside a short temp directory under ``config.DATA_DIR / "tmp"`` before
    moving ``<name>.mp4`` into *out_dir*. Never touches existing base clip files.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_root = config.DATA_DIR / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    profile = aspects.profile_for(aspect_ratio)
    out_w, out_h = int(profile["w"]), int(profile["h"])
    out_fps = _resolve_out_fps()
    dur = max(0.1, float(end) - float(start))
    with tempfile.TemporaryDirectory(prefix="ext_", dir=str(tmp_root)) as tmp:
        work = Path(tmp)
        target = work / f"{name}.mp4"
        if src_w > 0 and src_h > 0:
            resolved_layout, fg_h, _hy, _cy = geometry(
                src_w, src_h, layout, out_w, out_h
            )
            if resolved_layout == "gameplay" and not (face and len(face) == 4):
                resolved_layout = "crop"
            graph = _filter(
                resolved_layout,
                fg_h,
                facecam=face,
                out_w=out_w,
                out_h=out_h,
                speaker=speaker,
                out_fps=out_fps,
            ).rstrip(";")
            # Strip trailing [v0] label for direct -filter_complex output mapping.
            if graph.endswith("[v0]"):
                graph = graph[:-4] + "[vout]"
                filter_args = [
                    "-filter_complex",
                    graph,
                    "-map",
                    "[vout]",
                    "-map",
                    "0:a?",
                ]
            else:
                filter_args = ["-vf", graph]
        else:
            filter_args = [
                "-vf",
                (
                    f"fps={out_fps},scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
                    f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
                ),
            ]
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, float(start)):.3f}",
            "-t",
            f"{dur:.3f}",
            "-i",
            str(src),
            *filter_args,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(config.BASE_CRF),
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(target),
        ]
        p = subprocess.run(
            cmd,
            cwd=work,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=RENDER_SECONDS,
        )
        if p.returncode != 0:
            raise RuntimeError(f"Extended render failed: {p.stderr[-800:]}")
        dest = out_dir / f"{name}.mp4"
        shutil.move(str(target), str(dest))
        return dest
