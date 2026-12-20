"""Virtual camera: dead zone, pre-smoothing, critically damped spring ."""

from __future__ import annotations

from collections import deque


def median3(values: list[float]) -> float:
    return sorted(values)[len(values) // 2]


class BoxSmoother:
    """0.2 s median then 0.2 s box filter: kills tracker noise before the spring."""

    def __init__(self, fps: float) -> None:
        n = max(1, round(0.2 * fps))
        self._raw: deque[float] = deque(maxlen=n)
        self._box: deque[float] = deque(maxlen=n)

    def push(self, value: float) -> float:
        self._raw.append(value)
        self._box.append(median3(list(self._raw)))
        return sum(self._box) / len(self._box)


class DeadZone:
    """The camera does not move while the target stays inside the zone."""

    def __init__(self, half_width: float, half_height: float) -> None:
        self.half_width = half_width
        self.half_height = half_height
        self.cx = 0.0
        self.cy = 0.0

    def apply(self, tx: float, ty: float) -> tuple[float, float]:
        dx, dy = tx - self.cx, ty - self.cy
        if abs(dx) > self.half_width:
            self.cx = tx - self.half_width * (1 if dx > 0 else -1)
        if abs(dy) > self.half_height:
            self.cy = ty - self.half_height * (1 if dy > 0 else -1)
        return self.cx, self.cy


class Spring:
    """Critically damped spring: a = -w^2 (c - g) - 2 w v, fixed substeps."""

    def __init__(self, hz: float = 1.1, fps: float = 30.0) -> None:
        # 1.1 Hz is the smallest round default that settles 2% within 1 s (RF-05);
        # 0.75 Hz as sketched in the plan takes ~1.6 s.
        self.omega = 2 * 3.141592653589793 * hz
        self.dt = min(1.0 / fps, 1.0 / 60)
        self.pos = 0.0
        self.vel = 0.0

    def step(self, target: float) -> float:
        w = self.omega
        for _ in range(max(1, round((1.0 / 30) / self.dt))):
            a = -w * w * (self.pos - target) - 2 * w * self.vel
            self.vel += a * self.dt
            self.pos += self.vel * self.dt
        return self.pos

    def cut(self, target: float) -> float:
        self.pos = target
        self.vel = 0.0
        return self.pos


def max_zoom(crop_height: float, floor: float = 1.0, ceiling: float = 1.4) -> float:
    """Resolution-bound zoom cap: beyond it the output upscales and softens."""
    return max(floor, min(ceiling, crop_height / 873))
