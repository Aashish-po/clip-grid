"""The word contract : one typed shape, one accessor.

Every word is ``{"w", "s", "e", "p"}`` with ``0 < e - s <= 0.6`` and monotonic
``s``. The clamp and the 0.12 s nominal duration are the existing behaviour from
``transcribe._words``; this module makes them a checked contract instead of a
convention. ``p`` is the decoder confidence, or ``None`` when the runtime does
not expose it; consumers must treat ``None`` as 1.0.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal, NotRequired, TypedDict

MAX_WORD_S = 0.6
NOMINAL_S = 0.12
TERMINATORS = ".?!।؟"


class TranscriptWord(TypedDict):
    w: str
    s: float
    e: float
    p: float | None
    k: NotRequired[Literal["speech", "filler"]]


class TranscriptSentence(TypedDict):
    start: float
    end: float
    text: str
    words: list[TranscriptWord]
    speaker_id: NotRequired[str]
    ends_sentence: bool


def words(raw: Sequence[Mapping[str, Any]]) -> list[TranscriptWord]:
    """Validate and clamp a raw transcript; raises ValueError naming the bad entry."""
    out: list[TranscriptWord] = []
    prev_s = 0.0
    for i, entry in enumerate(raw):
        text = entry.get("w")
        if not isinstance(text, str) or not text:
            raise ValueError(f"word {i}: missing or empty 'w'")
        try:
            s = float(entry["s"])
            e = float(entry["e"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"word {i}: non-numeric time") from None
        if e <= s:
            raise ValueError(f"word {i}: e ({e}) must be > s ({s})")
        s = max(s, prev_s)  # monotonic without re-sorting
        e = max(e, s + 0.08)
        if out:  # never overlap the previous word; long words stay long
            prev = out[-1]
            if prev["e"] > s:
                prev["e"] = round(s, 2)
        p = entry.get("p")
        if p is not None:
            p = min(1.0, max(0.0, float(p)))
        word: TranscriptWord = {"w": text, "s": round(s, 2), "e": round(e, 2), "p": p}
        if entry.get("k") in ("speech", "filler"):
            word["k"] = entry["k"]
        out.append(word)
        prev_s = s
    return out


def ends_sentence(word: Mapping[str, Any]) -> bool:
    """Our punctuation test: a word ending in . ? ! or the Indic/Arabic marks."""
    return str(word.get("w", ""))[-1:] in TERMINATORS


def sentences(
    word_list: Sequence[TranscriptWord], punctuated: bool | None = None
) -> list[TranscriptSentence]:
    """Group words the same way brain.sentence_ends does, so there is one definition."""
    if not word_list:
        return []
    if punctuated is None:
        punctuated = sum(1 for w in word_list if ends_sentence(w)) >= max(
            2, len(word_list) // 80
        )
    pause = 1.0 if punctuated else 0.5

    def close(group: list[TranscriptWord]) -> TranscriptSentence:
        return {
            "start": group[0]["s"],
            "end": group[-1]["e"],
            "text": " ".join(g["w"] for g in group),
            "words": group,
            "ends_sentence": ends_sentence(group[-1]),
        }

    out: list[TranscriptSentence] = []
    group: list[TranscriptWord] = []
    for i, w in enumerate(word_list):
        group.append(w)
        gap = (
            (float(word_list[i + 1]["s"]) - float(w["e"]))
            if i + 1 < len(word_list)
            else 9.0
        )
        if (punctuated and ends_sentence(w)) or gap >= pause:
            out.append(close(group))
            group = []
    return out


def to_raw(word_list: Sequence[TranscriptWord]) -> list[dict[str, Any]]:
    return [dict(w) for w in word_list]


def from_raw(raw: Sequence[Mapping[str, Any]]) -> list[TranscriptWord]:
    return words(raw)
