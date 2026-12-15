"""Decide how much control a creator can delegate over publishing.

Source rights and platform rules cap autonomy before individual post checks run.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class Level(IntEnum):
    L0 = 0
    L1 = 1
    L2 = 2
    L3 = 3


class Rights(IntEnum):
    OWNED = 0
    AUTHORIZED = 1
    UNVERIFIED = 2


MAX_LEVEL = Level.L3


# Maximum automation level allowed per (rights, platform).
_RIGHTS_CAP: dict[tuple[Rights, str], Level] = {
    (Rights.OWNED, "tiktok"): Level.L1,
    (Rights.OWNED, "instagram"): Level.L2,
    (Rights.OWNED, "facebook"): Level.L2,
    (Rights.OWNED, "youtube"): Level.L3,
    (Rights.AUTHORIZED, "youtube"): Level.L1,
    (Rights.AUTHORIZED, "instagram"): Level.L1,
    (Rights.AUTHORIZED, "facebook"): Level.L1,
    (Rights.AUTHORIZED, "tiktok"): Level.L0,
}


def max_level(rights: Rights, platform: str) -> Level:
    platform = (platform or "").lower()
    return _RIGHTS_CAP.get(
        (rights, platform), Level.L0 if rights != Rights.OWNED else Level.L2
    )


def clamp_level(req: Level, rights: Rights, platform: str) -> Level:
    cap = max_level(rights, platform)
    return min(req, cap)


@dataclass
class Decision:
    allowed: bool
    reason: str
    level: Level = Level.L0


def check_post(
    rights: Rights,
    platform: str,
    requested_level: Level,
    kill_switch: bool = False,
    quiet_hours: bool = False,
    daily_count: int = 0,
    daily_cap: int | None = 3,
    since_last_post_min: float = 9999.0,
    min_spacing_min: int = 120,
    score: float = 0.0,
    min_score: float = 0.0,
    duplicate: bool = False,
    allow_below_minimum: bool = False,
) -> Decision:
    max_level(rights, platform)
    final_level = clamp_level(requested_level, rights, platform)

    if kill_switch:
        return Decision(False, "kill switch active", final_level)
    if daily_cap is not None and daily_count >= daily_cap:
        return Decision(False, "daily cap reached", final_level)
    if since_last_post_min < min_spacing_min:
        return Decision(False, "posting too soon", final_level)
    if quiet_hours:
        return Decision(False, "quiet hours", final_level)
    if score < min_score and not allow_below_minimum:
        return Decision(False, "score below minimum", final_level)
    if duplicate:
        return Decision(False, "duplicate content", final_level)

    return Decision(True, "ok", final_level)
