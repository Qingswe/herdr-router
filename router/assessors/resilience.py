"""Thread-safe timeout, circuit breaker and TTL cache for assessor backends.

These are transport-level protections around the fixed Jev judge. They never
change the model, the scoring formula or the assessment payload.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict


def _monotonic() -> float:
    return time.monotonic()


class CircuitBreaker:
    """closed -> open after N consecutive failures -> half-open trial -> closed."""

    def __init__(self, failure_threshold: int = 3, cooldown_s: float = 30.0, clock=None):
        if type(failure_threshold) is not int or failure_threshold < 1:
            raise ValueError("failure_threshold must be a positive integer")
        if cooldown_s < 0:
            raise ValueError("cooldown_s must be >= 0")
        self.failure_threshold = failure_threshold
        self.cooldown_s = float(cooldown_s)
        self._clock = clock or _monotonic
        self._lock = threading.Lock()
        self._state = "closed"
        self._failures = 0
        self._open_until = 0.0

    def allow(self) -> bool:
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if self._clock() < self._open_until:
                    return False
                self._state = "half_open"  # exactly one trial request
                return True
            return False  # a half-open trial is already in flight

    def record_success(self) -> None:
        with self._lock:
            self._state, self._failures, self._open_until = "closed", 0, 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == "half_open" or self._failures >= self.failure_threshold:
                self._state = "open"
                self._open_until = self._clock() + self.cooldown_s

    def snapshot(self) -> dict:
        with self._lock:
            retry = max(0.0, round(self._open_until - self._clock(), 3)) if self._state == "open" else 0.0
            return {"state": self._state, "failures": self._failures, "threshold": self.failure_threshold,
                    "cooldown_s": self.cooldown_s, "retry_in_s": retry}


class TTLCache:
    """Small in-memory LRU cache; entries expire against the caller-supplied TTL."""

    def __init__(self, maxsize: int = 256, clock=None):
        self.maxsize = max(1, int(maxsize))
        self._clock = clock or _monotonic
        self._lock = threading.Lock()
        self._data: OrderedDict = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get(self, key, *, ttl: float, now: float | None = None):
        now = self._clock() if now is None else now
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self._misses += 1
                return False, None
            stored_at, value = item
            if ttl <= 0 or now - stored_at >= ttl:
                del self._data[key]
                self._misses += 1
                return False, None
            self._data.move_to_end(key)
            self._hits += 1
            return True, value

    def set(self, key, value, *, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        with self._lock:
            self._data[key] = (now, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            return {"entries": len(self._data), "hits": self._hits, "misses": self._misses,
                    "maxsize": self.maxsize}
