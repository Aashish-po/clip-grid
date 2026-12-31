"""Per-key rate limit, concurrency cap and monthly credit counter.

Check order (fixed, tested, cheapest first):

1. authenticate      -> 401 invalid_key
2. scope check       -> 403 insufficient_scope
3. request rate      -> 429 rate_limited
4. concurrency       -> 403 concurrency_cap
5. monthly credit    -> 403 monthly_credit_cap
6. per-call ceiling  -> 403 spend_ceiling_exceeded   (applied by MCP/tools layer)

Plan/cap failures return 403 with a machine-readable code and reset_at;
request rate returns 429 (genuinely transient) with retry_after.
"""

from __future__ import annotations

import datetime
import logging
import math
import threading
import time
from typing import Protocol

from pydantic import BaseModel

from .. import config, ctx

logger = logging.getLogger(__name__)

RATE_WINDOW_S = 60.0
_RATE_EPS = 1e-9


class UsageSnapshot(BaseModel):
    """Single source of truth shared by enforcement and GET /api/v1/usage."""

    requests_used: int
    requests_remaining: int | None  # None = unlimited
    requests_reset_at: str | None = None
    credits_used: int
    credits_remaining: int | None  # None = unlimited
    credits_reset_at: str | None = None
    in_flight_jobs: int
    concurrency_cap: int | None  # None = unlimited


class QuotaStore(Protocol):
    """Backend interface for quota counters (in-process now, Redis later)."""

    def check_and_increment_rate(
        self,
        key: str,
        limit: int,
        now: float,
        window_s: float,
        *,
        consume: bool = True,
    ) -> tuple[int, int | None]:
        raise NotImplementedError

    def get_credit(self, user_id: str, period: int) -> int:
        raise NotImplementedError

    def add_credit(self, user_id: str, period: int, amount: int) -> int:
        raise NotImplementedError

    def try_reserve_credit(
        self, user_id: str, period: int, amount: int, cap: int
    ) -> tuple[bool, int]:
        raise NotImplementedError

    def release_credit(self, user_id: str, period: int, amount: int) -> int:
        raise NotImplementedError

    def prune_credits(self, user_id: str, before_period: int) -> None:
        raise NotImplementedError

    def reset_all(self) -> None:
        raise NotImplementedError


