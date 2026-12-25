"""The polite fetcher: robots.txt, per-host pacing, retries, cache, provenance."""

from __future__ import annotations

import hashlib
import http.client
import random
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import urljoin, urlsplit

from .cache import DiskCache
from .errors import FetchError, RetryableHTTPError, RobotsDisallowed, TransportError
from .extract import describe_field, extract_rows
from .models import RawResponse, Response, decode_body
from .provenance import ProvenanceLog, iso_utc
from .ratelimit import PerHostRateLimiter
from .retry import RETRYABLE_STATUS, parse_retry_after, retry_call
from .robots import RobotsCache, RobotsDecision

DEFAULT_USER_AGENT = "PoliteFetch/0.1 (+https://github.com/dawitth/politefetch)"
DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "identity",
}
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def _lower_headers(items: Any) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in items}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stop urllib from following redirects so we can re-check robots.txt per hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _default_ssl_context() -> Any | None:
    """Build an HTTPS context from certifi's CA bundle when certifi is installed.

    Some Python builds (notably python.org and Homebrew) ship without a usable
    system trust store. If certifi is importable we use its bundle; otherwise
    we return None and urllib uses Python's default TLS setup.
    """
    try:
        import certifi
        import ssl
    except ImportError:
        return None
    try:
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - fall back to the platform default
        return None


class UrllibTransport:
    """Default transport built on the standard library (no required deps)."""

    def __init__(self, *, ssl_context: Any | None = None) -> None:
        handlers: list[Any] = [_NoRedirect()]
        context = ssl_context if ssl_context is not None else _default_ssl_context()
        if context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self._opener = urllib.request.build_opener(*handlers)

    def request(
        self, method: str, url: str, headers: Mapping[str, str], timeout: float
    ) -> RawResponse:
        request = urllib.request.Request(url, method=method, headers=dict(headers))
        try:
            with self._opener.open(request, timeout=timeout) as resp:
                body = resp.read()
                status = getattr(resp, "status", None) or resp.getcode()
                return RawResponse(
                    url=resp.geturl(),
                    status=int(status),
                    headers=_lower_headers(resp.headers.items()),
                    body=body,
                )
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001 - the error body is best-effort
                body = b""
            headers = _lower_headers(exc.headers.items()) if exc.headers else {}
            return RawResponse(url=url, status=int(exc.code), headers=headers, body=body)
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise TransportError(f"{method} {url} failed: {exc}") from exc


