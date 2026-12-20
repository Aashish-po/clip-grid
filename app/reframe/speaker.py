"""Active-speaker inference from mouth motion .

Mouth motion is the mean absolute frame difference in the lower third of a face
box minus 0.8x the same measure on a forehead patch, so a pan or shake (which
moves both) does not make every face look active. A hysteresis state machine
then decides who owns the camera. This is mouth motion, not voice: a silent
listener who moves their mouth can steal the camera, which is why the ratio and
the hold-down exist and why the UI must not call it voice detection.
"""

from __future__ import annotations

from collections import deque


def mouth_score(lower_third: float, forehead: float, reference: float = 0.8) -> float:
    """Motion inside the mouth region, with the reference patch subtracted."""
    return lower_third - reference * forehead


class BoxMean:
    """Box filter over the last ``seconds`` of samples."""

    def __init__(self, fps: float, seconds: float) -> None:
        self._window: deque[float] = deque(maxlen=max(1, round(fps * seconds)))

    def push(self, value: float) -> float:
        self._window.append(value)
        return sum(self._window) / len(self._window)


class SpeakerSelector:
    """Hysteresis over per-face scores; one instance per clip.

    A challenger must beat the incumbent by ``ratio`` (x1.35) plus
    ``margin`` (0.003) for ``sustain`` (0.5 s) to take over. Near an audio
    speaker-change cue the bar drops to x1.05 / 0.15 s. After a switch the
    incumbent is held for ``hold`` (1.5 s), after acquisition for 1.0 s.
    """

    def __init__(
        self, ratio: float = 1.35, margin: float = 0.003, sustain: float = 0.5
    ) -> None:
        self._ratio = ratio
        self._margin = margin
        self._sustain = sustain
        self._current: str | None = None
        self._acquired_at = 0.0
        self._challenger: str | None = None
        self._challenger_since = 0.0

    def _hold(self, t: float) -> bool:
        need = 1.5 if self._switched else 1.0
        return t - self._acquired_at < need

    _switched = False

    def update(
        self, t: float, scores: dict[str, float], audio_cue: bool = False
    ) -> str | None:
        if not scores:
            return self._current
        best = max(scores, key=lambda k: scores[k])
        if self._current is None:
            self._current = best
            self._acquired_at = t
            return self._current
        if best == self._current:
            self._challenger = None
            return self._current

        cur = scores.get(self._current, 0.0)
        ratio = 1.05 if audio_cue else self._ratio
        sustain = 0.15 if audio_cue else self._sustain
        if scores[best] > cur * ratio + self._margin:
            if self._challenger != best:
                self._challenger, self._challenger_since = best, t
            elif t - self._challenger_since >= sustain and not self._hold(t):
                self._current = best
                self._acquired_at = t
                self._switched = True
                self._challenger = None
        else:
            self._challenger = None
        return self._current