class InProcessQuotaStore:
    """Thread-safe in-process QuotaStore using O(1) memory per key.

    Rate limiting uses two fixed windows (current and previous) with the
    previous window weighted by the remaining fraction of the current window.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # "rl:{key_id}" -> (curr_win, curr_count, prev_win, prev_count)
        self._windows: dict[str, tuple[int, int, int, int]] = {}
        # (user_id, period_yyyymm) -> used monthly credits
        self._monthly_credit: dict[tuple[str, int], int] = {}

    def check_and_increment_rate(
        self,
        key: str,
        limit: int,
        now: float,
        window_s: float,
        *,
        consume: bool = True,
    ) -> tuple[int, int | None]:
        if limit <= 0:
            return 0, None

        curr_win = int(now // window_s)
        elapsed_frac = (now - curr_win * window_s) / window_s
        remaining_s = (curr_win + 1) * window_s - now

        with self._lock:
            c_win, c_cnt, p_win, p_cnt = self._advance_windows(
                self._windows.get(key), curr_win
            )
            prev_effective = p_cnt if p_win == curr_win - 1 else 0
            weighted = prev_effective * (1.0 - elapsed_frac) + c_cnt

            if weighted + _RATE_EPS >= limit:
                self._windows[key] = (c_win, c_cnt, p_win, p_cnt)
                retry = _retry_after_seconds(
                    prev_effective, c_cnt, limit, window_s, remaining_s
                )
                return math.floor(weighted + _RATE_EPS), retry

            if not consume:
                self._windows[key] = (c_win, c_cnt, p_win, p_cnt)
                return math.floor(weighted + _RATE_EPS), None

            c_cnt += 1
            self._windows[key] = (c_win, c_cnt, p_win, p_cnt)
            new_weighted = prev_effective * (1.0 - elapsed_frac) + c_cnt
            return math.floor(new_weighted + _RATE_EPS), None

    @staticmethod
    def _advance_windows(
        entry: tuple[int, int, int, int] | None,
        curr_win: int,
    ) -> tuple[int, int, int, int]:
        if entry is None:
            return curr_win, 0, curr_win - 1, 0
        c_win, c_cnt, p_win, p_cnt = entry
        if c_win == curr_win:
            return c_win, c_cnt, p_win, p_cnt
        if c_win == curr_win - 1:
            return curr_win, 0, c_win, c_cnt
        return curr_win, 0, curr_win - 1, 0

    def get_credit(self, user_id: str, period: int) -> int:
        with self._lock:
            return self._monthly_credit.get((user_id, period), 0)

    def add_credit(self, user_id: str, period: int, amount: int) -> int:
        with self._lock:
            k = (user_id, period)
            val = self._monthly_credit.get(k, 0) + amount
            self._monthly_credit[k] = val
            return val

    def try_reserve_credit(
        self, user_id: str, period: int, amount: int, cap: int
    ) -> tuple[bool, int]:
        with self._lock:
            k = (user_id, period)
            current = self._monthly_credit.get(k, 0)
            if cap > 0 and current + amount > cap:
                return False, current
            updated = current + amount
            self._monthly_credit[k] = updated
            return True, updated

    def release_credit(self, user_id: str, period: int, amount: int) -> int:
        with self._lock:
            k = (user_id, period)
            val = max(0, self._monthly_credit.get(k, 0) - amount)
            self._monthly_credit[k] = val
            return val

    def prune_credits(self, user_id: str, before_period: int) -> None:
        with self._lock:
            stale = [
                k
                for k in self._monthly_credit
                if k[0] == user_id and k[1] < before_period
            ]
            for k in stale:
                del self._monthly_credit[k]

    def reset_all(self) -> None:
        with self._lock:
            self._windows.clear()
            self._monthly_credit.clear()


def _retry_after_seconds(
    prev_effective: int,
    curr_count: int,
    limit: int,
    window_s: float,
    remaining_s: float,
) -> int:
    """Estimate seconds until a weighted two-window counter drops below limit."""
    if prev_effective <= 0:
        return max(1, math.ceil(remaining_s))
    allowed_prev = limit - curr_count
    if allowed_prev <= 0:
        return max(1, math.ceil(remaining_s))
    rem_target = (allowed_prev / prev_effective) * window_s
    wait = remaining_s - rem_target
    return max(1, math.ceil(wait))


_store: QuotaStore = InProcessQuotaStore()


def _now() -> float:
    return time.time()


def format_reset_at(ts: float) -> str:
    """Format a POSIX timestamp as RFC 3339 UTC."""
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def rate_reset_at(now: float | None = None) -> str:
    """RFC 3339 UTC timestamp for the end of the current fixed rate window."""
    ts = _now() if now is None else now
    curr_win = int(ts // RATE_WINDOW_S)
    return format_reset_at((curr_win + 1) * RATE_WINDOW_S)


def sliding_rate(
    key_id: str, rate_per_min: int, *, consume: bool = True
) -> tuple[int, int | None]:
    """Sliding-window rate check over two fixed windows.

    Returns (used_in_window, retry_after_seconds) where retry_after is None
    when under the limit. Memory is O(1) per key.
    """
    return _store.check_and_increment_rate(
        f"rl:{key_id}",
        rate_per_min,
        _now(),
        RATE_WINDOW_S,
        consume=consume,
    )


def _monthly_bounds_utc(now: float | None = None) -> tuple[int, float, float]:
    """Return (period_yyyymm, period_start_ts, next_period_start_ts) in UTC."""
    ts = _now() if now is None else now
    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.UTC)
    period_id = dt.year * 100 + dt.month
    start = datetime.datetime(dt.year, dt.month, 1, 0, 0, 0, tzinfo=datetime.UTC)
    if dt.month == 12:
        nxt = datetime.datetime(dt.year + 1, 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
    else:
        nxt = datetime.datetime(dt.year, dt.month + 1, 1, 0, 0, 0, tzinfo=datetime.UTC)
    return period_id, start.timestamp(), nxt.timestamp()


def _monthly_period_id() -> int:
    period_id, _start, _reset = _monthly_bounds_utc()
    return period_id


def monthly_counter(uid: str, cap: int) -> tuple[int, float | None]:
    """Materialised monthly credit counter per user per UTC calendar month.

    Returns (used, reset_at_ts) where reset_at_ts is None when unlimited.
    """
    period_id, _start, reset = _monthly_bounds_utc()
    used = _store.get_credit(uid, period_id)
    if cap <= 0:
        return used, None
    return used, reset


def charge_credit(uid: str, amount: int) -> None:
    """Increment the monthly counter (success path, after work settled)."""
    if amount <= 0:
        return
    _store.add_credit(uid, _monthly_period_id(), amount)


def reserve_credit(uid: str, amount: int, cap: int) -> tuple[bool, int, float | None]:
    """Atomically reserve monthly credits if within cap (<= 0 means unlimited)."""
    period_id, _start, reset = _monthly_bounds_utc()
    if amount <= 0:
        return True, _store.get_credit(uid, period_id), reset if cap > 0 else None
    ok, used = _store.try_reserve_credit(uid, period_id, amount, cap)
    return ok, used, reset if cap > 0 else None


def concurrency_used(uid: str) -> int:
    """Count non-terminal jobs for the key's user (reuses app/jobs semantics)."""
    from .. import jobs as _jobs

    try:
        with ctx.as_user(uid):
            return int(_jobs.busy_count())
    except (AttributeError, KeyError, RuntimeError, ValueError) as exc:
        logger.warning("Failed to read in-flight job count for user %s: %s", uid, exc)
        return 0


