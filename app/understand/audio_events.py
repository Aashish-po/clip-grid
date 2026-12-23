"""Audio events (UN-04): YAMNet ONNX, per-second scores for six target classes.

The model takes a raw float32 waveform in [-1, 1] at 16 kHz (no mel frontend:
verified against the export's own IO) and returns [frames, 521] scores on a
0.480 s hop with a 0.975 s window. Per second the score is the MAX over frames
whose centre falls in that second: events are bursty, and a mean would average
a 0.4 s laugh away. Hysteresis then turns each class's envelope into events:
two consecutive seconds at or above onset start one, a single second below
offset ends it, and the seconds outside an event are reported as 0.0 so a
flickering channel cannot make the later quorum vote non-deterministic.

A missing model or a SHA-256 mismatch is logged once and becomes "no events",
never a crash: audio events are an extra channel, not the pipeline.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

import numpy as np
from numpy.typing import NDArray

from .. import config, fetch_model

logger = logging.getLogger(__name__)

SR = 16000
HOP = 7680  # 0.480 s
WIN = 15600  # 0.975 s
CHUNK_S = 600  # seconds per inference run: the input array is the only unbounded memory
VERSION = 1
# Canonical names, lowercased; the indices come from the committed class map, never from memory.
TARGETS = ("laughter", "applause", "cheering", "shout", "gasp", "music")
CLASS_MAP = (
    Path(__file__).resolve().parent.parent.parent
    / "tests"
    / "fixtures"
    / "yamnet_class_map.json"
)


class AudioEvent(TypedDict):
    t: int  # whole second, source timeline
    scores: dict[str, float]  # all six keys always present
    version: int


class AudioEvents(TypedDict):
    version: int
    per_second: list[AudioEvent]
    model: Literal["yamnet"]
    limitations: list[str]


_session: Any = None
_session_lock = threading.Lock()
_logged: set[str] = set()


def _log_once(reason: str) -> None:
    if reason not in _logged:
        _logged.add(reason)
        logger.warning("Audio events unavailable: %s", reason)


def _read_cached_events(path: str | Path) -> AudioEvents | None:
    """Safely read cached AudioEvents JSON; return None if missing or malformed."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Ignoring corrupt audio_events cache %s: %s", path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("per_second"), list):
        return None
    return cast(AudioEvents, payload)


def _normalize_waveform(audio: NDArray[Any]) -> NDArray[np.float32]:
    """Convert PCM integers to [-1, 1] float32; keep floating waveforms on their existing scale."""
    x = np.asarray(audio)
    if np.issubdtype(x.dtype, np.integer):
        info = np.iinfo(x.dtype)
        scale = float(max(abs(info.min), info.max))
        return x.astype(np.float32) / scale
    return x.astype(np.float32)


