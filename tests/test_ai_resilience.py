"""Unit tests for app/ai_resilience.py - Circuit breaker and fallback routing."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

import httpx

from app.ai_resilience import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    CircuitOpenError,
    CircuitState,
    TransientProviderError,
    breaker_registry,
    call_with_circuit_breaker_and_fallback,
    is_transient_exception,
)


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self) -> None:
        breaker_registry.reset_all()

    def test_initial_state_closed(self) -> None:
        """New circuit breaker starts in CLOSED state."""
        breaker = CircuitBreaker("test")
        self.assertEqual(breaker.state, CircuitState.CLOSED)
        self.assertEqual(breaker.consecutive_failures, 0)

    def test_before_call_closed_allows(self) -> None:
        """before_call() allows calls when CLOSED."""
        breaker = CircuitBreaker("test")
        breaker.before_call()  # Should not raise

    def test_record_success_resets_failures(self) -> None:
        """record_success() resets failure count."""
        breaker = CircuitBreaker("test")
        breaker.consecutive_failures = 3
        breaker.record_success()
        self.assertEqual(breaker.consecutive_failures, 0)
        self.assertEqual(breaker.state, CircuitState.CLOSED)

    def test_record_transient_failure_increments(self) -> None:
        """record_transient_failure() increments failure count."""
        breaker = CircuitBreaker("test", failure_threshold=3)
        breaker.record_transient_failure("timeout")
        self.assertEqual(breaker.consecutive_failures, 1)
        self.assertEqual(breaker.state, CircuitState.CLOSED)

    def test_opens_after_threshold(self) -> None:
        """Circuit opens after reaching failure threshold."""
        breaker = CircuitBreaker("test", failure_threshold=3)
        for _ in range(3):
            breaker.record_transient_failure("timeout")
        self.assertEqual(breaker.state, CircuitState.OPEN)
        self.assertGreater(breaker.opened_at, 0)

    def test_before_call_open_raises(self) -> None:
        """before_call() raises CircuitOpenError when OPEN."""
        breaker = CircuitBreaker("test", failure_threshold=1, recovery_timeout_sec=60)
        breaker.record_transient_failure("timeout")
        with self.assertRaises(CircuitOpenError):
            breaker.before_call()

    def test_half_open_after_recovery_timeout(self) -> None:
        """Circuit transitions to HALF_OPEN after recovery timeout."""
        breaker = CircuitBreaker("test", failure_threshold=1, recovery_timeout_sec=0.01)
        breaker.record_transient_failure("timeout")
        import time

        time.sleep(0.02)
        breaker.before_call()  # Should transition to HALF_OPEN
        self.assertEqual(breaker.state, CircuitState.HALF_OPEN)

    def test_half_open_allows_one_probe(self) -> None:
        """HALF_OPEN allows exactly one probe request."""
        breaker = CircuitBreaker("test", failure_threshold=1, recovery_timeout_sec=0.01)
        breaker.record_transient_failure("timeout")
        import time

        time.sleep(0.02)
        breaker.before_call()  # First probe allowed
        with self.assertRaises(CircuitOpenError):
            breaker.before_call()  # Second probe blocked

    def test_half_open_success_closes(self) -> None:
        """Successful probe in HALF_OPEN closes circuit."""
        breaker = CircuitBreaker("test", failure_threshold=1, recovery_timeout_sec=0.01)
        breaker.record_transient_failure("timeout")
        import time

        time.sleep(0.02)
        breaker.before_call()  # Enter HALF_OPEN
        breaker.record_success()  # Probe succeeds
        self.assertEqual(breaker.state, CircuitState.CLOSED)

    def test_half_open_failure_reopens(self) -> None:
        """Failed probe in HALF_OPEN reopens circuit."""
        breaker = CircuitBreaker("test", failure_threshold=1, recovery_timeout_sec=0.01)
        breaker.record_transient_failure("timeout")
        import time

        time.sleep(0.02)
        breaker.before_call()  # Enter HALF_OPEN
        breaker.record_transient_failure("timeout")  # Probe fails
        self.assertEqual(breaker.state, CircuitState.OPEN)


class CircuitBreakerRegistryTests(unittest.TestCase):
    def test_get_creates_breaker_per_provider_model(self) -> None:
        """Registry creates separate breakers per provider:model."""
        registry = CircuitBreakerRegistry()
        b1 = registry.get("openai", "gpt-4")
        b2 = registry.get("openai", "gpt-3.5")
        b3 = registry.get("anthropic", "claude")
        self.assertIsNot(b1, b2)
        self.assertIsNot(b1, b3)
        self.assertIsNot(b2, b3)

    def test_get_returns_same_breaker(self) -> None:
        """Registry returns same breaker for same provider:model."""
        registry = CircuitBreakerRegistry()
        b1 = registry.get("openai", "gpt-4")
        b2 = registry.get("openai", "gpt-4")
        self.assertIs(b1, b2)

    def test_reset_all_clears_breakers(self) -> None:
        """reset_all() clears all breakers."""
        registry = CircuitBreakerRegistry()
        registry.get("openai", "gpt-4")
        registry.reset_all()
        # Should create new breaker
        b = registry.get("openai", "gpt-4")
        self.assertEqual(b.consecutive_failures, 0)


class IsTransientExceptionTests(unittest.TestCase):
    def test_transient_provider_error(self) -> None:
        """TransientProviderError is transient."""
        exc = TransientProviderError("rate limited", status_code=429)
        transient, reason = is_transient_exception(exc)
        self.assertTrue(transient)
        self.assertIn("429", reason)

    def test_http_status_error_429(self) -> None:
        """HTTP 429 is transient."""
        response = MagicMock(status_code=429)
        exc = httpx.HTTPStatusError(
            "rate limited", request=MagicMock(), response=response
        )
        transient, reason = is_transient_exception(exc)
        self.assertTrue(transient)
        self.assertIn("429", reason)

    def test_http_status_error_500(self) -> None:
        """HTTP 500 is transient."""
        response = MagicMock(status_code=500)
        exc = httpx.HTTPStatusError(
            "server error", request=MagicMock(), response=response
        )
        transient, reason = is_transient_exception(exc)
        self.assertTrue(transient)
        self.assertIn("500", reason)

    def test_http_status_error_400_not_transient(self) -> None:
        """HTTP 400 is not transient."""
        response = MagicMock(status_code=400)
        exc = httpx.HTTPStatusError(
            "bad request", request=MagicMock(), response=response
        )
        transient, reason = is_transient_exception(exc)
        self.assertFalse(transient)
        self.assertIn("400", reason)

    def test_timeout_exception(self) -> None:
        """TimeoutException is transient."""
        exc = httpx.TimeoutException("timeout")
        transient, reason = is_transient_exception(exc)
        self.assertTrue(transient)
        self.assertEqual(reason, "TimeoutException")

    def test_connect_error(self) -> None:
        """ConnectError is transient."""
        exc = httpx.ConnectError("connection failed")
        transient, reason = is_transient_exception(exc)
        self.assertTrue(transient)
        self.assertEqual(reason, "ConnectError")

    def test_other_exception_not_transient(self) -> None:
        """Other exceptions are not transient."""
        exc = ValueError("invalid input")
        transient, reason = is_transient_exception(exc)
        self.assertFalse(transient)
        self.assertEqual(reason, "ValueError")


class CallWithCircuitBreakerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        breaker_registry.reset_all()

    async def test_success_returns_result(self) -> None:
        """Successful call returns result."""

        async def invoke(model: str) -> str:
            return f"result-{model}"

        result = await call_with_circuit_breaker_and_fallback(
            provider="openai",
            primary_model="gpt-4",
            fallback_model="gpt-3.5",
            invoke_fn=invoke,
        )
        self.assertEqual(result, "result-gpt-4")

    async def test_circuit_open_fast_fails_to_fallback(self) -> None:
        """OPEN circuit fast-fails to fallback model."""
        # Trip the circuit
        breaker = breaker_registry.get("openai", "gpt-4")
        for _ in range(3):
            breaker.record_transient_failure("timeout")

        models: list[str] = []

        async def invoke(model: str) -> str:
            models.append(model)
            return f"result-{model}"

        result = await call_with_circuit_breaker_and_fallback(
            provider="openai",
            primary_model="gpt-4",
            fallback_model="gpt-3.5",
            invoke_fn=invoke,
        )
        self.assertEqual(result, "result-gpt-3.5")
        self.assertEqual(models, ["gpt-3.5"])

    async def test_transient_failure_falls_back(self) -> None:
        """Transient failure on primary falls back to fallback model."""
        call_count = {"primary": 0, "fallback": 0}

        async def invoke(model: str) -> str:
            if model == "gpt-4":
                call_count["primary"] += 1
                raise httpx.HTTPStatusError(
                    "rate limited",
                    request=MagicMock(),
                    response=MagicMock(status_code=429),
                )
            call_count["fallback"] += 1
            return f"result-{model}"

        result = await call_with_circuit_breaker_and_fallback(
            provider="openai",
            primary_model="gpt-4",
            fallback_model="gpt-3.5",
            invoke_fn=invoke,
        )
        self.assertEqual(result, "result-gpt-3.5")
        self.assertEqual(call_count["primary"], 1)
        self.assertEqual(call_count["fallback"], 1)

    async def test_non_transient_error_raises(self) -> None:
        """Non-transient error is raised without fallback."""
        models: list[str] = []

        async def invoke(model: str) -> str:
            models.append(model)
            raise ValueError("invalid request")

        with self.assertRaises(ValueError):
            await call_with_circuit_breaker_and_fallback(
                provider="openai",
                primary_model="gpt-4",
                fallback_model="gpt-3.5",
                invoke_fn=invoke,
            )
        self.assertEqual(models, ["gpt-4"])

    async def test_no_fallback_raises_on_failure(self) -> None:
        """Without fallback, transient failure is raised."""

        async def invoke(model: str) -> str:
            raise httpx.HTTPStatusError(
                "rate limited", request=MagicMock(), response=MagicMock(status_code=429)
            )

        with self.assertRaises(httpx.HTTPStatusError):
            await call_with_circuit_breaker_and_fallback(
                provider="openai",
                primary_model="gpt-4",
                fallback_model=None,
                invoke_fn=invoke,
            )

    async def test_same_model_no_fallback(self) -> None:
        """Same primary and fallback model means no fallback."""
        models: list[str] = []

        async def invoke(model: str) -> str:
            models.append(model)
            raise httpx.HTTPStatusError(
                "rate limited", request=MagicMock(), response=MagicMock(status_code=429)
            )

        with self.assertRaises(httpx.HTTPStatusError):
            await call_with_circuit_breaker_and_fallback(
                provider="openai",
                primary_model="gpt-4",
                fallback_model="gpt-4",  # Same as primary
                invoke_fn=invoke,
            )
        self.assertEqual(models, ["gpt-4"])


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
