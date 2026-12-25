"""Shared response models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RawResponse:
    """A single HTTP response as returned by a transport (before decoding)."""

    url: str
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass
class Response:
    """A decoded HTTP response handed back to callers."""

    url: str
    status: int
    headers: dict[str, str]
    text: str
    fetched_at: float
    sha256: str
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def decode_body(body: bytes, headers: dict[str, str]) -> str:
    """Decode a response body using the charset from Content-Type, falling back to UTF-8."""
    charset = "utf-8"
    content_type = headers.get("content-type", "")
    for part in content_type.split(";")[1:]:
        part = part.strip()
        if part.lower().startswith("charset="):
            candidate = part.split("=", 1)[1].strip().strip('"\'')
            if candidate:
                charset = candidate
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")