def reset_hold(user_id: str, period: int, amount: int) -> None:
    """Release a held credit back to the monthly counter (failure path)."""
    if amount <= 0:
        return
    _store.release_credit(user_id, period, amount)


def reset_period_for(user_id: str) -> None:
    """Clear materialised counters strictly older than the current UTC period."""
    _store.prune_credits(user_id, _monthly_period_id())


def reset_all() -> None:
    """Clear all in-process quota counters (used by tests)."""
    _store.reset_all()


def snapshot(user_id: str, key_id: str | None = None) -> UsageSnapshot:
    """Return a non-mutating snapshot of quota state for user_id (and optional key_id).

    Single source of truth served by GET /api/v1/usage.
    """
    now = _now()
    rate_limit = config.API_RATE_PER_MIN
    if key_id is not None:
        used_req, _retry = _store.check_and_increment_rate(
            f"rl:{key_id}", rate_limit, now, RATE_WINDOW_S, consume=False
        )
    else:
        used_req = 0
    requests_remaining = None if rate_limit <= 0 else max(0, rate_limit - used_req)
    requests_reset_at = rate_reset_at(now)

    cap = config.API_CREDIT_CAP_MONTHLY
    used_credits, reset_ts = monthly_counter(user_id, cap)
    credits_remaining = None if cap <= 0 else max(0, cap - used_credits)
    credits_reset_at = format_reset_at(reset_ts) if reset_ts is not None else None

    in_flight = concurrency_used(user_id)
    concurrency_cap = config.API_CONCURRENCY or None

    return UsageSnapshot(
        requests_used=int(used_req),
        requests_remaining=requests_remaining,
        requests_reset_at=requests_reset_at,
        credits_used=int(used_credits),
        credits_remaining=credits_remaining,
        credits_reset_at=credits_reset_at,
        in_flight_jobs=int(in_flight),
        concurrency_cap=concurrency_cap,
    )
