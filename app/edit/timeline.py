"""The immutable editing document. Everything else is a function of this.

A Timeline is a frozen pydantic model: seven typed layers, `extra="forbid"`
everywhere, unique layer IDs. The only way to change one is `evolve()`, which
re-validates the whole document (model_copy skips validation — that is how a
frozen model silently accepts an out-of-range field).
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

LayerId = Annotated[
    str, StringConstraints(pattern=r"^(cut|cam|cap|txt|ovl|aud|fx)_[0-9a-f]{8}$")
]
Percent = Annotated[
    float, Field(ge=0, le=100)
]  # fraction of frame, same units as templates.py
Seconds = Annotated[
    float, Field(ge=0, le=10_800)
]  # 3 h ceiling; clip-level checks live in operations
Aspect = Literal["9:16", "1:1", "4:5", "16:9"]


class Base(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CutLayer(Base):
    id: LayerId
    start: Seconds
    end: Seconds
    keep: list[tuple[Seconds, Seconds]] = []


class CameraLayer(Base):
    id: LayerId
    mode: Literal["static", "plan"] = "static"
    plan_key: str | None = None
    zoom: float = Field(default=1.0, ge=0.5, le=4.0)


class CaptionsLayer(Base):
    id: LayerId
    style_id: str
    mode: Literal["word", "phrase", "sentence"] = "phrase"
    enabled: bool = True
    offset_s: float = Field(default=0.0, ge=-2.0, le=2.0)
    y: Percent = 74.0
    hidden: list[tuple[Seconds, Seconds]] = []
    highlight_words: list[str] = []
    highlight_colour: str | None = None


class TextLayer(Base):
    id: LayerId
    text: str
    role: Literal["hook", "title", "cta"]
    y: Percent
    font_size: int | None = Field(default=None, ge=12, le=400)


class OverlayLayer(Base):
    id: LayerId
    asset: str
    t0: Seconds
    t1: Seconds
    x: Percent = 50.0
    y: Percent = 50.0
    w: Percent = 100.0


class AudioLayer(Base):
    id: LayerId
    music: str | None = None
    gain_db: float = Field(default=-18.0, ge=-60.0, le=0.0)
    duck: bool = True
    target_lufs: float = Field(default=-14.0, ge=-40.0, le=-5.0)
    muted: list[tuple[Seconds, Seconds]] = []


class EffectsLayer(Base):
    id: LayerId
    lut: str | None = None
    brightness: float = Field(default=0.0, ge=-1.0, le=1.0)
    contrast: float = Field(default=1.0, ge=0.0, le=3.0)
    saturation: float = Field(default=1.0, ge=0.0, le=3.0)
    transitions: list[str] = []
    speed: float | None = Field(default=None, ge=0.25, le=4.0)


class Layers(Base):
    cut: CutLayer
    cam: CameraLayer | None = None
    cap: CaptionsLayer | None = None
    txt: list[TextLayer] = []
    ovl: list[OverlayLayer] = []
    aud: AudioLayer | None = None
    fx: EffectsLayer | None = None

    @field_validator("txt", "ovl")
    @classmethod
    def _unique_ids(cls, v: list[Any]) -> list[Any]:
        ids = [item.id for item in v]
        if len(ids) != len(set(ids)):
            raise ValueError(
                f"duplicate layer id: {sorted(i for i in ids if ids.count(i) > 1)}"
            )
        return v


class Timeline(Base):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    timeline_id: str  # stable per clip
    source_sha: str = ""
    aspect: Aspect = "9:16"
    brand_kit: str | None = None
    hashtags: list[str] = []
    meta: dict[
        str, Any
    ] = {}  # passthrough for fields the renderer reads but no layer owns
    layers: Layers

    def evolve(self, **changes: Any) -> Timeline:
        """Return a validated copy. model_copy() skips validation, so validate explicitly."""
        data = {**self.model_dump(), **changes}
        layers = changes.get("layers")
        if isinstance(layers, dict):
            # partial layer update: merge with the existing layers instead of replacing them
            merged = self.model_dump()["layers"]
            for key, value in layers.items():
                if isinstance(value, dict):
                    merged[key] = {**(merged.get(key) or {}), **value}
                else:
                    merged[key] = value
            data["layers"] = merged
        return Timeline.model_validate(data)

    def digest(self) -> str:
        """Deterministic content hash: same timeline, same bytes. Used for plan caching."""
        blob = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    @field_validator("layers")
    @classmethod
    def _cut_span(cls, v: Layers) -> Layers:
        if v.cut.end <= v.cut.start:
            raise ValueError(f"cut end {v.cut.end} must be after start {v.cut.start}")
        return v


def _lid(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8]}"


_ASPECTS: dict[str, Aspect] = {
    "9:16": "9:16",
    "1:1": "1:1",
    "4:5": "4:5",
    "16:9": "16:9",
}


def _parse_aspect(raw: object) -> Aspect:
    if isinstance(raw, str) and raw in _ASPECTS:
        return _ASPECTS[raw]
    return "9:16"


def from_clip(clip: dict[str, Any]) -> Timeline:
    """Migrate today's clip dict into a Timeline. Pure; no data migration needed.

    Fields the renderer reads but no layer owns (facecam, src_offset, description,
    legacy style/layout/template keys) are carried in `meta` so the round trip
    loses nothing.
    """
    cid = str(clip.get("id") or "clip")
    start = float(clip.get("start") or 0.0)
    end = float(clip.get("end") or start + 1.0)
    hook = str(clip.get("hook") or "")
    title = str(clip.get("title") or "")
    txt = [
        TextLayer(id=_lid("txt", f"{cid}:hook"), text=hook[:60], role="hook", y=12.0),
        TextLayer(
            id=_lid("txt", f"{cid}:title"), text=title[:100], role="title", y=6.0
        ),
    ]
    txt = [t for t in txt if t.text]
    cap = CaptionsLayer(
        id=_lid("cap", cid),
        style_id=str(clip.get("template") or clip.get("style") or "bounce"),
        enabled=bool(clip.get("captions", True)),
    )
    meta: dict[str, Any] = {
        k: clip[k]
        for k in (
            "layout",
            "style",
            "template",
            "look",
            "description",
            "facecam",
            "src_offset",
            "src_end",
            "export_mode",
            "file",
            "status",
        )
        if k in clip
    }
    return Timeline(
        timeline_id=cid,
        source_sha=str(clip.get("source_sha") or ""),
        aspect=_parse_aspect(clip.get("aspectRatio")),
        hashtags=list(clip.get("hashtags") or []),
        meta=meta,
        layers=Layers(
            cut=CutLayer(id=_lid("cut", cid), start=start, end=end),
            cam=CameraLayer(id=_lid("cam", cid), mode="static"),
            aud=AudioLayer(
                id=_lid("aud", cid),
                music="",
                gain_db=-18.0,
                duck=True,
                target_lufs=-14.0,
                muted=[],
            ),
            cap=cap,
            txt=txt,
        ),
    )


def to_render_spec(timeline: Timeline) -> dict[str, Any]:
    """The clip-dict payload render.render_clip consumes, rebuilt from layers.

    Layer fields win over `meta` passthrough: the timeline is the edited truth.
    """
    cut, cap, txt = timeline.layers.cut, timeline.layers.cap, timeline.layers.txt
    hook = next((t.text for t in txt if t.role == "hook"), "")
    title = next((t.text for t in txt if t.role == "title"), "")
    spec: dict[str, Any] = {
        **timeline.meta,
        "id": timeline.timeline_id,
        "start": cut.start,
        "end": cut.end,
        "hook": hook,
        "title": title,
        "hashtags": list(timeline.hashtags),
        "aspectRatio": timeline.aspect,
        "captions": bool(cap.enabled) if cap else False,
    }
    if cap:
        spec["template"] = cap.style_id
        spec["style"] = cap.style_id
    return spec
