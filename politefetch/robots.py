"""robots.txt fetching, caching, and policy decisions."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

# How fetch_robots(origin_url) should behave: return (status, text) for any HTTP
# response, or raise if robots.txt could not be retrieved at all.
RobotsFetch = Callable[[str], "tuple[int, str]"]


@dataclass(frozen=True)
class RobotsDecision:
    allowed: bool
    reason: str
    crawl_delay: float | None = None
    robots_url: str = ""

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "crawl_delay": self.crawl_delay,
            "robots_url": self.robots_url,
        }


@dataclass(frozen=True)
class _Entry:
    parser: RobotFileParser | None
    allow_all: bool
    reason: str
    ttl: float
    robots_url: str
    crawl_delay: float | None = None


class RobotsCache:
    """Cache robots.txt per origin and answer can-fetch questions.

    Status handling follows RFC 9309's "robots.txt unavailable" guidance:
    2xx is parsed, 401/403 mean complete disallow, other 4xx mean no robots
    rules (allow), and 5xx or network failures mean disallow, because the site
    is telling us it cannot answer right now. Failures are cached briefly.
    """

    def __init__(
        self,
        fetch: RobotsFetch,
        *,
        user_agent: str,
        ttl: float = 3600.0,
        error_ttl: float = 300.0,
        clock: Callable[[], float] = time.time,
    ):
        if not user_agent or not user_agent.strip():
            raise ValueError("user_agent cannot be empty")
        self.fetch = fetch
        self.user_agent = user_agent
        self.agent_token = user_agent.split("/")[0].strip()
        if not self.agent_token or self.agent_token == "*":
            raise ValueError('user_agent must start with a product token, e.g. "PoliteFetch/0.1"')
        self.ttl = float(ttl)
        self.error_ttl = float(error_ttl)
        self.clock = clock
        self._cache: dict[str, tuple[float, _Entry]] = {}
        self._lock = threading.Lock()

    def _entry(self, origin: str, robots_url: str) -> _Entry:
        now = self.clock()
        with self._lock:
            cached = self._cache.get(origin)
            if cached is not None and cached[0] > now:
                return cached[1]
        entry = self._load(robots_url)
        with self._lock:
            self._cache[origin] = (self.clock() + entry.ttl, entry)
        return entry

    def _load(self, robots_url: str) -> _Entry:
        try:
            status, text = self.fetch(robots_url)
        except Exception as exc:  # noqa: BLE001 - any failure means "cannot verify"
            return _Entry(
                parser=None,
                allow_all=False,
                reason=f"robots.txt unreachable ({exc}); disallowing conservatively",
                ttl=self.error_ttl,
                robots_url=robots_url,
            )

        if status in (401, 403):
            return _Entry(
                parser=None,
                allow_all=False,
                reason=f"robots.txt returned HTTP {status}; disallow all",
                ttl=self.ttl,
                robots_url=robots_url,
            )
        if status >= 500:
            return _Entry(
                parser=None,
                allow_all=False,
                reason=f"robots.txt returned HTTP {status}; disallowing conservatively",
                ttl=self.error_ttl,
                robots_url=robots_url,
            )
        if 400 <= status < 500:
            return _Entry(
                parser=None,
                allow_all=True,
                reason=f"robots.txt returned HTTP {status}; treating as no rules",
                ttl=self.ttl,
                robots_url=robots_url,
            )
        if not (200 <= status < 300):
            return _Entry(
                parser=None,
                allow_all=False,
                reason=f"unexpected HTTP {status} for robots.txt; disallowing conservatively",
                ttl=self.error_ttl,
                robots_url=robots_url,
            )

        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(text.splitlines())
        return _Entry(
            parser=parser,
            allow_all=False,
            reason="parsed robots.txt",
            ttl=self.ttl,
            robots_url=robots_url,
            crawl_delay=self._crawl_delay(parser),
        )

    def _crawl_delay(self, parser: RobotFileParser) -> float | None:
        try:
            delay = parser.crawl_delay(self.agent_token)
        except Exception:  # noqa: BLE001 - old/malformed robots files should not crash us
            return None
        if delay is None:
            return None
        delay = float(delay)
        return delay if delay > 0 else None

    def check(self, url: str) -> RobotsDecision:
        """Return the robots.txt decision for a full http(s) URL."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"not an http(s) URL: {url!r}")
        origin = f"{parts.scheme}://{parts.netloc}"
        robots_url = origin + "/robots.txt"
        entry = self._entry(origin, robots_url)

        if entry.parser is None:
            return RobotsDecision(entry.allow_all, entry.reason, None, robots_url)

        allowed = bool(entry.parser.can_fetch(self.agent_token, url))
        reason = "allowed by robots.txt" if allowed else "disallowed by robots.txt"
        return RobotsDecision(allowed, reason, entry.crawl_delay, robots_url)

    def can_fetch(self, url: str) -> bool:
        return self.check(url).allowed

    def crawl_delay(self, url: str) -> float | None:
        return self.check(url).crawl_delay
