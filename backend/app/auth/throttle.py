"""Failed-attempt throttle used to slow down password guessing on login.

State is held in process memory, so it assumes a single instance. With several
instances each one would keep its own counters (use a shared store then).
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque


class FailureThrottle:
    """Blocks a key after max_failures failures inside a sliding window."""

    def __init__(self, max_failures: int, window_seconds: float) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _live_bucket(self, key: str, now: float) -> deque[float] | None:
        bucket = self._failures.get(key)
        if bucket is None:
            return None
        cutoff = now - self.window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            del self._failures[key]
            return None
        return bucket

    def retry_after(self, key: str) -> int | None:
        """Seconds until the key may try again, or None if it is not blocked."""
        now = time.monotonic()
        with self._lock:
            bucket = self._live_bucket(key, now)
            if bucket is None or len(bucket) < self.max_failures:
                return None
            return max(1, math.ceil(self.window_seconds - (now - bucket[0])))

    def record_failure(self, key: str) -> None:
        """Count one failure. Failures while already blocked are not counted."""
        now = time.monotonic()
        with self._lock:
            bucket = self._live_bucket(key, now)
            if bucket is None:
                bucket = deque()
                self._failures[key] = bucket
            if len(bucket) < self.max_failures:
                bucket.append(now)
            if len(self._failures) > 5000:
                for stale in [k for k in self._failures if self._live_bucket(k, now) is None]:
                    self._failures.pop(stale, None)

    def reset(self, key: str) -> None:
        """Forget the failures for a key (for example after a successful login)."""
        with self._lock:
            self._failures.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()
