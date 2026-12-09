from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0


class TtlCache:
    """Small LRU with a per-entry lifetime. Thread safe; meant for one process, not shared."""

    def __init__(self, max_entries: int = 512, ttl_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        if max_entries <= 0 or ttl_s <= 0:
            raise ValueError("cache needs room and a positive lifetime")
        self.max_entries = max_entries
        self.ttl_s = ttl_s
        self._clock = clock
        self._data: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self.stats = CacheStats()

    def get(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None or entry[0] <= self._clock():
                if entry is not None:
                    del self._data[key]
                self.stats.misses += 1
                return default
            self._data.move_to_end(key)
            self.stats.hits += 1
            return entry[1]

    def put(self, key: Hashable, value: Any, ttl_s: float | None = None) -> None:
        with self._lock:
            self._data[key] = (self._clock() + (ttl_s or self.ttl_s), value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)
                self.stats.evictions += 1

    def get_or_set(self, key: Hashable, make: Callable[[], Any], ttl_s: float | None = None) -> Any:
        sentinel = object()
        value = self.get(key, sentinel)
        if value is sentinel:
            value = make()
            self.put(key, value, ttl_s)
        return value

    def invalidate(self, prefix: tuple = ()) -> int:
        """Drop keys that are tuples starting with prefix; no prefix clears everything."""
        with self._lock:
            doomed = [k for k in self._data if not prefix or (isinstance(k, tuple) and k[: len(prefix)] == prefix)]
            for k in doomed:
                del self._data[k]
            return len(doomed)

    def __len__(self) -> int:
        return len(self._data)


class RateLimiter:
    """Token bucket per key. allow() returns seconds to wait, or 0 when the call may go ahead."""

    def __init__(self, rate_per_s: float, burst: int, clock: Callable[[], float] = time.monotonic) -> None:
        if rate_per_s <= 0 or burst <= 0:
            raise ValueError("rate and burst must be positive")
        self.rate = rate_per_s
        self.burst = burst
        self._clock = clock
        self._buckets: dict[Hashable, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: Hashable, cost: float = 1.0) -> float:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + (now - last) * self.rate)
            if tokens >= cost:
                self._buckets[key] = (tokens - cost, now)
                return 0.0
            self._buckets[key] = (tokens, now)
            return (cost - tokens) / self.rate
