"""Operation registry loader. The seven area modules register on import."""

from __future__ import annotations

from .audio import AddMusic, MuteSpan, SetLoudness
from .base import AppliedOp, Operation
from .camera import RecentreAt, SetFrameMode, SetZoom
from .captions import (
    HideCaptionSpan,
    HighlightWords,
    SetCaptionMode,
    SetCaptionPosition,
    SetCaptionStyle,
)
from .cut import RemoveSilence, SetSpeed, SetTrim
from .structure import DeleteVersions, RestoreVersion, SetIntro, SetOutro
from .text import AddText, SetHashtags, SetHook, SetTitle
from .visual import AddTransition, SetAspect, SetGrade, SetLut

ALL_OPERATIONS: list[type[Operation]] = [
    # cut
    SetTrim,
    RemoveSilence,
    SetSpeed,
    # camera
    SetFrameMode,
    SetZoom,
    RecentreAt,
    # captions
    SetCaptionStyle,
    SetCaptionMode,
    SetCaptionPosition,
    HighlightWords,
    HideCaptionSpan,
    # text
    SetHook,
    SetTitle,
    SetHashtags,
    AddText,
    # audio
    SetLoudness,
    AddMusic,
    MuteSpan,
    # visual
    SetAspect,
    SetLut,
    SetGrade,
    AddTransition,
    # structure
    SetIntro,
    SetOutro,
    RestoreVersion,
    DeleteVersions,
]

__all__ = ["ALL_OPERATIONS", "AppliedOp", "Operation"]
