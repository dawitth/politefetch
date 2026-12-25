"""PoliteFetch - a tiny, polite Python scraper kit.

Public API:

    from politefetch import PoliteFetcher

    fetcher = PoliteFetcher()
    rows = fetcher.fetch_extract(
        "https://books.toscrape.com/",
        "article.product_pod",
        {"title": "h3 a::attr(title)", "price": "p.price_color"},
    )
"""

from .cache import DiskCache
from .errors import FetchError, PoliteFetchError, RobotsDisallowed, TransportError
from .extract import Field, describe_field, extract_rows, parse_field
from .fetcher import DEFAULT_USER_AGENT, PoliteFetcher, UrllibTransport
from .models import RawResponse, Response
from .provenance import ProvenanceLog, content_hash
from .ratelimit import PerHostRateLimiter
from .retry import backoff_delay, parse_retry_after, retry_call
from .robots import RobotsCache, RobotsDecision

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_USER_AGENT",
    "DiskCache",
    "FetchError",
    "Field",
    "PerHostRateLimiter",
    "PoliteFetchError",
    "PoliteFetcher",
    "ProvenanceLog",
    "RawResponse",
    "Response",
    "RobotsCache",
    "RobotsDecision",
    "RobotsDisallowed",
    "TransportError",
    "UrllibTransport",
    "__version__",
    "backoff_delay",
    "content_hash",
    "describe_field",
    "extract_rows",
    "parse_field",
    "parse_retry_after",
    "retry_call",
]
