"""CSS-selector row extraction with per-field specs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urljoin

_ATTR_SUFFIX = re.compile(r"^(?P<selector>.*?)::attr\((?P<attr>[^)]+)\)\s*$")
_URL_ATTRS = frozenset({"href", "src", "action", "data-src", "poster"})


@dataclass(frozen=True)
class Field:
    """How to pull one value out of a row.

    ``selector`` is CSS (empty means "the row node itself"). ``attr=None``
    takes visible text; otherwise the named attribute. ``all=True`` collects
    every match and joins them with ``join``. ``default`` is used when nothing
    is found.
    """

    selector: str
    attr: str | None = None
    all: bool = False
    join: str = " "
    default: str | None = None


def parse_field(spec: "str | Field") -> Field:
    """Accept a Field or shorthand like ``"h3 a::attr(href)"``."""
    if isinstance(spec, Field):
        return spec
    if not isinstance(spec, str):
        raise TypeError(f"field spec must be a string or Field, got {type(spec).__name__}")
    text = spec.strip()
    if not text:
        # Empty selector means "the row node itself" (see extract_rows).
        return Field(selector="")
    match = _ATTR_SUFFIX.match(text)
    if match:
        return Field(selector=match.group("selector").strip(), attr=match.group("attr").strip())
    return Field(selector=text)


def describe_field(spec: "str | Field") -> str:
    """Canonical string form, recorded in the provenance log."""
    field = parse_field(spec)
    text = field.selector
    if field.attr:
        text += f"::attr({field.attr})"
    if field.all:
        text += f"::all(join={field.join!r})"
    if field.default is not None:
        text += f"::default({field.default!r})"
    return text


def _clean(value: str) -> str:
    return " ".join(value.split())


def _element_value(element: Any, field: Field, base_url: str | None) -> str | None:
    if field.attr and field.attr != "text":
        raw = element.get(field.attr)
        if raw is None:
            return None
        if isinstance(raw, (list, tuple)):
            raw = " ".join(str(part) for part in raw)
        value = raw.strip()
        if base_url and field.attr.lower() in _URL_ATTRS and value:
            value = urljoin(base_url, value)
        return value or None
    value = _clean(element.get_text(" ", strip=True))
    return value or None


def extract_rows(
    html: str,
    row_selector: str | None,
    fields: Mapping[str, "str | Field"],
    *,
    base_url: str | None = None,
) -> list[dict[str, str | None]]:
    """Extract a list of row dicts from HTML using CSS selectors.

    ``row_selector=None`` (or empty) treats the whole document as one row,
    which is handy for detail pages. Relative URL attributes are resolved
    against ``base_url`` when provided.
    """
    if not fields:
        raise ValueError("fields cannot be empty")
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise ImportError(
            "BeautifulSoup is required for extraction. Install it with: "
            "pip install 'politefetch[extract]'"
        ) from exc

    parsed_fields = {name: parse_field(spec) for name, spec in fields.items()}
    soup = BeautifulSoup(html, "html.parser")
    if row_selector and row_selector.strip():
        nodes = soup.select(row_selector)
    else:
        nodes = [soup]

    rows: list[dict[str, str | None]] = []
    for node in nodes:
        row: dict[str, str | None] = {}
        for name, field in parsed_fields.items():
            if field.selector:
                matches = node.select(field.selector)
            else:
                matches = [node]
            values = [_element_value(element, field, base_url) for element in matches]

            if field.all:
                joined = field.join.join(value for value in values if value is not None)
                row[name] = joined if joined else field.default
            else:
                value = values[0] if values else None
                row[name] = field.default if value is None else value
        rows.append(row)
    return rows