def class_indices(path: Path = CLASS_MAP) -> dict[str, int]:
    """Six names -> YAMNet class indices, read from the committed class map."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: int(data["classes"][name]) for name in TARGETS}


def load_model() -> Any:
    """The ONNX session, loaded once per process; None when the model is missing or not the pinned file."""
    global _session
    with _session_lock:
        if _session is not None:
            return _session
        path = fetch_model.yamnet_path()
        if not path.is_file():
            _log_once(f"{path} is not downloaded (python -m app.fetch_model yamnet)")
            return None
        got = hashlib.sha256(path.read_bytes()).hexdigest()
        if config.YAMNET_SHA256 and got != config.YAMNET_SHA256:
            _log_once(f"{path} is not the expected file (SHA-256 {got})")
            return None
        try:
            import onnxruntime as ort  # only needed when events are actually computed
        except ImportError:
            _log_once("onnxruntime is not installed")
            return None

        so = ort.SessionOptions()
        so.enable_cpu_mem_arena = (
            False  # the arena reserves far more than a shared box may have
        )
        _session = ort.InferenceSession(
            str(path), so, providers=["CPUExecutionProvider"]
        )
        return _session


def frame_scores(audio: NDArray[np.floating[Any]]) -> NDArray[np.float32]:
    """[frames, 521] YAMNet scores for a 16 kHz mono waveform; empty when there is nothing to score.

    Long audio runs in CHUNK_S pieces: each piece overlaps the previous one by a
    hop and drops its padded edge frames, so every kept frame is exactly the one
    a single run would compute (verified in tests/test_audio_events.py).
    """
    x = np.asarray(audio, dtype=np.float32).ravel()
    empty = np.zeros((0, 521), dtype=np.float32)
    if x.size == 0:
        return empty
    model = load_model()
    if model is None:
        return empty
    name = model.get_inputs()[0].name
    step = CHUNK_S * SR // HOP * HOP  # a whole number of hops
    pieces: list[NDArray[np.float32]] = []
    seen = 0  # frames kept so far = the next expected hop index
    for i, off in enumerate(range(0, x.size, step)):
        start = off - HOP if i else 0  # one hop back, so this piece can compute `seen`
        last = off + step >= x.size
        end = x.size if last else off + step + WIN
        rows = np.asarray(model.run(None, {name: x[start:end]})[0])
        first_kept = seen - start // HOP
        cut = (off + step) // HOP - start // HOP  # frames before the padded cut
        keep = rows[first_kept:] if last else rows[first_kept:cut]
        pieces.append(keep)
        seen += len(keep)
    return np.concatenate(pieces) if pieces else empty


def per_second_max(
    scores: NDArray[np.floating[Any]], indices: Mapping[str, int], n_seconds: int
) -> list[dict[str, float]]:
    """One dict per second: max over frames whose centre (i*hop + win/2) falls in it; all six keys."""
    out = [{name: 0.0 for name in TARGETS} for _ in range(n_seconds)]
    arr = np.asarray(scores, dtype=np.float32)
    if arr.ndim != 2:
        return out
    n_frames, n_classes = arr.shape
    target_idx = {
        name: indices[name] for name in TARGETS if 0 <= indices[name] < n_classes
    }
    for i in range(n_frames):
        sec = int((i * HOP + WIN / 2) / SR)
        if sec < n_seconds:
            for name, idx in target_idx.items():
                out[sec][name] = max(out[sec][name], float(arr[i, idx]))
    return out


def events(
    score: float, active: bool, high: int, onset: float, offset: float
) -> tuple[bool, int]:
    """One step of the hysteresis: (active, consecutive seconds above onset)."""
    if score >= onset:
        high += 1
        if high >= 2:
            active = True
    elif score < offset:
        active, high = False, 0
    else:
        high = 0  # between offset and onset: neither starts nor ends an event
    return active, high


def event_runs(
    series: Sequence[float], onset: float, offset: float
) -> list[tuple[int, int]]:
    """[start, end) seconds of each hysteretic event in a score series.

    start is the first of the two seconds that satisfied onset, so no run is
    shorter than 2 s; end is the first second below offset.
    """
    runs: list[tuple[int, int]] = []
    active, high, start = False, 0, 0
    for t, score in enumerate(series):
        was = active
        active, high = events(float(score), active, high, onset, offset)
        if active and not was:
            start = t - 1
        elif was and not active:
            runs.append((start, t))
    if active:
        runs.append((start, len(series)))
    return runs


def gate(series: Sequence[float], onset: float, offset: float) -> list[float]:
    """The series with everything outside an event set to 0.0."""
    out = [0.0] * len(series)
    for a, b in event_runs(series, onset, offset):
        out[a:b] = [float(v) for v in series[a:b]]
    return out


def detect(audio: NDArray[np.floating[Any]]) -> AudioEvents:
    """Per-second event scores for a 16 kHz mono waveform; never raises for a missing model."""
    n_seconds = len(np.asarray(audio)) // SR
    indices = class_indices()
    raw = per_second_max(frame_scores(audio), indices, n_seconds)
    onset, offset = config.AUDIO_EVENTS_ONSET, config.AUDIO_EVENTS_OFFSET
    gated = {name: gate([row[name] for row in raw], onset, offset) for name in TARGETS}
    per = [{name: gated[name][t] for name in TARGETS} for t in range(n_seconds)]
    return {
        "version": VERSION,
        "per_second": [
            {"t": t, "scores": dict(row), "version": VERSION}
            for t, row in enumerate(per)
        ],
        "model": "yamnet",
        "limitations": [
            "music is a bed detector, not an event: a music bed reads as music everywhere",
            "music bed masks applause",
            "scores are the hysteretic event envelope, not raw per-second maxima",
        ],
    }


def from_video(
    video: Path, job_dir: Path, *, video_sha: str = ""
) -> AudioEvents | None:
    """Cached events for a video: stages kind `audio_events`, keyed on the inputs.

    None when disabled or the model is unavailable; the caller treats that as "no events".
    """
    if not config.AUDIO_EVENTS:
        return None
    from .. import media, stages

    wav = Path(job_dir) / "audio_events.wav"
    media.extract_audio(video, wav)
    key = stages.key_for(
        "audio_events",
        video_sha=video_sha or _file_sha(video),
        model=config.AUDIO_EVENTS_MODEL,
        onset=config.AUDIO_EVENTS_ONSET,
        offset=config.AUDIO_EVENTS_OFFSET,
    )
    if stages.is_done(job_dir, "audio_events", key):
        saved = stages.artifact(job_dir, "audio_events")
        if saved:
            cached = _read_cached_events(saved)
            if cached is not None:
                return cached
    audio = _normalize_waveform(media.load_audio(wav))
    got = detect(audio)
    out = Path(job_dir) / f"audio_events_{key}.json"
    out.write_text(json.dumps(got, indent=1), encoding="utf-8")
    stages.record(job_dir, "audio_events", key, str(out))
    return got


def from_audio(
    audio: NDArray[Any], job_dir: Path, *, audio_sha: str = ""
) -> AudioEvents | None:
    """Cached events for an in-memory 16 kHz waveform (already loaded by the job pipeline).

    The job already has the audio samples; this avoids decoding the video a second time.
    None when disabled or the model is unavailable; the caller treats that as "no events"."""
    if not config.AUDIO_EVENTS:
        return None
    from .. import stages

    x = np.asarray(audio)
    digest = audio_sha or hashlib.sha256(x.tobytes()).hexdigest()
    key = stages.key_for(
        "audio_events",
        video_sha=digest,
        model=config.AUDIO_EVENTS_MODEL,
        onset=config.AUDIO_EVENTS_ONSET,
        offset=config.AUDIO_EVENTS_OFFSET,
    )
    if stages.is_done(job_dir, "audio_events", key):
        saved = stages.artifact(job_dir, "audio_events")
        if saved:
            cached = _read_cached_events(saved)
            if cached is not None:
                return cached
    got = detect(_normalize_waveform(x))
    out = Path(job_dir) / f"audio_events_{key}.json"
    out.write_text(json.dumps(got, indent=1), encoding="utf-8")
    stages.record(job_dir, "audio_events", key, str(out))
    return got


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
