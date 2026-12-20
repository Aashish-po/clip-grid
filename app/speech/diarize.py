"""Speaker diarization and host inference .

MFCC sentence embeddings always work with no model file; a WeSpeaker ONNX
embedder plugs into the same interface when its model is present. Clustering is
deterministic average linkage, and a silhouette gate degrades to one speaker
rather than guessing: a wrong label is worse than no label.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, TypedDict

import numpy as np
from numpy.typing import NDArray

MERGE_DISTANCE = 0.45
MAX_SPEAKERS = 4
SILHOUETTE_MIN = 0.30
SWITCH_PENALTY = 0.35
N_MELS = 40
N_CEPS = 13


class Speaker(TypedDict):
    id: str
    sentences: int
    speech_s: float
    question_rate: float
    is_host: bool


class Sentence(TypedDict):
    i: int
    text: str
    speaker_id: str


class Diarization(TypedDict):
    version: int
    method: str
    speakers: list[Speaker]
    silhouette: float | None
    sentences: list[Sentence]
    limitations: list[str]


# ---------------------------------------------------------------- embeddings
def mel2hz(m: float) -> float:
    return 700 * (10 ** (m / 2595) - 1)


def hz2mel(hz: float) -> float:
    return float(2595 * np.log10(1 + hz / 700))


def _mel_bank(
    n_mels: int = N_MELS, fft: int = 512, sr: int = 16000
) -> NDArray[np.float64]:
    mels = np.linspace(hz2mel(20), hz2mel(7600), n_mels + 2)
    bins = [int((fft + 1) * mel2hz(float(m)) / sr) for m in mels]
    bank = np.zeros((n_mels, fft // 2 + 1))
    for m in range(1, n_mels + 1):
        lo, mid, hi = bins[m - 1], bins[m], bins[m + 1]
        for k in range(lo, mid):
            bank[m - 1, k] = (k - lo) / max(1, mid - lo)
        for k in range(mid, hi):
            bank[m - 1, k] = (hi - k) / max(1, hi - mid)
    return bank


_BANK = _mel_bank()


def _frames(audio: NDArray[Any], sr: int = 16000) -> NDArray[np.float64]:
    win, hop = 400, 160
    if len(audio) < win:
        audio = np.pad(audio, (0, win - len(audio)))
    n = 1 + (len(audio) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return audio[idx].astype(np.float64)


def _mfcc_frames(
    audio: NDArray[Any],
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    frames = _frames(audio)
    frames = np.append(
        frames[:, 0][:, None], frames[:, 1:] - 0.97 * frames[:, :-1], axis=1
    )  # pre-emphasis
    windowed = frames * np.hamming(400)
    power = np.abs(np.fft.rfft(windowed, 512)) ** 2
    logmel = np.log(power @ _BANK.T + 1e-10)
    dct = np.cos(
        np.pi / N_MELS * (np.arange(N_CEPS)[:, None] + 0.5) * np.arange(N_MELS)[None, :]
    )
    ceps = logmel @ dct.T  # (n, 13)
    delta = np.gradient(ceps, axis=0) if len(ceps) > 1 else np.zeros_like(ceps)
    dd = np.gradient(delta, axis=0) if len(ceps) > 1 else np.zeros_like(ceps)
    energy = 10 * np.log10(power.sum(axis=1) + 1e-12)
    return np.concatenate([ceps, delta, dd], axis=1), energy


def mfcc_embedding(audio: NDArray[Any], sr: int = 16000) -> NDArray[Any]:
    """39-d L2-normalised mean over voiced frames; [] if there is nothing voiced."""
    feats, energy = _mfcc_frames(audio)
    floor = max(float(np.percentile(energy, 20)) + 6.0, -35.0)
    # cap below the median: on steady audio p20 + 6 dB can exceed every frame
    floor = min(floor, float(np.median(energy)) - 6.0)
    voiced = energy > floor
    if voiced.sum() < max(3, int(0.6 * sr / 160)):
        return np.array([])
    emb = feats[voiced].mean(axis=0)
    norm = np.linalg.norm(emb)
    return emb / norm if norm else np.array([])


# ----------------------------------------------------------------- clustering


def _cosine_dist(a: NDArray[Any], b: NDArray[Any]) -> NDArray[Any]:
    sim: NDArray[Any] = a @ b.T
    return 1.0 - np.clip(sim, -1.0, 1.0)


def cluster(
    embeddings: NDArray[Any],
    max_speakers: int = MAX_SPEAKERS,
    merge_distance: float = MERGE_DISTANCE,
) -> tuple[list[int], NDArray[Any]]:
    """Average-linkage agglomerative clustering; deterministic tie-break."""
    n = len(embeddings)
    groups: dict[int, list[int]] = {i: [i] for i in range(n)}
    dist = _cosine_dist(embeddings, embeddings)
    while len(groups) > 1:
        keys = sorted(groups)
        best = None
        for x in range(len(keys)):
            for y in range(x + 1, len(keys)):
                i, j = keys[x], keys[y]
                gi, gj = groups[i], groups[j]
                d = float(np.mean([dist[a, b] for a in gi for b in gj]))
                if best is None or d < best[0] - 1e-12:
                    best = (d, i, j)
        assert best is not None
        d, i, j = best
        if d >= merge_distance or len(groups) <= max_speakers and len(groups) == 1:
            break
        groups[i] = groups[i] + groups.pop(j)
    # label by first appearance in transcript order
    ordered = sorted(groups.values(), key=min)
    labels = [0] * n
    for idx, members in enumerate(ordered):
        for m in members:
            labels[m] = idx
    centres = np.array(
        [embeddings[[m for m in members]].mean(axis=0) for members in ordered]
    )
    return labels, centres


def silhouette(embeddings: NDArray[Any], labels: Sequence[int]) -> float:
    """Mean silhouette over sentence embeddings; 0.0 when fewer than 2 labels."""
    n = len(embeddings)
    uniq = sorted(set(labels))
    if len(uniq) < 2 or n < 2:
        return 0.0
    dist = _cosine_dist(embeddings, embeddings)
    scores = []
    for i in range(n):
        own = [j for j in range(n) if labels[j] == labels[i] and j != i]
        if not own:
            scores.append(0.0)
            continue
        a = float(np.mean([dist[i, j] for j in own]))
        b = min(
            float(np.mean([dist[i, j] for j in range(n) if labels[j] == other]))
            for other in uniq
            if other != labels[i]
        )
        scores.append((b - a) / max(a, b) if max(a, b) > 0 else 0.0)
    return float(np.mean(scores))


# ------------------------------------------------------------------- smoothing


def viterbi(
    labels: Sequence[str], embeddings: NDArray[Any], penalty: float = SWITCH_PENALTY
) -> list[str]:
    """One pass: penalise speaker switches, keep genuine turns.

    Emission cost is ``log(1 + cosine distance to the label centroid)``; a switch
    costs ``penalty``. Recomputed centroids after each pass, run once.
    """
    states = sorted(set(labels))
    n, k = len(labels), len(states)
    if k < 2:
        return list(labels)
    embs = embeddings / np.maximum(
        np.linalg.norm(embeddings, axis=1, keepdims=True), 1e-9
    )
    cents = np.array(
        [embs[[i for i in range(n) if labels[i] == s]].mean(axis=0) for s in states]
    )
    emit = np.array(
        [[np.log1p(float(1 - embs[i] @ cents[j])) for j in range(k)] for i in range(n)]
    )
    cost = emit[0].copy()
    back = np.zeros((n, k), int)
    for i in range(1, n):
        new = np.full(k, np.inf)
        arg = np.zeros(k, int)
        for j in range(k):
            for jj in range(k):
                c = cost[jj] + (penalty if jj != j else 0.0)
                if c < new[j]:
                    new[j], arg[j] = c, jj
        cost = new + emit[i]
        back[i] = arg
    path = [int(np.argmin(cost))]
    for i in range(n - 1, 0, -1):
        path.append(back[i][path[-1]])
    path.reverse()
    return [states[p] for p in path]


# ------------------------------------------------------------------ assembling


def diarize(
    sentence_embeddings: Sequence[NDArray[Any] | None],
    sentences: Sequence[str],
    max_speakers: int = MAX_SPEAKERS,
    merge_distance: float = MERGE_DISTANCE,
    silhouette_min: float = SILHOUETTE_MIN,
    switch_penalty: float = SWITCH_PENALTY,
) -> Diarization:
    """Label each sentence with a speaker id; degrade to one speaker when unsure."""
    embs: list[NDArray[Any]] = []
    valid: list[int] = []
    for i, e in enumerate(sentence_embeddings):
        if e is not None and len(e):
            embs.append(
                np.asarray(e, dtype=float) / max(float(np.linalg.norm(e)), 1e-9)
            )
            valid.append(i)
    limitations: list[str] = []
    if len(valid) < 2:
        sil = None
        method = "single"
        labels = ["S0"] * len(sentences)
        limitations.append("too few usable embeddings")
    else:
        mat = np.array(embs)
        raw, _ = cluster(mat, max_speakers=max_speakers, merge_distance=merge_distance)
        sil = silhouette(mat, raw)
        if sil < silhouette_min:
            method = "single"
            labels = ["S0"] * len(sentences)
            limitations.append(
                f"silhouette {sil:.2f} < {silhouette_min:.2f}: one voice assumed"
            )
        else:
            method = "mfcc"
            names = [f"S{x}" for x in raw]
            smoothed = viterbi(names, mat, penalty=switch_penalty)
            labels = ["S0"] * len(sentences)
            for pos, sent_i in enumerate(valid):
                labels[sent_i] = smoothed[pos]
            # inherit neighbour for sentences without an embedding
            last = "S0"
            for i in range(len(labels)):
                if i in valid:
                    last = labels[i]
                else:
                    labels[i] = last
    out_sentences: list[Sentence] = [
        {"i": i, "text": t, "speaker_id": labels[i]} for i, t in enumerate(sentences)
    ]
    speakers: list[Speaker] = []
    for name in sorted(set(labels)):
        mine = [s for s in out_sentences if s["speaker_id"] == name]
        questions = sum(1 for s in mine if s["text"].rstrip().endswith("?"))
        speakers.append(
            {
                "id": name,
                "sentences": len(mine),
                "speech_s": 0.0,
                "question_rate": questions / len(mine) if mine else 0.0,
                "is_host": False,
            }
        )
    return {
        "version": 1,
        "method": method,
        "speakers": speakers,
        "silhouette": sil,
        "sentences": out_sentences,
        "limitations": limitations,
    }


def detect_host(
    speakers: list[Speaker], sentence_count: int | None = None
) -> list[Speaker]:
    """Mark the host from question rate; abstains rather than guesses."""
    out: list[Speaker] = [s.copy() for s in speakers]
    total = sum(s["sentences"] for s in out)
    questions = sum(round(s["question_rate"] * s["sentences"]) for s in out)
    if len(out) < 2 or total < 3 or questions < 3:
        return out
    ranked = sorted(out, key=lambda s: s["question_rate"], reverse=True)
    top, second = ranked[0], ranked[1]
    if (
        top["question_rate"] >= 0.20
        and top["question_rate"] >= 2.0 * second["question_rate"]
    ):
        top["is_host"] = True
    return out
