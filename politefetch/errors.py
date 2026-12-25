"""Exceptions raised by PoliteFetch."""

from __future__ import annotations

from .models import RawResponse


class PoliteFetchError(Exception):
    """Base class for every error PoliteFetch raises."""


class RobotsDisallowed(PoliteFetchError):
    """The site's robots.txt does not allow this URL for our user agent."""

    def __init__(self, url: str, user_agent: str, reason: str = ""):
        self.url = url
        self.user_agent = user_agent
        self.reason = reason
        detail = f" ({reason})" if reason else ""
        super().__init__(f"robots.txt disallows {url} for {user_agent}{detail}")


class FetchError(PoliteFetchError):
    """A request failed after retries, or returned a non-success status."""

    def __init__(self, message: str, *, url: str | None = None, status: int | None = None):
        self.url = url
        self.status = status
        super().__init__(message)


class TransportError(PoliteFetchError):
    """Low-level network failure raised by a transport."""


class RetryableHTTPError(PoliteFetchError):
    """Internal marker: the server returned a status worth retrying."""

    def __init__(self, response: RawResponse):
        self.response = response
        super().__init__(f"HTTP {response.status} from {response.url}")
