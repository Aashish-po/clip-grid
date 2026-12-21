"""A record of what the AI was used for: one row per call, with the tokens it took.

Nothing is charged for and nothing is limited here. The AI key belongs to whoever runs this server, and their AI
service bills them directly; this is only so they (and each user) can see where the tokens went."""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa

from . import ai, ctx, db

_where = threading.local()
_brief: dict[
    str, tuple[float, dict[str, Any]]
] = {}  # user -> (when, summary). Dropped on next AI call.


def set_context(creator: Any = None, where: str | None = None) -> None:
    """Which creator and video the AI calls on this thread are for, until changed."""
    _where.creator, _where.where = creator, where


def uid() -> str | None:
    """The user this thread works for, or None outside a request or job."""
    return ctx.uid_or_none()


def record(tokens_in: int, tokens_out: int, purpose: str) -> None:
    uid = ctx.uid_or_none()
    if not uid:
        return
    with db.engine.begin() as c:
        c.execute(
            db.usage.insert().values(
                user_id=uid,
                t=time.time(),
                tokens_in=max(0, int(tokens_in)),
                tokens_out=max(0, int(tokens_out)),
                purpose=purpose[:60],
                creator=getattr(_where, "creator", None),
                place=(getattr(_where, "where", None) or "")[:200],
            )
        )
    _brief.pop(uid, None)
    ctx.bump(uid)


def forget(uid: str) -> None:
    _brief.pop(uid, None)


def forget_all() -> None:
    """The AI settings changed: every page should say so on its next look."""
    _brief.clear()


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _tokens() -> sa.ColumnElement[int]:
    return db.usage.c.tokens_in + db.usage.c.tokens_out


def _midnight(now: float | None = None) -> float:
    t = time.time() if now is None else now
    return time.mktime(time.localtime(t)[:3] + (0, 0, 0, 0, 0, -1))


def spent_today(uid: str | None = None) -> int:
    """Tokens this user has spent since midnight (0 with no user or nothing recorded)."""
    uid = uid or ctx.uid_or_none()
    if not uid:
        return 0
    u = db.usage.c
    with db.engine.connect() as c:
        return int(
            c.execute(
                sa.select(sa.func.coalesce(sa.func.sum(_tokens()), 0)).where(
                    u.user_id == uid, u.t >= _midnight()
                )
            ).scalar()
            or 0
        )


def spent_for_video(place: str) -> int:
    """Tokens spent on one video, matched by the usage record's place (its title) for this user."""
    uid = ctx.uid_or_none()
    if not place or not uid:
        return 0
    u = db.usage.c
    with db.engine.connect() as c:
        return int(
            c.execute(
                sa.select(sa.func.coalesce(sa.func.sum(_tokens()), 0)).where(
                    u.user_id == uid, u.place == place[:200]
                )
            ).scalar()
            or 0
        )


def allows(
    uid: str | None,
    tokens: int,
    video_budget: int = 0,
    day_budget: int = 0,
) -> bool:
    """May this user spend `tokens` more? A budget of 0 means unlimited.

    A rough call cost is checked *before* the call, so a job with a 1,000-token
    budget never spends 1,001: the call that would cross the line is skipped."""
    if video_budget <= 0 and day_budget <= 0:
        return True
    uid = uid or ctx.uid_or_none()
    if not uid:
        return True
    need = max(0, int(tokens))
    if day_budget > 0 and spent_today(uid) + need > day_budget:
        return False
    if video_budget > 0:
        where = getattr(_where, "where", None) or ""
        if spent_for_video(where) + need > video_budget:
            return False
    return True


def brief() -> dict[str, Any]:
    """The few numbers every page shows. Counted at most every ten seconds per user."""
    uid, now = ctx.uid(), time.time()
    got = _brief.get(uid)
    if got and now - got[0] < 10:
        return dict(got[1])
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    u = db.usage.c
    with db.engine.connect() as c:
        today = c.execute(
            sa.select(
                sa.func.count(), sa.func.coalesce(sa.func.sum(_tokens()), 0)
            ).where(u.user_id == uid, u.t >= midnight)
        ).one()
    out: dict[str, Any] = {
        "ready": ai.ready(),
        "provider": ai.label(),
        "model": (ai.models() or [""])[0],
        "today_calls": int(today[0]),
        "today_tokens": int(today[1]),
        "problem": ai.problem["text"]
        if ai.problem["text"] and now - ai.problem["at"] < 6 * 3600
        else "",
    }
    _brief[uid] = (now, out)
    return dict(out)


def summary(creator_names: Mapping[Any, str]) -> dict[str, Any]:
    """Everything the AI usage page shows, for the signed-in user."""
    uid, now = ctx.uid(), time.time()
    u = db.usage.c
    with db.engine.connect() as c:
        totals = c.execute(
            sa.select(
                sa.func.count(), sa.func.coalesce(sa.func.sum(_tokens()), 0)
            ).where(u.user_id == uid)
        ).one()
        by_purpose: list[list[Any]] = [
            [r[0], int(r[1] or 0), r[2]]
            for r in c.execute(
                sa.select(u.purpose, sa.func.sum(_tokens()), sa.func.count())
                .where(u.user_id == uid)
                .group_by(u.purpose)
                .order_by(sa.func.sum(_tokens()).desc())
            )
        ]
        by_creator: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for r in c.execute(
            sa.select(u.creator, sa.func.sum(_tokens()), sa.func.count())
            .where(u.user_id == uid)
            .group_by(u.creator)
        ):
            key = creator_names.get(r[0], "No creator") if r[0] else "No creator"
            by_creator[key][0] += int(r[1] or 0)
            by_creator[key][1] += int(r[2] or 0)
        days = [_day(now - 86400 * i) for i in range(29, -1, -1)]
        daily: dict[str, list[int]] = {d: [0, 0] for d in days}
        for r in c.execute(
            sa.select(u.t, u.tokens_in, u.tokens_out).where(
                u.user_id == uid, u.t >= now - 31 * 86400
            )
        ):
            day_key = _day(float(r[0]))
            if day_key in daily:
                daily[day_key][0] += int(r[1]) + int(r[2])
                daily[day_key][1] += 1
        recent: list[dict[str, Any]] = [
            {
                "t": r.t,
                "tokens": int(r.tokens_in) + int(r.tokens_out),
                "purpose": r.purpose,
                "where": r.place,
                "creator_name": creator_names.get(r.creator, "") if r.creator else "",
            }
            for r in c.execute(
                sa.select(db.usage)
                .where(u.user_id == uid)
                .order_by(u.t.desc())
                .limit(60)
            )
        ]
    return {
        **brief(),
        "calls_total": int(totals[0]),
        "tokens_total": int(totals[1]),
        "daily": [
            {"day": d, "tokens": daily[d][0], "calls": daily[d][1]} for d in days
        ],
        "by_purpose": by_purpose,
        "by_creator": sorted(
            ((k, v[0], v[1]) for k, v in by_creator.items()), key=lambda x: -x[1]
        ),
        "recent": recent,
    }
