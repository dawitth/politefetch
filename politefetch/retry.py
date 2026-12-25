"""Retry helpers: exponential backoff with full jitter and Retry-After support."""

from __future__ import annotations

import random
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, TypeVar

T = TypeVar("T")

# Statuses that are normally worth another attempt.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def backoff_delay(
    attempt: int,
    base_delay: float = 0.5,
    max_delay: float = 10.0,
    rng: random.Random | None = None,
) -> float:
    """Full-jitter exponential backoff for a zero-based retry attempt.

    The ceiling doubles each attempt (base, 2*base, 4*base, ...) up to
    ``max_delay``, and the actual sleep is drawn uniformly from [0, ceiling].
    """
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    rng = rng or random.Random()
    ceiling = min(max_delay, base_delay * (2 ** attempt))
    return rng.uniform(0.0, max(0.0, ceiling))


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """Parse a Retry-After header (delta-seconds or HTTP-date) into seconds."""
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        now = time.time() if now is None else now
        # A date in the past means "you may retry now".
        return max(0.0, when.timestamp() - now)
    if seconds < 0:
        return None
    return seconds


def retry_call(
    fn: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 10.0,
    rng: random.Random | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    retry_if: Callable[[Exception], bool] | None = None,
    retry_after: Callable[[Exception], float | None] | None = None,
    retry_after_cap: float = 60.0,
    on_retry: Callable[[Exception, int, float], Any] | None = None,
) -> T:
    """Call ``fn`` until it succeeds, retrying selected exceptions with jitter.

    ``max_attempts`` counts the first call, so 3 means one initial try plus up
    to two retries. When a Retry-After hint is available the wait is at least
    that long (capped at ``retry_after_cap``), even if jitter would sleep less.
    The last exception is re-raised when every attempt fails.
    """
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    rng = rng or random.Random()
    retry_if = retry_if or (lambda exc: True)
    last_exc: Exception | None = None

    for attempt in range(max_attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - filtered by retry_if
            if not retry_if(exc):
                raise
            last_exc = exc
            if attempt + 1 >= max_attempts:
                raise
            delay = backoff_delay(attempt, base_delay, max_delay, rng)
            if retry_after is not None:
                hinted = retry_after(exc)
                if hinted is not None:
                    delay = max(delay, min(hinted, retry_after_cap))
            if on_retry is not None:
                on_retry(exc, attempt + 1, delay)
            sleep(delay)

    # Unreachable: the loop either returns or raises.
    assert last_exc is not None
    raise last_exc  # pragma: no cover
