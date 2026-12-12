"""Unit tests for app/cache.py - Bounded server-wide cache with one in-flight fetch per key."""

from __future__ import annotations

import threading
import time
import unittest

from app import cache


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        cache.forget()

    def test_shared_returns_fresh_value(self) -> None:
        """Fresh values within TTL are returned without calling make."""
        call_count = 0

        def make() -> int:
            nonlocal call_count
            call_count += 1
            return 42

        # First call populates cache
        result1 = cache.shared("test_key", ttl=60, make=make)
        self.assertEqual(result1, 42)
        self.assertEqual(call_count, 1)

        # Second call within TTL returns cached value
        result2 = cache.shared("test_key", ttl=60, make=make)
        self.assertEqual(result2, 42)
        self.assertEqual(call_count, 1)

    def test_shared_calls_make_after_ttl_expires(self) -> None:
        """Expired values trigger a new call to make."""
        call_count = 0

        def make() -> int:
            nonlocal call_count
            call_count += 1
            return call_count

        cache.shared("expire_key", ttl=0.01, make=make)
        self.assertEqual(call_count, 1)

        time.sleep(0.02)  # Wait for TTL to expire

        cache.shared("expire_key", ttl=0.01, make=make)
        self.assertEqual(call_count, 2)

    def test_shared_concurrent_calls_single_in_flight(self) -> None:
        """Concurrent calls for same key only invoke make once."""
        results = []
        event = threading.Event()
        call_counter = [0]
        counter_lock = threading.Lock()

        def slow_make() -> int:
            event.wait(timeout=2)
            with counter_lock:
                call_counter[0] += 1
            return 999

        def caller() -> None:
            results.append(cache.shared("concurrent_key", ttl=60, make=slow_make))

        threads = [threading.Thread(target=caller) for _ in range(5)]
        for t in threads:
            t.start()
        # Let all threads reach the lock
        time.sleep(0.05)
        event.set()
        for t in threads:
            t.join(timeout=3)

        self.assertEqual(len(results), 5)
        self.assertTrue(all(r == 999 for r in results))
        self.assertEqual(call_counter[0], 1)

    def test_shared_stale_on_error(self) -> None:
        """On error, stale value is returned if stale_ok=True."""
        call_count = 0

        def failing_make() -> int:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return 100
            raise RuntimeError("boom")

        # First call succeeds
        result1 = cache.shared("error_key", ttl=0.01, make=failing_make)
        self.assertEqual(result1, 100)

        time.sleep(0.02)  # Expire TTL

        # Second call fails but returns stale
        result2 = cache.shared("error_key", ttl=0.01, make=failing_make, stale_ok=True)
        self.assertEqual(result2, 100)

    def test_shared_raises_on_error_no_stale(self) -> None:
        """On error with no stale value, exception is raised."""

        def failing_make() -> int:
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            cache.shared("no_stale_key", ttl=60, make=failing_make, stale_ok=False)

    def test_forget_single_key(self) -> None:
        """forget(key) removes only that key."""
        cache.shared("key1", ttl=60, make=lambda: 1)
        cache.shared("key2", ttl=60, make=lambda: 2)

        cache.forget("key1")

        # key1 should be gone, key2 should remain
        call_count = 0

        def make1() -> int:
            nonlocal call_count
            call_count += 1
            return 1

        def make2() -> int:
            return 2

        cache.shared("key1", ttl=60, make=make1)
        cache.shared("key2", ttl=60, make=make2)
        self.assertEqual(call_count, 1)  # key1 was forgotten, key2 was cached

    def test_forget_all(self) -> None:
        """forget() with no key removes all values."""
        cache.shared("key1", ttl=60, make=lambda: 1)
        cache.shared("key2", ttl=60, make=lambda: 2)

        cache.forget()

        call_count = 0

        def make() -> int:
            nonlocal call_count
            call_count += 1
            return call_count

        cache.shared("key1", ttl=60, make=make)
        cache.shared("key2", ttl=60, make=make)
        self.assertEqual(call_count, 2)

    def test_key_truncation(self) -> None:
        """Keys longer than 200 chars are truncated."""
        long_key = "x" * 300
        cache.shared(long_key, ttl=60, make=lambda: 42)
        # Should not raise and should work
        result = cache.shared(long_key, ttl=60, make=lambda: 99)
        self.assertEqual(result, 42)

    def test_trim_evicts_oldest(self) -> None:
        """_trim evicts oldest entries when capacity exceeded."""
        # Fill cache beyond KEEP_KEYS (512)
        for i in range(600):
            cache.shared(f"key_{i}", ttl=60, make=lambda i=i: i)  # type: ignore[misc]

        # Cache should be within capacity after insertion
        with cache._lock:
            self.assertLessEqual(len(cache._values), cache.KEEP_KEYS)

        # An old key that was evicted recomputes; a retained key stays cached
        call_count = [0]

        def make_old() -> int:
            call_count[0] += 1
            return 42

        # key_0 was inserted first and should have been evicted
        result_old = cache.shared("key_0", ttl=60, make=make_old)
        self.assertEqual(result_old, 42)
        self.assertEqual(call_count[0], 1)

        # key_599 was inserted last and should still be cached
        call_count2 = [0]

        def make_retained() -> int:
            call_count2[0] += 1
            return 599

        result_retained = cache.shared("key_599", ttl=60, make=make_retained)
        self.assertEqual(result_retained, 599)
        self.assertEqual(call_count2[0], 0)


if __name__ == "__main__":
    unittest.main(argv=[__file__], verbosity=2)
