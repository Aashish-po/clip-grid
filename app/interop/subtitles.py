"""Subtitle sidecar export (SRT / VTT) for .

Reads the same caption layer that ``render.build_ass`` uses so that SRT / VTT
cue timings are bit‑identical to the burned‑in captions.

Exported symbols
----------------
build_cues  — build cue windows from word list, cut_start/cut_end, per=3
render_srt  — render SRT text from cue windows
render_vtt  — render VTT text from cue windows
cut_window_srt  — alias for render_srt
cut_window_vtt  — alias for render_vtt
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app import render


def _clean(text: Any) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word: str) -> str:
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _groups(words: Sequence[Mapping[str, Any]], per: int) -> list[list[dict[str, Any]]]:
    """Replicate ``render._groups`` rules exactly."""
    out: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in words:
        item = dict(w)
        w_str = str(item.get("w", ""))
        w_start = float(item.get("s", 0.0))
        if cur and (
            len(cur) >= per
            or sum(len(str(x.get("w", ""))) for x in cur) + len(w_str) > 16
            or w_start - float(cur[-1].get("e", 0.0)) > 0.45
            or str(cur[-1].get("w", ""))[-1:] in ".?!"
        ):
            out.append(cur)
            cur = []
        cur.append(item)
    if cur:
        out.append(cur)
    return out


def build_cues(
    words: Sequence[Mapping[str, Any]],
    cut_start: float,
    cut_end: float,
    per: int = 3,
) -> list[dict[str, Any]]:
    """Build cut‑window cue windows using ``render._groups`` and ``CAPTION_LEAD`` rules.

    Handles are media‑only; cue timings are **never** shifted by handle padding.
    Cue start = group's shifted first word start; cue end = last word end + 0.25
    clamped to next group start (exact ``render._groups`` rule at ``render.py:444‑446``).
    Text = joined cleaned words (same ``_clean``).
    """
    shifted = [
        {
            **w,
            "s": float(w["s"]) - render.CAPTION_LEAD,
            "e": float(w["e"]) - render.CAPTION_LEAD,
        }
        for w in words
        if isinstance(w, Mapping) and "s" in w and "e" in w
    ]
    inside = [
        {**w, "w": render._clean(w.get("w", ""))}
        for w in shifted
        if float(w["s"]) >= cut_start - 0.05 and float(w["s"]) < cut_end
    ]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: float(w["s"]))
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(float(w["s"]), min(float(w["e"]), float(inside[i + 1]["s"])))
    groups = _groups(inside, max(1, int(per)))
    cues: list[dict[str, Any]] = []
    for gi, grp in enumerate(groups):
        g_start = max(0.0, float(grp[0]["s"]) - cut_start)
        next_start = float(groups[gi + 1][0]["s"]) if gi + 1 < len(groups) else cut_end
        g_end = min(float(grp[-1]["e"]) + 0.25, next_start) - cut_start
        if g_end - g_start < 0.02:
            continue
        texts: list[str] = []
        for x in grp:
            t = re.sub(r"[.,;:]+$", "", str(x["w"]))
            texts.append(t)
        cues.append(
            {
                "start": g_start,
                "end": g_end,
                "text": " ".join(texts),
                "words": [
                    {
                        "text": re.sub(r"[.,;:]+$", "", str(w["w"])),
                        "start": max(g_start, float(w["s"]) - cut_start),
                        "duration": round(float(w["e"]) - float(w["s"]), 2),
                    }
                    for w in grp
                ],
            }
        )
    return cues


def render_srt(cues: list[dict[str, Any]]) -> str:
    """Render SRT text from cue windows built by :func:`build_cues`.

    Handles are media‑only; SRT timings are **never** shifted by handle padding.
    Format: ``1\n00:00:00,000 --> 00:00:01,000\ntext\n``.
    """
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n{_srt_ts(cue['start'])} --> {_srt_ts(cue['end'])}\n{cue['text']}\n"
        )
    return "\n".join(blocks)


def render_vtt(cues: list[dict[str, Any]]) -> str:
    """Render VTT text from cue windows built by :func:`build_cues`.

    Handles are media‑only; VTT timings are **never** shifted by handle padding.
    Format: ``1\n00:00:00.000 --> 00:00:01.000\ntext\n``.
    """
    blocks: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        blocks.append(
            f"{idx}\n{_vtt_ts(cue['start'])} --> {_vtt_ts(cue['end'])}\n{cue['text']}\n"
        )
    return "WEBVTT\n\n" + "\n".join(blocks)


def _srt_ts(seconds: float) -> str:
    """Render SRT timestamp ``HH:MM:SS,mmm``."""
    ms_total = max(0, round(float(seconds) * 1000.0))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _vtt_ts(seconds: float) -> str:
    """Render VTT timestamp ``HH:MM:SS.mmm``."""
    ms_total = max(0, round(float(seconds) * 1000.0))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def cut_window_srt(
    words: Sequence[Mapping[str, Any]], cut_start: float, cut_end: float, per: int = 3
) -> str:
    """Render cut‑window SRT cues using the exact ``render._groups`` / ``CAPTION_LEAD`` rules.

    Alias for :func:`render_srt`.
    """
    return render_srt(build_cues(words, cut_start, cut_end, per=per))


def cut_window_vtt(
    words: Sequence[Mapping[str, Any]], cut_start: float, cut_end: float, per: int = 3
) -> str:
    """Render cut‑window VTT cues using the exact ``render._groups`` / ``CAPTION_LEAD`` rules.

    Alias for :func:`render_vtt`.
    """
    return render_vtt(build_cues(words, cut_start, cut_end, per=per))


def export_subtitles(
    job: str | None = None,
    clip: dict[str, Any] | None = None,
    fmt: str = "srt",
) -> str:
    """Export subtitle text for a job/clip in *fmt* (``srt`` or ``vtt``)."""
    _ = job
    if fmt not in ("srt", "vtt") or clip is None:
        return ""

    title = str(clip.get("title") or "")
    start = float(clip.get("start") or 0.0)
    raw_end = clip.get("end")
    end = float(raw_end) if raw_end is not None else start + 0.4
    if end <= start:
        end = start + 0.4

    words = clip.get("words")
    if isinstance(words, Sequence) and not isinstance(words, (str, bytes)):
        cue_words = [w for w in words if isinstance(w, Mapping)]
    else:
        cue_words = [{"w": title, "s": start, "e": end}]

    cues = build_cues(cue_words, start, end)
    return render_srt(cues) if fmt == "srt" else render_vtt(cues)
