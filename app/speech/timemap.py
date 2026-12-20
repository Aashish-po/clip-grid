"""Source-to-output time mapping for the tight edit .

Both directions are monotone. A time inside a dropped range has no output
image, so ``out_of`` returns the start of the next kept piece.
"""

from __future__ import annotations

import bisect


class TimeMap:
    def __init__(self, pieces: list[tuple[float, float]], src_duration: float) -> None:
        prev_b = 0.0
        for a, b in pieces:
            if not (a < b):
                raise ValueError(f"piece ({a}, {b}) must have a < b")
            if a < prev_b:
                raise ValueError(
                    f"piece ({a}, {b}) overlaps or precedes the previous one"
                )
            prev_b = b
        if pieces and pieces[-1][1] > src_duration:
            raise ValueError("a piece extends past src_duration")
        self.pieces = pieces
        self.src_duration = src_duration
        self._src_starts = [a for a, _ in pieces]
        self._out_starts = []
        total = 0.0
        for a, b in pieces:
            self._out_starts.append(total)
            total += b - a
        self.out_duration = total
        self.removed_s = src_duration - total

    def out_of(self, t: float) -> float:
        """Source seconds -> output seconds."""
        if not self.pieces:
            return 0.0
        i = bisect.bisect_right(self._src_starts, t) - 1
        if i < 0:
            return 0.0
        a, b = self.pieces[i]
        if t > b:
            # inside a dropped range: the start of the next kept piece
            return self._out_starts[i] + (b - a)
        return self._out_starts[i] + (t - a)

    def src_of(self, u: float) -> float:
        """Output seconds -> source seconds (inverse of out_of on kept ranges)."""
        if not self.pieces:
            return 0.0
        i = bisect.bisect_right(self._out_starts, u) - 1
        i = max(0, min(i, len(self.pieces) - 1))
        a, _b = self.pieces[i]
        return a + (u - self._out_starts[i])
