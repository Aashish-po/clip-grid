"""Circuit breaker + fallback routing for AI provider calls.

Thread-safe (uses threading.Lock since ClipGrid's FastAPI routes are sync).
Three-state breaker: CLOSED -> OPEN -> HALF_OPEN. Per-(provider, model)
isolation so rate limits on a heavy reasoning model don't trip a fast captioning
model on the same provider.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypeVar

import httpx

logger = logging.getLogger("clipgrid.ai.resilience")

T = TypeVar("T")

TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class TransientProviderError(Exception):
    """Raised when an upstream AI provider returns 429/5xx or times out."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class CircuitOpenError(Exception):
    """Raised internally when a circuit is OPEN and recovery cooldown has not elapsed."""


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = 3
    recovery_timeout_sec: float = 30.0
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_at: float = 0.0
    _half_open_in_flight: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def before_call(self) -> None:
        with self._lock:
            if self.state == CircuitState.CLOSED:
                return

            if self.state == CircuitState.OPEN:
                elapsed = time.monotonic() - self.opened_at
                if elapsed >= self.recovery_timeout_sec:
                    self.state = CircuitState.HALF_OPEN
                    self._half_open_in_flight = True
                    logger.info(
                        "Circuit [%s] transitioned OPEN -> HALF_OPEN after %.1fs",
                        self.name,
                        elapsed,
                    )
                    return
                raise CircuitOpenError(
                    f"Circuit [{self.name}] is OPEN ({self.recovery_timeout_sec - elapsed:.1f}s remaining)"
                )

            # HALF_OPEN: allow only one probe request through
            if self.state == CircuitState.HALF_OPEN:
                if self._half_open_in_flight:
                    raise CircuitOpenError(
                        f"Circuit [{self.name}] is HALF_OPEN with probe already in flight"
                    )
                self._half_open_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            prev_state = self.state
            self.consecutive_failures = 0
            self.state = CircuitState.CLOSED
            self._half_open_in_flight = False
            if prev_state != CircuitState.CLOSED:
                logger.info(
                    "Circuit [%s] recovered (%s -> CLOSED)",
                    self.name,
                    prev_state.value,
                )

    def record_transient_failure(self, reason: str) -> None:
        with self._lock:
            self.consecutive_failures += 1
            self._half_open_in_flight = False

            if self.state == CircuitState.HALF_OPEN:
                self.state = CircuitState.OPEN
                self.opened_at = time.monotonic()
                logger.warning(
                    "Circuit [%s] probe failed (%s); re-opening for %.0fs",
                    self.name,
                    reason,
                    self.recovery_timeout_sec,
                )
                return

            if self.consecutive_failures >= self.failure_threshold:
                self.state = CircuitState.OPEN
                self.opened_at = time.monotonic()
                logger.warning(
                    "Circuit [%s] tripped OPEN after %d consecutive failures (%s)",
                    self.name,
                    self.consecutive_failures,
                    reason,
                )


class CircuitBreakerRegistry:
    """Process-wide registry keyed by (provider, model) pair."""

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout_sec: float = 30.0,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self._breakers: dict[str, CircuitBreaker] = {}
        self._registry_lock = threading.Lock()

    def get(self, provider: str, model: str) -> CircuitBreaker:
        key = f"{provider}:{model}"
        with self._registry_lock:
            breaker = self._breakers.get(key)
            if breaker is None:
                breaker = CircuitBreaker(
                    name=key,
                    failure_threshold=self.failure_threshold,
                    recovery_timeout_sec=self.recovery_timeout_sec,
                )
                self._breakers[key] = breaker
            return breaker

    def reset_all(self) -> None:
        with self._registry_lock:
            self._breakers.clear()


# Singleton registry imported by app/ai.py
breaker_registry = CircuitBreakerRegistry(
    failure_threshold=3,
    recovery_timeout_sec=30.0,
)


def is_transient_exception(exc: Exception) -> tuple[bool, str]:
    """Classifies whether an exception should trip the breaker and trigger fallback."""
    if isinstance(exc, TransientProviderError):
        return True, f"HTTP {exc.status_code or 'transient'}"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in TRANSIENT_STATUS_CODES:
            return True, f"HTTP {code}"
        return False, f"HTTP {code}"
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError)):
        return True, type(exc).__name__
    return False, type(exc).__name__


async def call_with_circuit_breaker_and_fallback(
    *,
    provider: str,
    primary_model: str,
    fallback_model: str | None,
    invoke_fn: Callable[[str], Coroutine[Any, Any, T]],
    registry: CircuitBreakerRegistry = breaker_registry,
) -> T:
    """
    Executes `invoke_fn(primary_model)` guarded by a circuit breaker.
    If the circuit is OPEN or the primary model fails with a transient 429/5xx/network
    error and `fallback_model` is configured (and distinct), routes to `fallback_model`.
    """
    breaker = registry.get(provider, primary_model)
    can_fallback = bool(fallback_model and fallback_model != primary_model)

    try:
        breaker.before_call()
        result = await invoke_fn(primary_model)
        breaker.record_success()
        return result

    except CircuitOpenError as open_exc:
        if not can_fallback:
            raise TransientProviderError(str(open_exc)) from open_exc
        logger.info(
            "Fast-failing [%s:%s] (circuit OPEN) -> routing to backup model [%s]",
            provider,
            primary_model,
            fallback_model,
        )
        return await invoke_fn(fallback_model)  # type: ignore[arg-type]

    except Exception as exc:
        transient, reason = is_transient_exception(exc)
        if not transient:
            raise

        breaker.record_transient_failure(reason)

        if not can_fallback:
            raise

        logger.warning(
            "Primary model [%s:%s] failed (%s) -> falling back to [%s]",
            provider,
            primary_model,
            reason,
            fallback_model,
        )
        return await invoke_fn(fallback_model)  # type: ignore[arg-type]
