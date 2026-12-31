"""Auth and guards for the /api/v1 surface: bearer keys, scopes, quotas .

One enforcement path for keys and MCP tokens: both resolve to (user_id, scopes)
before a route runs.

Fixed check order (cheapest first, tested):
    1. authenticate   -> 401 invalid_key
    2. scope          -> 403 insufficient_scope
    3. request rate   -> 429 rate_limited
    4. concurrency    -> 403 concurrency_cap   (mutating routes)
    5. monthly credit -> 403 monthly_credit_cap
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Request

from .. import config, ctx
from . import errors, keys, quotas

_CONCURRENCY_RETRY_S = 30


class KeyPrincipal:
    """The resolved caller: user, key row and granted scopes."""

    def __init__(self, key_row: dict[str, Any]) -> None:
        self.key_id: str = key_row["id"]
        self.user_id: str = key_row["user_id"]
        raw = key_row.get("scopes") or '["read"]'
        try:
            self.scopes: set[str] = set(json.loads(raw))
        except ValueError:
            self.scopes = {"read"}

    def has(self, scope: str) -> bool:
        if "admin" in self.scopes:
            return True
        return scope in self.scopes


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() == "bearer" and token.strip():
        return token.strip()
    xkey = (request.headers.get("x-api-key") or "").strip()
    if xkey:
        return xkey
    return None


async def principal(request: Request) -> KeyPrincipal:
    """Resolve the bearer credential. Rejects cookie+bearer mixes."""
    token = _bearer_token(request)
    if token is None:
        raise errors.invalid_key("Send the key as 'Authorization: Bearer <key>'.")
    if request.cookies.get("clipgrid_session"):
        # Bearer and cookie are mutually exclusive: a stolen key combined with
        # a victim's cookie must not pass (plan 07, security model 4.6.5).
        raise errors.invalid_key("Use either a session cookie or an API key, not both.")
    row = keys.verify(token)
    if row is None:
        raise errors.invalid_key()
    now = time.time()
    keys.touch(row["id"], now)
    return KeyPrincipal(row)


Principal = Annotated[KeyPrincipal, Depends(principal)]


def require_scope(
    scope: str,
) -> Callable[[Principal], Coroutine[Any, Any, KeyPrincipal]]:
    """Route-level scope guard. Scope is checked per route, not per key."""

    async def _guard(p: Principal) -> KeyPrincipal:
        if not p.has(scope):
            raise errors.insufficient_scope(scope)
        return p

    return _guard


def rate_guard(p: Principal) -> KeyPrincipal:
    """Per-key request rate (429, transient). Called after the scope check."""
    _used, retry = quotas.sliding_rate(p.key_id, config.API_RATE_PER_MIN)
    if retry is not None:
        raise errors.rate_limited(retry, reset_at=quotas.rate_reset_at())
    return p


RateGuard = Annotated[KeyPrincipal, Depends(rate_guard)]


def write_guard(p: Principal) -> KeyPrincipal:
    """Concurrency cap for mutating routes (403, not 429)."""
    if config.API_CONCURRENCY > 0:
        in_flight = quotas.concurrency_used(p.user_id)
        if in_flight >= config.API_CONCURRENCY:
            raise errors.concurrency_cap(
                retry_after=_CONCURRENCY_RETRY_S,
                reset_at=quotas.format_reset_at(time.time() + _CONCURRENCY_RETRY_S),
            )
    return p


WriteGuard = Annotated[KeyPrincipal, Depends(write_guard)]


def monthly_guard(p: Principal) -> KeyPrincipal:
    """Monthly credit cap per user (403, not 429)."""
    cap = config.API_CREDIT_CAP_MONTHLY
    if cap > 0:
        used, reset_at = quotas.monthly_counter(p.user_id, cap)
        if used >= cap and reset_at is not None:
            raise errors.monthly_credit_cap(quotas.format_reset_at(reset_at))
    return p


MonthlyGuard = Annotated[KeyPrincipal, Depends(monthly_guard)]


def quota_guard(scope: str, *, mutating: bool = False) -> Callable[..., Any]:
    """Full /api/v1 guard in fixed order:

    auth -> scope -> rate -> concurrency (if mutating) -> monthly -> ctx bind.
    """

    async def _guard(request: Request) -> KeyPrincipal:
        # 1. authenticate -> 401 invalid_key
        p = await principal(request)
        # 2. scope -> 403 insufficient_scope
        if not p.has(scope):
            raise errors.insufficient_scope(scope)
        # 3. rate -> 429 rate_limited
        rate_guard(p)
        # 4. concurrency -> 403 concurrency_cap (mutating routes)
        if mutating:
            write_guard(p)
        # 5. monthly credit -> 403 monthly_credit_cap
        monthly_guard(p)
        ctx.set_uid(p.user_id)
        return p

    return _guard


def set_context(p: KeyPrincipal) -> KeyPrincipal:
    """Bind the resolved user to ctx so service calls scope by ownership."""
    ctx.set_uid(p.user_id)
    return p


ContextPrincipal = Annotated[KeyPrincipal, Depends(set_context)]
