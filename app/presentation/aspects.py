"""Aspect-ratio layout profiles and normalised-frame projection.

A leaf package: it imports no other ``app`` module (only stdlib + typing)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict


class AspectProfile(TypedDict):
    name: str
    w: int
    h: int
    caption_band: tuple[float, float]
    hook_y: float
    max_hook_w: float
    pip_w: float
    platform_bottom: float
    platform_right: float
    scale: float


PROFILES: dict[str, AspectProfile] = {
    "9:16": {
        "name": "9:16",
        "w": 1080,
        "h": 1920,
        "caption_band": (0.58, 0.86),
        "hook_y": 0.156,
        "max_hook_w": 0.833,
        "pip_w": 0.35,
        "platform_bottom": 0.14,
        "platform_right": 0.10,
        "scale": 1.0,
    },
    "4:5": {
        "name": "4:5",
        "w": 1080,
        "h": 1350,
        "caption_band": (0.60, 0.88),
        "hook_y": 0.14,
        "max_hook_w": 0.80,
        "pip_w": 0.38,
        "platform_bottom": 0.12,
        "platform_right": 0.08,
        "scale": 1350 / 1920,
    },
    "1:1": {
        "name": "1:1",
        "w": 1080,
        "h": 1080,
        "caption_band": (0.62, 0.90),
        "hook_y": 0.12,
        "max_hook_w": 0.78,
        "pip_w": 0.40,
        "platform_bottom": 0.10,
        "platform_right": 0.06,
        "scale": 1080 / 1920,
    },
    "16:9": {
        "name": "16:9",
        "w": 1920,
        "h": 1080,
        "caption_band": (0.66, 0.90),
        "hook_y": 0.10,
        "max_hook_w": 0.62,
        "pip_w": 0.26,
        "platform_bottom": 0.06,
        "platform_right": 0.04,
        "scale": 1080 / 1920,
    },
}


def profile_for(name: str | None) -> AspectProfile:
    """Unknown or missing aspect names fall back to the 9:16 profile."""
    if name is None:
        return PROFILES["9:16"]
    return PROFILES.get(name, PROFILES["9:16"])


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else min(value, hi)


def project(
    frame: Mapping[str, float],
    src_w: int,
    src_h: int,
    profile: AspectProfile,
    max_upscale: float = 2.0,
) -> tuple[int, int, int, int]:
    """Crop rectangle ``(x, y, cw, ch)`` for a normalised camera frame.

    ``frame`` carries normalised ``{cx, cy, zoom}``; dimensions are computed
    from the profile aspect ratio alone, never re-derived from pixels.
    """
    a = profile["w"] / profile["h"]
    base_w = min(src_w, src_h * a)
    base_h = base_w / a
    u1 = profile["h"] / base_h  # upscale factor at zoom 1
    zoom_max = _clamp(max_upscale / u1, 1.0, 1.4)
    z = _clamp(float(frame["zoom"]), 1.0, zoom_max)
    cw = round(base_w / z / 2) * 2
    ch = round(base_h / z / 2) * 2  # even dims for yuv420p
    if cw > src_w:
        cw = (src_w // 2) * 2
        ch = round(cw / a / 2) * 2
    if ch > src_h:
        ch = (src_h // 2) * 2
        cw = round(ch * a / 2) * 2  # preserve aspect within 1 px
    x = round(_clamp(frame["cx"] * src_w - cw / 2, 0, src_w - cw))
    y = round(_clamp(frame["cy"] * src_h - ch / 2, 0, src_h - ch))
    return x, y, cw, ch


def crop_filter(x: int, y: int, cw: int, ch: int, profile: AspectProfile) -> str:
    return (
        f"crop={cw}:{ch}:{x}:{y},"
        f"scale={profile['w']}:{profile['h']}:flags=lanczos,setsar=1"
    )
