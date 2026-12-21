"""Golden-set contracts (plan 04 §4.1) and their validators.

GoldenClip is one labelled window of one video. EvalReport is what the harness
writes. validate_dataset is the loader's gate: it returns every problem as a
sentence, so one run shows all of them rather than the first.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal, TypedDict

VERTICALS = ("podcast", "gameplay", "vlog", "talking_head")
LABELS = ("must_clip", "acceptable", "must_not")
RUBRIC_VERSION = 1
MIN_ENTRIES = 50  # acceptance criteria of UN-01; enforced when the full set is present


class GoldenClip(TypedDict):
    id: str  # stable, never reused
    video: str  # fixture filename
    vertical: Literal["podcast", "gameplay", "vlog", "talking_head"]
    start: float
    end: float
    label: Literal["must_clip", "acceptable", "must_not"]
    why: str  # one sentence, the annotator's reason
    annotator: str  # initials
    rubric_version: int


class EvalReport(TypedDict):
    version: int
    dataset_sha256: str
    git_sha: str
    k: int
    n_videos: int
    n_labelled: int
    metrics: dict[str, float]  # precision_at_k, recall_at_k, mid_sentence_rate,
    # tokens_per_video_hour, seconds_per_video_hour
    per_vertical: dict[str, dict[str, float]]
    latency: dict[str, float]  # p50, p95, max
    quorum: dict[str, float]  # UN-07: precision_at_<k>_q1 vs _q2
    generated_at: str  # ISO 8601, UTC


def canonical_json(value: Any) -> str:
    """The one serialization the dataset hash is taken over."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def dataset_sha256(entries: Sequence[Mapping[str, Any]]) -> str:
    return hashlib.sha256(canonical_json(list(entries)).encode("utf-8")).hexdigest()


def _common_errors(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    errors: list[str] = []
    seen_ids: dict[str, int] = {}
    for i, e in enumerate(entries):
        where = f"entry {i} ({e.get('id', '?')})"
        missing = [f for f in GoldenClip.__annotations__ if f not in e]
        if missing:
            errors.append(f"{where}: missing {', '.join(missing)}")
            continue
        if e["vertical"] not in VERTICALS:
            errors.append(f"{where}: unknown vertical {e['vertical']!r}")
        if e["label"] not in LABELS:
            errors.append(f"{where}: unknown label {e['label']!r}")
        start, end = float(e["start"]), float(e["end"])
        if end <= start:
            errors.append(f"{where}: end {end} <= start {start}")
        if not str(e["why"]).strip():
            errors.append(f"{where}: empty why")
        if e["id"] in seen_ids:
            errors.append(f"{where}: duplicate id, first at entry {seen_ids[e['id']]}")
        seen_ids.setdefault(str(e["id"]), i)
        for j, other in enumerate(entries[:i]):
            o_start, o_end = float(other["start"]), float(other["end"])
            if (
                other["video"] == e["video"]
                and other["vertical"] == e["vertical"]
                and min(end, o_end) > max(start, o_start)
                and other["label"] != e["label"]
            ):
                errors.append(
                    f"{where}: overlaps entry {j} ({other['id']}) with a different label"
                )
    return errors


def validate_dataset(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every reason this golden set is unusable; empty means valid.

    Rejects: end <= start, unknown vertical or label, duplicate ids, two
    labellings of the same moment with different labels (same video and same
    vertical: the same footage may be judged differently as a podcast moment
    than as a gameplay moment), and a set that is non-empty but below
    MIN_ENTRIES.
    """
    errors = _common_errors(entries)
    if entries and len(entries) < MIN_ENTRIES:
        errors.append(
            f"{len(entries)} entries: the full golden set needs {MIN_ENTRIES} "
            "(a starter set is valid only through validate_starter)"
        )
    return errors


def validate_starter(
    entries: Sequence[Mapping[str, Any]], minimum: int = 10
) -> list[str]:
    """The same rules for a starter subset, with a lower count floor."""
    errors = _common_errors(entries)
    if entries and len(entries) < minimum:
        errors.append(f"{len(entries)} entries: a starter set needs at least {minimum}")
    return errors


def cohen_kappa(first: Sequence[str], second: Sequence[str]) -> float:
    """Cohen's kappa: po = agree/n, pe = sum_c p1_c * p2_c, kappa = (po - pe) / (1 - pe).

    pe == 1 means both raters used one class only: 1.0 if they agreed, else 0.0.
    """
    if len(first) != len(second):
        raise ValueError("the two label lists must be the same length")
    n = len(first)
    if n == 0:
        return 0.0
    po = sum(1 for a, b in zip(first, second) if a == b) / n
    classes = set(first) | set(second)
    pe = sum((first.count(c) / n) * (second.count(c) / n) for c in classes)
    if pe == 1:
        return 1.0 if po == 1 else 0.0
    return (po - pe) / (1 - pe)