class PoliteFetcher:
    """Fetch pages politely and record where every extracted row came from.

    Required behaviour, all enabled by default: robots.txt is fetched and
    obeyed (including Crawl-delay), each host is rate limited independently,
    transient failures are retried with full-jitter backoff and Retry-After
    support, successful GETs are cached on disk, and extraction appends a
    provenance record per row.
    """

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        cache_dir: str = ".politefetch/cache",
        cache_ttl: float = 3600.0,
        cache_enabled: bool = True,
        default_delay: float = 1.0,
        per_host_delay: Mapping[str, float] | None = None,
        respect_robots: bool = True,
        robots_ttl: float = 3600.0,
        max_attempts: int = 3,
        base_delay: float = 0.5,
        max_delay: float = 10.0,
        retry_after_cap: float = 60.0,
        timeout: float = 20.0,
        max_redirects: int = 5,
        provenance_path: str | None = ".politefetch/provenance.jsonl",
        transport: Any | None = None,
        sleep: Callable[[float], Any] = time.sleep,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.time,
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if max_redirects < 0:
            raise ValueError("max_redirects must be >= 0")
        self.user_agent = user_agent
        self.headers = {"User-Agent": user_agent, **DEFAULT_HEADERS}
        self.respect_robots = respect_robots
        self.timeout = float(timeout)
        self.max_redirects = int(max_redirects)
        self.max_attempts = int(max_attempts)
        self.base_delay = float(base_delay)
        self.max_delay = float(max_delay)
        self.retry_after_cap = float(retry_after_cap)
        self._transport = transport or UrllibTransport()
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._clock = clock
        self._limiter = PerHostRateLimiter(
            default_delay=default_delay,
            per_host=per_host_delay,
            sleep=sleep,
        )
        self._robots = RobotsCache(
            self._fetch_robots,
            user_agent=user_agent,
            ttl=robots_ttl,
            clock=clock,
        )
        self.cache = DiskCache(cache_dir, ttl=cache_ttl, clock=clock) if cache_enabled else None
        self.provenance = ProvenanceLog(provenance_path) if provenance_path else None

    # ----- robots.txt -------------------------------------------------------

    def _fetch_robots(self, robots_url: str) -> tuple[int, str]:
        raw = self._request("GET", robots_url)
        return raw.status, decode_body(raw.body, raw.headers)

    def robots_decision(self, url: str) -> RobotsDecision:
        """Public robots.txt decision for a URL (no page request is made)."""
        return self._robots.check(url)

    # ----- HTTP -------------------------------------------------------------

    @staticmethod
    def _retry_after(exc: Exception) -> float | None:
        if isinstance(exc, RetryableHTTPError):
            return parse_retry_after(exc.response.headers.get("retry-after"))
        return None

    def _request(
        self,
        method: str,
        url: str,
        *,
        crawl_delay: float | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> RawResponse:
        host = urlsplit(url).hostname or ""
        merged = dict(self.headers)
        if headers:
            merged.update(headers)

        def attempt() -> RawResponse:
            # Every attempt, including retries, is paced per host.
            self._limiter.wait(host, delay=crawl_delay)
            raw = self._transport.request(method, url, merged, self.timeout)
            if raw.status in RETRYABLE_STATUS:
                raise RetryableHTTPError(raw)
            return raw

        try:
            return retry_call(
                attempt,
                max_attempts=self.max_attempts,
                base_delay=self.base_delay,
                max_delay=self.max_delay,
                rng=self._rng,
                sleep=self._sleep,
                retry_if=lambda exc: isinstance(exc, (TransportError, RetryableHTTPError)),
                retry_after=self._retry_after,
                retry_after_cap=self.retry_after_cap,
            )
        except RetryableHTTPError as exc:
            raise FetchError(
                f"HTTP {exc.response.status} from {url} after {self.max_attempts} attempt(s)",
                url=url,
                status=exc.response.status,
            ) from exc
        except TransportError as exc:
            raise FetchError(
                f"request failed for {url} after {self.max_attempts} attempt(s): {exc}",
                url=url,
            ) from exc

    def get(
        self,
        url: str,
        *,
        use_cache: bool = True,
        headers: Mapping[str, str] | None = None,
        method: str = "GET",
    ) -> Response:
        """Fetch a URL, obeying robots.txt, pacing, retries, and the cache."""
        method = method.upper()
        scheme = urlsplit(url).scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError(f"only http(s) URLs are supported, got: {url!r}")

        current = url
        for hop in range(self.max_redirects + 1):
            if method == "GET" and use_cache and self.cache is not None:
                cached = self.cache.get(current)
                if cached is not None:
                    return cached

            crawl_delay = None
            if self.respect_robots:
                decision = self._robots.check(current)
                if not decision.allowed:
                    raise RobotsDisallowed(current, self.user_agent, decision.reason)
                crawl_delay = decision.crawl_delay

            raw = self._request(method, current, crawl_delay=crawl_delay, headers=headers)

            if raw.status in REDIRECT_STATUSES:
                location = raw.headers.get("location")
                if not location:
                    raise FetchError(
                        f"HTTP {raw.status} redirect without a Location header from {current}",
                        url=current,
                        status=raw.status,
                    )
                if hop >= self.max_redirects:
                    raise FetchError(
                        f"too many redirects (more than {self.max_redirects}) fetching {url}",
                        url=url,
                    )
                current = urljoin(current, location)
                if raw.status == 303 or (raw.status in (301, 302) and method not in ("GET", "HEAD")):
                    method = "GET"
                continue

            if raw.status >= 300:
                raise FetchError(f"HTTP {raw.status} from {current}", url=current, status=raw.status)

            fetched_at = float(self._clock())
            sha256 = hashlib.sha256(raw.body).hexdigest()
            response = Response(
                url=current,
                status=raw.status,
                headers=raw.headers,
                text=decode_body(raw.body, raw.headers),
                fetched_at=fetched_at,
                sha256=sha256,
                from_cache=False,
            )
            if method == "GET" and raw.status == 200 and self.cache is not None:
                self.cache.put(
                    current,
                    status=raw.status,
                    headers=raw.headers,
                    body=raw.body,
                    fetched_at=fetched_at,
                )
            return response

        raise FetchError(f"too many redirects fetching {url}", url=url)  # pragma: no cover

    # ----- extraction + provenance ------------------------------------------

    def extract(
        self,
        source: Response | str,
        row_selector: str | None,
        fields: Mapping[str, Any],
        *,
        url: str | None = None,
        log: bool = True,
        timestamp: str | None = None,
    ) -> list[dict[str, str | None]]:
        """Extract rows from a Response or raw HTML and log provenance for each."""
        if isinstance(source, Response):
            html = source.text
            source_url = url or source.url
            page_sha256: str | None = source.sha256
            fetched_at_iso: str | None = iso_utc(source.fetched_at)
        else:
            html = source
            source_url = url
            page_sha256 = hashlib.sha256(html.encode("utf-8")).hexdigest()
            fetched_at_iso = None
        if not source_url:
            raise ValueError("url is required when extracting from raw HTML")

        rows = extract_rows(html, row_selector, fields, base_url=source_url)

        if log and self.provenance is not None:
            self.provenance.log(
                url=source_url,
                selector=row_selector or "",
                field_selectors={name: describe_field(spec) for name, spec in fields.items()},
                rows=rows,
                page_sha256=page_sha256,
                fetched_at=fetched_at_iso,
                timestamp=timestamp,
            )
        return rows

    def fetch_extract(
        self,
        url: str,
        row_selector: str | None,
        fields: Mapping[str, Any],
        *,
        log: bool = True,
        use_cache: bool = True,
        timestamp: str | None = None,
    ) -> list[dict[str, str | None]]:
        """Fetch ``url`` and extract rows, logging provenance in one call."""
        response = self.get(url, use_cache=use_cache)
        return self.extract(
            response,
            row_selector,
            fields,
            log=log,
            timestamp=timestamp,
        )
