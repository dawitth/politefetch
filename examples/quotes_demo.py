#!/usr/bin/env python3
"""Scrape the first three pages of quotes.toscrape.com politely.

quotes.toscrape.com is a public scraping sandbox built for practice, but this
demo still goes through every PoliteFetch guard: robots.txt, a 1 req/s rate
limit, jittered retries, a disk cache, and row-level provenance.
"""

import sys
from pathlib import Path

# Lets the demo run from a plain checkout without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from politefetch import Field, PoliteFetcher  # noqa: E402

FIELDS = {
    "quote": "span.text",
    "author": "small.author",
    "tags": Field("a.tag", all=True, join=", "),
    "author_link": "span a::attr(href)",
}


def main() -> int:
    fetcher = PoliteFetcher(
        user_agent="PoliteFetch-Demo/0.1 (+https://github.com/dawitth/politefetch)",
        default_delay=1.0,
        cache_dir="examples/.politefetch/cache",
        provenance_path="examples/.politefetch/provenance.jsonl",
    )

    total = 0
    for page in range(1, 4):
        url = f"https://quotes.toscrape.com/page/{page}/"
        rows = fetcher.fetch_extract(url, "div.quote", FIELDS)
        total += len(rows)
        first = rows[0]["author"] if rows else "n/a"
        print(f"page {page}: {len(rows)} quote(s), first author: {first}")

    print(f"total rows: {total}")
    if fetcher.provenance is not None:
        print(f"provenance: {fetcher.provenance.path} (run {fetcher.provenance.run_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
