"""Greedy face identity association across frames .

A box is (x, y, w, h) in source pixels. Tracks expire after ``timeout`` seconds
without a match, so a face occluded briefly keeps its id while one after a gap
gets a new id. Association is IoU or centre distance, so two crossing faces keep
their ids: the closer predicted centre wins.
"""

from __future__ import annotations

from dataclasses import dataclass, field

Box = tuple[float, float, float, float]


@dataclass
class Track:
    id: int
    box: Box
    last_t: float
    history: list[tuple[float, Box]] = field(default_factory=list)


def _iou(a: Box, b: Box) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _centre(box: Box) -> tuple[float, float]:
    return box[0] + box[2] / 2, box[1] + box[3] / 2


class Tracker:
    """Associates detections to tracks; one instance per shot."""

    def __init__(self, timeout: float = 0.5, iou_min: float = 0.25) -> None:
        self._timeout = timeout
        self._iou_min = iou_min
        self._tracks: dict[int, Track] = {}
        self._next_id = 0

    def tracks(self) -> list[Track]:
        return list(self._tracks.values())

    def reset(self) -> None:
        self._tracks.clear()

    def update(self, t: float, boxes: list[Box]) -> dict[int, Box]:
        """Match this frame's boxes; returns track id -> box."""
        for tid in [
            k for k, tr in self._tracks.items() if t - tr.last_t > self._timeout
        ]:
            del self._tracks[tid]

        pairs = []
        for tid, tr in self._tracks.items():
            tx, ty = _centre(tr.box)
            for i, box in enumerate(boxes):
                bx, by = _centre(box)
                dist = ((tx - bx) ** 2 + (ty - by) ** 2) ** 0.5
                if _iou(tr.box, box) > self._iou_min or dist < 0.5 * box[2]:
                    pairs.append((_iou(tr.box, box), -dist, tid, i))
        pairs.sort(reverse=True)

        taken_tracks: set[int] = set()
        taken_boxes: set[int] = set()
        out: dict[int, Box] = {}
        for _, __, tid, i in pairs:
            if tid in taken_tracks or i in taken_boxes:
                continue
            taken_tracks.add(tid)
            taken_boxes.add(i)
            tr = self._tracks[tid]
            tr.box = boxes[i]
            tr.last_t = t
            tr.history.append((t, boxes[i]))
            out[tid] = boxes[i]

        for i, box in enumerate(boxes):
            if i in taken_boxes:
                continue
            tid = self._next_id
            self._next_id += 1
            self._tracks[tid] = Track(tid, box, t, [(t, box)])
            out[tid] = box
        return out
