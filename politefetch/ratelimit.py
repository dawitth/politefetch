"""Per-host rate limiting."""

from __future__ import annotations

import threading
import time
from typing import Callable, Mapping


class PerHostRateLimiter:
    """Enforce a minimum delay between requests to the same host.

    Each host has its own clock slot, so a slow domain never delays a fast one.
    Slots are reserved under a lock *before* sleeping, which means concurrent
    callers queue up instead of all waking at once. The delay passed for this
    request is measured from the previous request's start time, so a robots.txt
    Crawl-delay discovered between requests takes effect immediately.
    """

    def __init__(
        self,
        default_delay: float = 1.0,
        per_host: Mapping[str, float] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if default_delay < 0:
            raise ValueError("default_delay must be >= 0")
        self.default_delay = float(default_delay)
        self.per_host = {str(host).lower(): float(delay) for host, delay in (per_host or {}).items()}
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def delay_for(self, host: str, override: float | None = None) -> float:
        """Return the effective delay for ``host``.

        ``override`` (for example a robots.txt Crawl-delay) can only make the
        delay longer, never shorter.
        """
        delay = self.per_host.get(host.lower(), self.default_delay)
        if override is not None:
            delay = max(delay, float(override))
        return max(0.0, delay)

    def wait(self, host: str, *, delay: float | None = None) -> float:
        """Sleep until this host may be requested again; return seconds waited."""
        effective = self.delay_for(host, delay)
        key = host.lower()
        with self._lock:
            now = self._clock()
            last = self._last.get(key)
            start = now if last is None else max(now, last + effective)
            self._last[key] = start
            remaining = start - now
        if remaining > 0:
            self._sleep(remaining)
        return remaining
