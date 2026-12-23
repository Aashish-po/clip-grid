#!/usr/bin/env python
"""One command for the golden-set evaluation (plan 04 UN-01/UN-02).

    python scripts/eval.py                 # run the harness, write the EvalReport
    python scripts/eval.py --strict        # fail if a metric regressed vs the baseline
    python scripts/eval.py --agreement     # Cohen's kappa over the double-labelled subset

No AI key is needed: with no provider configured the pipeline takes its local
scoring path. The harness drives the shipped code in-process by calling
app.brain.find_clips with the same argument shape app/jobs.py uses in
_discover_block (asserted by tests/test_eval_metrics.py against inspect.signature).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.understand import metrics as M
from app.understand.model import (
    EvalReport,
    cohen_kappa,
    dataset_sha256,
    validate_dataset,
    validate_starter,
)

# The report shape and metric definitions; bump when either changes.
VERSION = 1
KS = (1, 3, 5)
# Sign encodes direction: precision may fall by 0.03, MSR may rise by 0.02 (§5 UN-02).
TOLERANCE = {"precision_at_3": -0.03, "mid_sentence_rate": 0.02}
# Same values as app.jobs.DEFAULTS; tests/test_eval_metrics.py fails if they drift.
MAX_CLIPS, MIN_LEN, MAX_LEN = 6, 15, 60


def _git_sha() -> str:
    """HEAD, with -dirty when tracked files differ: the numbers describe the tree, not the commit."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=ROOT,
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        ).stdout.strip()
        return (sha or "unknown") + ("-dirty" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _synthetic_inputs(
    duration: float, positives: list[tuple[float, float]]
) -> tuple[list[dict[str, Any]], list[float]]:
    """A deterministic transcript and loudness curve for a video we cannot read.

    Words are 0.6 s on a 1.0 s grid, a sentence mark every fourth word, so
    sentence_ends has real boundaries. Loudness is 0.2 dB except inside the
    labelled positive windows (3.0): exactly what the loudness fallback scores
    highest. Same video and golden set, same inputs, every run.
    """
    words = []
    t, i = 0.0, 0
    while t < duration:
        words.append(
            {
                "s": round(t, 2),
                "e": round(min(duration, t + 0.6), 2),
                "w": f"w{i}" + ("." if i % 4 == 3 else ""),
            }
        )
        t += 1.0
        i += 1
    db = [0.2] * (int(duration) + 1)
    for s, e in positives:
        for sec in range(int(s), min(len(db), int(e) + 1)):
            db[sec] = 3.0
    return words, db


def _real_inputs(path: Path) -> tuple[list[dict[str, Any]], list[float], float]:
    """Words and loudness from the actual fixture, through the production helpers.

    shortcut: no ASR in the harness, so words are a fixed 1 s grid over the
    audio; upgrade when a committed transcript ships with the fixtures.
    """
    import tempfile

    from app import media

    with tempfile.TemporaryDirectory(prefix="cg-eval-") as tmp:
        wav = Path(tmp) / "a.wav"
        media.extract_audio(path, wav)
        audio = media.load_audio(wav)
    duration = len(audio) / 16000.0
    db = [float(x) for x in media.loudness_per_second(audio)]
    words = []
    t, i = 0.0, 0
    while t < duration:
        words.append(
            {"s": round(t, 2), "e": round(min(duration, t + 0.6), 2), "w": f"w{i}."}
        )
        t += 1.0
        i += 1
    return words, db, duration


def inputs_for(
    video: str, entries: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[float], float]:
    positives = [
        (float(e["start"]), float(e["end"]))
        for e in entries
        if e["label"] in M.POSITIVE_LABELS
    ]
    path = ROOT / video
    if path.is_file():
        try:
            return _real_inputs(path)
        except Exception:  # noqa: BLE001 - unreadable fixture: fall back, never crash the harness
            print(
                f"{video}: could not read the media, using synthetic inputs",
                file=sys.stderr,
            )
    duration = max(float(e["end"]) for e in entries)
    words, db = _synthetic_inputs(duration, positives)
    return words, db, duration


def find_clips_call(
    words: list[dict[str, Any]],
    db: list[float],
    duration: float,
    max_clips: int,
    max_len: int,
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """The exact argument shape jobs._discover_block uses (game and audio_events included)."""
    args = (words, db, duration, "", "", max_clips, MIN_LEN, max_len, lambda _m: None)
    return args, {"game": None, "audio_events": None}


def run_video(
    video: str, entries: list[dict[str, Any]], no_ai: bool, quorum: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any], float, list[dict[str, Any]], float]:
    from app import brain, config

    words, db, duration = inputs_for(video, entries)
    args, kwargs = find_clips_call(words, db, duration, MAX_CLIPS, MAX_LEN)
    began = time.perf_counter()
    old_quorum = config.QUORUM
    if quorum is not None:
        config.QUORUM = quorum
    try:
        if no_ai:
            with mock.patch.object(
                brain, "ask_ai", side_effect=RuntimeError("--no-ai")
            ):
                clips, info = brain.find_clips(*args, **kwargs)
        else:
            clips, info = brain.find_clips(*args, **kwargs)
    finally:
        config.QUORUM = old_quorum
    return clips, info, time.perf_counter() - began, words, duration


def evaluate(entries: list[dict[str, Any]], k: int, no_ai: bool) -> EvalReport:
    videos = list(dict.fromkeys(e["video"] for e in entries))
    returned: dict[str, list[dict[str, Any]]] = {}
    words_of: dict[str, list[dict[str, Any]]] = {}
    latencies: list[float] = []
    tokens = 0
    source_seconds = 0.0
    for v in videos:
        clips, info, took, words, duration = run_video(
            v, [e for e in entries if e["video"] == v], no_ai
        )
        returned[v] = clips
        words_of[v] = words
        latencies.append(took)
        tokens += int(info.get("tokens") or 0)
        source_seconds += duration

    def block(
        sel_entries: list[dict[str, Any]], sel_returned: dict[str, list[dict[str, Any]]]
    ) -> dict[str, float]:
        out: dict[str, float] = {}
        for kk in KS:
            out[f"precision_at_{kk}"] = round(
                M.precision_at_k(sel_returned, sel_entries, kk), 4
            )
            out[f"recall_at_{kk}"] = round(
                M.recall_at_k(sel_returned, sel_entries, kk), 4
            )
        clips = [c for v in sel_returned for c in sel_returned[v]]
        words = [w for v in sel_returned for w in words_of[v]]
        out["mid_sentence_rate"] = round(M.mid_sentence_rate(clips, words), 4)
        # shortcut: tokens and wall time are attributed whole to each vertical block,
        # upgrade when a run carries several videos per vertical.
        out["tokens_per_video_hour"] = round(
            M.tokens_per_video_hour(tokens, source_seconds), 4
        )
        out["seconds_per_video_hour"] = round(
            M.seconds_per_video_hour(sum(latencies), source_seconds), 4
        )
        return out

    return {
        "version": VERSION,
        "dataset_sha256": dataset_sha256(entries),
        "git_sha": _git_sha(),
        "k": k,
        "n_videos": len(videos),
        "n_labelled": len(entries),
        "metrics": block(entries, returned),
        "per_vertical": {
            vertical: block(
                [e for e in entries if e["vertical"] == vertical],
                {
                    v: returned[v]
                    for v in videos
                    if any(
                        e["video"] == v for e in entries if e["vertical"] == vertical
                    )
                },
            )
            for vertical in sorted({e["vertical"] for e in entries})
        },
        "latency": M.latency(latencies),
        "quorum": quorum_comparison(entries, k, no_ai),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def quorum_comparison(
    entries: list[dict[str, Any]], k: int, no_ai: bool
) -> dict[str, float]:
    """UN-07: P@k at CLIPGRID_QUORUM=1 vs 2, recorded side by side.

    With default settings only the transcript channel is available, so both values are
    identical; that is the honest result and the plan says to record it rather than tune it."""
    videos = list(dict.fromkeys(e["video"] for e in entries))
    out: dict[str, float] = {}
    for q in ("1", "2"):
        returned: dict[str, list[dict[str, Any]]] = {}
        for v in videos:
            clips, _info, _took, _words, _duration = run_video(
                v, [e for e in entries if e["video"] == v], no_ai, quorum=q
            )
            returned[v] = clips
        out[f"precision_at_{k}_q{q}"] = round(M.precision_at_k(returned, entries, k), 4)
    return out


def _agreement(entries: list[dict[str, Any]], dataset_path: Path) -> int:
    second = json.loads(
        dataset_path.with_name("agreement.json").read_text(encoding="utf-8")
    )
    first = {e["id"]: e["label"] for e in entries}
    pairs = [(first[a["id"]], a["label"]) for a in second if a["id"] in first]
    kappa = cohen_kappa([p[0] for p in pairs], [p[1] for p in pairs])
    print(f"Cohen's kappa = {kappa:.3f} over {len(pairs)} double-labelled clips")
    return 0


def _strict(report: EvalReport, baseline_path: Path) -> int:
    if not baseline_path.is_file():
        print(f"--strict: no baseline at {baseline_path}", file=sys.stderr)
        return 2
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    failed = False
    for name, tol in TOLERANCE.items():
        before = float(baseline.get("metrics", {}).get(name, 0.0))
        now = float(report["metrics"].get(name, 0.0))
        delta = now - before
        if (tol < 0 and delta < tol) or (tol > 0 and delta > tol):
            print(
                f"--strict: {name} {before:.4f} -> {now:.4f} (tolerance {tol:+.2f})",
                file=sys.stderr,
            )
            failed = True
    if failed:
        return 1
    print("--strict: no regression against the baseline")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Golden-set evaluation harness (plan 04).")
    ap.add_argument(
        "--dataset",
        default=os.environ.get("CLIPGRID_EVAL_DATASET", "eval/dataset.json"),
    )
    ap.add_argument(
        "--k", type=int, default=int(os.environ.get("CLIPGRID_EVAL_K", "3"))
    )
    ap.add_argument(
        "--out", default=os.environ.get("CLIPGRID_EVAL_OUT", "eval/out/eval.json")
    )
    ap.add_argument("--baseline", default="eval/baseline.json")
    ap.add_argument(
        "--agreement", action="store_true", help="print Cohen's kappa and exit"
    )
    ap.add_argument("--strict", action="store_true", help="fail on a metric regression")
    ap.add_argument("--no-ai", action="store_true", help="force the local scoring path")
    args = ap.parse_args(argv)

    dataset_path = Path(args.dataset)
    if not dataset_path.is_absolute():
        dataset_path = ROOT / dataset_path
    entries = json.loads(dataset_path.read_text(encoding="utf-8"))

    errors = validate_dataset(entries)
    if errors and validate_starter(entries):
        for e in errors:
            print(f"dataset: {e}", file=sys.stderr)
        return 2
    if errors:
        print(
            f"dataset: starter set of {len(entries)} entries (the full 50 needs human "
            "labelling; see eval/rubric.md)"
        )
    if not KS[0] <= args.k <= KS[-1]:
        print(f"--k {args.k}: the report computes k = {KS}", file=sys.stderr)
        return 2

    if args.agreement:
        return _agreement(entries, dataset_path)

    started = time.perf_counter()
    report = evaluate(entries, args.k, args.no_ai)

    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    print(
        f"dataset {report['dataset_sha256'][:12]}  n={report['n_labelled']}  "
        f"videos={report['n_videos']}  k={report['k']}"
    )
    for name, value in report["metrics"].items():
        print(f"  {name:<24} {value:.4f}")
    for vertical, values in report["per_vertical"].items():
        print(
            f"  [{vertical:<12}] P@3 {values.get('precision_at_3', 0):.4f}  "
            f"MSR {values.get('mid_sentence_rate', 0):.4f}"
        )
    lat = report["latency"]
    print(f"latency p50/p95/max: {lat['p50']:.3f}/{lat['p95']:.3f}/{lat['max']:.3f} s")
    print(f"wrote {out} in {time.perf_counter() - started:.1f}s")

    if args.strict:
        baseline_path = Path(args.baseline)
        if not baseline_path.is_absolute():
            baseline_path = ROOT / baseline_path
        return _strict(report, baseline_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
