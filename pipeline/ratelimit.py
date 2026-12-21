"""Per-user abuse limits: request rate (token bucket) and an optional daily LLM-token budget.
Protects availability and spend (OWASP LLM10, unbounded consumption). In-memory: use Redis if scaled out."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    def __init__(self, per_minute: int = 60, burst: int = 10, daily_tokens: int = 0, clock=time.monotonic, wall=time.time):
        self.rate, self.burst, self.daily = per_minute / 60.0, max(1, burst), daily_tokens
        self.clock, self.wall, self._lock = clock, wall, threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}   # key -> (tokens, last)
        self._used: dict[str, tuple[int, int]] = {}          # key -> (day, tokens used)
        self._calls = 0

    def allow(self, key: str) -> tuple[bool, float]:
        """(allowed, seconds_to_wait). Disabled when per_minute is 0."""
        if self.rate <= 0:
            return True, 0.0
        now = self.clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + (now - last) * self.rate)
            self._calls += 1
            if self._calls % 1000 == 0:                       # drop idle users
                self._buckets = {k: v for k, v in self._buckets.items() if now - v[1] < 3600}
            if tokens < 1:
                self._buckets[key] = (tokens, now)
                return False, (1 - tokens) / self.rate
            self._buckets[key] = (tokens - 1, now)
            return True, 0.0

    def over_budget(self, key: str) -> bool:
        if not self.daily:
            return False
        day = int(self.wall() // 86400)
        with self._lock:
            d, used = self._used.get(key, (day, 0))
            return d == day and used >= self.daily

    def add_tokens(self, key: str, n: int) -> None:
        if not self.daily or n <= 0:
            return
        day = int(self.wall() // 86400)
        with self._lock:
            d, used = self._used.get(key, (day, 0))
            self._used[key] = (day, (used if d == day else 0) + n)
