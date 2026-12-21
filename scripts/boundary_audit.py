"""Boundary audit over the golden set (plan 04, UN-09).

For every labelled clip in eval/dataset.json, lists each boundary (start and end),
the nearest word edge, the gap, and whether the boundary is clean by the MSR
definition:

    clean  :=  (|t - w.s| <= tol or |t - w.e| <= tol) for some word w
               AND ( gap >= 0.12 or w ends a sentence )

A boundary in the middle of a word is never clean, however small the gap. The gap
is the silence around ``t``: to the next word's start when it lands on a word end,
to the previous word's end when it lands on a word start.

    python scripts/boundary_audit.py [--dataset eval/dataset.json] [--out eval/boundary_audit.json]

Words come from each entry's ``words`` list ([{"s", "e", "w"}] in seconds on the
source timeline), or from a transcript JSON named by ``words_file`` relative to
the dataset. A clip with no words is reported as unchecked, not as clean.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

TOL = 0.15  # seconds: one boundary tolerance, shared with app/scoring (CLIPGRID_SCORING_BOUNDARY_TOL)
GAP_MIN = 0.12  # seconds of silence that also makes a boundary clean
SENTENCE_END = ".?!\u0964\u061f"


def nearest_edge(
    t: float, words: Sequence[Mapping[str, Any]]
) -> tuple[float | None, str]:
    """(gap to the closest word edge, which edge: "s", "e" or "")."""
    best: tuple[float | None, str] = (None, "")
    for w in words:
        for key in ("s", "e"):
            gap = abs(float(t) - float(w.get(key, 0.0)))
            if best[0] is None or gap < best[0]:
                best = (gap, key)
    return best


def silence_around(
    t: float, words: Sequence[Mapping[str, Any]], edge: str
) -> float | None:
    """Silence at a boundary: after a word end, the wait to the next word; before a
    word start, the wait since the previous word. None = nothing on that side (open)."""
    if edge == "e":
        nxt = [float(w["s"]) for w in words if float(w.get("s", 0.0)) >= t - 1e-6]
        return max(0.0, min(nxt) - t) if nxt else None
    if edge == "s":
        prev = [float(w["e"]) for w in words if float(w.get("e", 0.0)) <= t + 1e-6]
        return max(0.0, t - max(prev)) if prev else None
    return 0.0


def classify(
    t: float,
    words: Sequence[Mapping[str, Any]],
    tol: float = TOL,
    gap_min: float = GAP_MIN,
) -> dict[str, Any]:
    """One boundary: the nearest edge, its gap, and whether it is clean (MSR rules)."""
    dist, edge = nearest_edge(t, words)
    near = [
        w
        for w in words
        if dist is not None
        and abs(abs(float(t) - float(w.get(edge, 0.0))) - dist) < 1e-9
    ]
    ends_sentence = any(str(w.get("w", "")).strip()[-1:] in SENTENCE_END for w in near)
    aligned = dist is not None and dist <= tol
    gap = silence_around(t, words, edge) if aligned else None
    clean = bool(
        aligned and (gap is None or gap >= gap_min or ends_sentence)
    )  # None: open silence, nothing follows
    return {
        "t": round(float(t), 3),
        "edge": edge,
        "nearest_gap": None if dist is None else round(dist, 3),
        "gap": None if gap is None else round(gap, 3),
        "aligned": aligned,
        "sentence_end": ends_sentence,
        "clean": clean,
    }


def words_of(entry: Mapping[str, Any], dataset_dir: Path) -> list[dict[str, Any]]:
    words = entry.get("words")
    if words:
        return [dict(w) for w in words]
    name = entry.get("words_file")
    if name:
        p = dataset_dir / str(name)
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, Mapping):
                data = data.get("words") or []
            return [dict(w) for w in data or [] if isinstance(w, Mapping)]
    return []


def audit(
    dataset: Mapping[str, Any] | Sequence[Any], dataset_dir: Path
) -> dict[str, Any]:
    """Per clip, each boundary classified; plus the aggregate dirty-boundary rate (MSR)."""
    entries = (
        dataset
        if isinstance(dataset, Sequence) and not isinstance(dataset, Mapping)
        else (dataset.get("clips") or dataset.get("entries") or [])
    )
    clips: list[dict[str, Any]] = []
    dirty = counted = 0
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        words = words_of(entry, dataset_dir)
        rows = (
            [
                classify(float(entry["start"]), words),
                classify(float(entry["end"]), words),
            ]
            if words
            else []
        )
        if rows:
            counted += len(rows)
            dirty += sum(1 for r in rows if not r["clean"])
        clips.append(
            {
                "id": entry.get("id"),
                "video": entry.get("video"),
                "start": entry.get("start"),
                "end": entry.get("end"),
                "label": entry.get("label"),
                "checked": bool(rows),
                "boundaries": rows,
            }
        )
    return {
        "version": 1,
        "tol": TOL,
        "gap_min": GAP_MIN,
        "clips": clips,
        "boundaries": counted,
        "dirty": dirty,
        # MSR = dirty boundaries / (2 * total clips), per plan 04 section 4.3
        "mid_sentence_rate": round(dirty / (2 * len(clips)), 4) if clips else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", default=str(ROOT / "eval" / "dataset.json"))
    ap.add_argument("--out", default=str(ROOT / "eval" / "boundary_audit.json"))
    args = ap.parse_args(argv)
    src = Path(args.dataset)
    if not src.is_file():
        print(f"No golden set at {src}: the boundary audit needs eval/dataset.json.")
        return 2
    report = audit(json.loads(src.read_text(encoding="utf-8")), src.parent)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(
        f"{report['dirty']} dirty of {report['boundaries']} boundaries "
        f"(MSR {report['mid_sentence_rate']}) -> {out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
