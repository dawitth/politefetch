# PoliteFetch

**A tiny Python scraper kit that is polite by default.**

PoliteFetch checks `robots.txt`, paces requests per host, retries transient failures with jittered backoff, caches successful pages on disk, and writes a provenance record for **every row it extracts** (URL, selector, timestamp, content hash).

- **Zero runtime dependencies** for fetching (standard library only).
- **One optional extra** (`beautifulsoup4`) for CSS-selector extraction.
- **Small enough to read in one sitting** (~1,400 lines of library code, comments included).

> Scraping is easy. Scraping without hammering a site, tripping over a block, or handing a client rows they cannot audit is the actual job. This kit makes the defensible choices the default ones.

---

## Install

```bash
git clone https://github.com/dawitth/politefetch.git
cd politefetch
python3 -m pip install -e ".[extract]"   # includes BeautifulSoup for extraction
```

Core fetching needs nothing beyond Python 3.9+ (`pip install -e .`). Install the `extract` extra when you want `extract_rows` / the `extract` CLI command. If your Python build ships without a usable CA bundle (common with python.org and Homebrew installs), install `pip install -e ".[extract,ssl]"`: when `certifi` is importable, PoliteFetch uses its CA bundle for HTTPS automatically.

## Quick start

```python
from politefetch import Field, PoliteFetcher

fetcher = PoliteFetcher(
    # Identify yourself. Put a real contact URL (or email) in the comment.
    user_agent="YourBot/0.1 (+https://your-site.example/contact)",
    default_delay=1.0,   # at least 1 second between requests to the same host
)

rows = fetcher.fetch_extract(
    "https://quotes.toscrape.com/page/1/",
    "div.quote",
    {
        "quote": "span.text",
        "author": "small.author",
        "tags": Field("a.tag", all=True, join=", "),   # Field() for multi-value / defaults
        "author_link": "span a::attr(href)",
    },
)
```

`::attr(name)` reads an attribute; plain CSS reads visible text with whitespace collapsed. `row_selector=None` treats the whole page as a single row (good for detail pages). Relative `href`/`src` values are resolved against the response URL.

### What gets written to disk

By default runtime artifacts live under `.politefetch/` (already in `.gitignore`):

```text
.politefetch/
  cache/<sha256(url)>.json + .body   # successful GET responses, TTL 1 hour
  provenance.jsonl                   # one JSON line per extracted row
```

A provenance record looks like this:

```json
{
  "schema": "politefetch.provenance.v1",
  "run_id": "9f2c1ab4d7e0",
  "timestamp": "2026-12-25T19:00:00.123Z",
  "url": "https://quotes.toscrape.com/page/1/",
  "selector": "div.quote",
  "field_selectors": {
    "quote": "span.text",
    "author": "small.author"
  },
  "row_index": 0,
  "fields": {
    "quote": "“The world as we have created it is a process of our thinking.”",
    "author": "Albert Einstein"
  },
  "content_hash": "sha256:6b1c...",
  "page_sha256": "2f9a...",
  "fetched_at": "2026-12-25T18:59:59.900Z"
}
```

- `content_hash` is SHA-256 over the canonical JSON of `fields` (sorted keys, UTF-8).
- `page_sha256` ties the row to the exact response bytes it came from.
- `timestamp` is extraction time; `fetched_at` is when the page was downloaded (preserved across cache hits).

Verify a log at any time:

```bash
$ politefetch verify .politefetch/provenance.jsonl
{
  "ok": true,
  "rows": 20,
  "errors": []
}
```

Editing a row without re-hashing it makes `verify` exit non-zero and name the offending line. This is tamper-**evidence**, not tamper-proofing: anyone who can rewrite the whole log can also recompute hashes. Treat the log as an audit trail and ship it somewhere append-only if you need stronger guarantees.

## CLI

```bash
# Extract rows, print JSONL to stdout
politefetch extract "https://quotes.toscrape.com/page/1/" \
  --row-selector "div.quote" \
  --field "quote=span.text" \
  --field "author=small.author" \
  --field "tags=a.tag" \
  --out quotes.jsonl

# Would robots.txt allow this URL for our user agent?
politefetch robots "https://quotes.toscrape.com/page/1/"
# exit 0 = allowed, exit 2 = disallowed

# Re-check every content hash in a provenance log
politefetch verify .politefetch/provenance.jsonl
```

`extract` options include `--delay`, `--max-attempts`, `--cache-dir`, `--cache-ttl`, `--no-cache`, `--timeout`, `--user-agent`, `--provenance`, `--no-provenance`, and `--no-robots` (use only when you have written permission). Run `politefetch <command> --help` for the full list.

## What "polite" means here

**robots.txt is checked before every network request, and again for every redirect hop.**

| Situation | Behaviour |
| --- | --- |
| `2xx` robots.txt | Parsed; `Allow` / `Disallow` obeyed; `Crawl-delay` becomes a minimum delay for that host |
| `401` / `403` | Disallow everything on that origin |
| Other `4xx` (incl. `404`) | Treat as "no rules" and proceed |
| `5xx`, timeout, DNS failure | Disallow conservatively; retry the robots fetch as a transient failure and cache the failure briefly (5 min) |
| Redirect | Re-check robots.txt for the new URL (and new origin) before requesting it |

The `User-Agent` is sent on every request, including the robots.txt fetch, and its product token (the part before `/`) is the token matched against robots.txt groups. Use a real contact URL in yours.

**Per-host rate limiting.** Each host has its own slot in `PerHostRateLimiter`; a slow domain never delays a fast one. Requests are spaced by `max(default_delay, per_host_delay[host], robots Crawl-delay)`. Slots are reserved before sleeping, so threads queue instead of stampeding. Retries are paced too.

**Retries with jitter.** Network errors and HTTP `408, 425, 429, 500, 502, 503, 504` are retried up to `max_attempts` (default 3). Backoff is exponential with **full jitter**: `sleep = uniform(0, min(max_delay, base_delay * 2**attempt))`. A `Retry-After` header (seconds or HTTP-date) raises the wait to at least that value, capped by `retry_after_cap` (default 60 s). Other statuses fail fast and are never retried.

**Disk cache.** Successful `GET 200` responses are stored with URL-keyed metadata plus raw body, written atomically (temp file + `os.replace`). Within `cache_ttl` (default 1 hour), a repeat `get()` returns the cached response with `from_cache=True` and performs no network I/O at all - no robots fetch, no rate-limit slot. `use_cache=False` forces a refresh and updates the cache. The cache is keyed on URL only, so don't mix content-negotiated variants under the same URL.

**Explicit failures.** `RobotsDisallowed`, `FetchError` (with `.status` when there was an HTTP response), and `TransportError` are the error types the fetch path raises on purpose; malformed URLs raise `ValueError` before any request is made.

## Configuration

```python
PoliteFetcher(
    user_agent="PoliteFetch/0.1 (+https://github.com/dawitth/politefetch)",
    cache_dir=".politefetch/cache",
    cache_ttl=3600.0,
    cache_enabled=True,
    default_delay=1.0,
    per_host_delay={"slow.example": 5.0},   # per-host overrides
    respect_robots=True,
    robots_ttl=3600.0,
    max_attempts=3,        # total tries, including the first
    base_delay=0.5,
    max_delay=10.0,
    retry_after_cap=60.0,
    timeout=20.0,
    max_redirects=5,
    provenance_path=".politefetch/provenance.jsonl",  # None disables it
)
```

Lower-level pieces are usable on their own: `RobotsCache`, `PerHostRateLimiter`, `DiskCache`, `retry_call`, `backoff_delay`, `parse_retry_after`, `extract_rows`, `ProvenanceLog`.

For tests or alternate HTTP stacks, pass `transport=...`; it only needs a `request(method, url, headers, timeout) -> RawResponse` method. `UrllibTransport` is the stdlib default.

## Demo

```bash
python3 examples/quotes_demo.py
```

Scrapes the first three pages of [quotes.toscrape.com](https://quotes.toscrape.com/) (a public sandbox built for scraping practice) at 1 request/second with cache and provenance enabled. Output and logs go under `examples/.politefetch/` (gitignored).

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The suite is fully offline: fetch-path tests use a fake transport (no sockets), robots/rate-limit/cache tests use fake clocks, and CLI tests run against a temporary localhost HTTP server.

```text
politefetch/
  robots.py       robots.txt parsing, status semantics, per-origin cache, crawl-delay
  ratelimit.py    per-host pacing with reserved slots
  retry.py        full-jitter backoff, Retry-After, retry_call
  cache.py        atomic TTL disk cache for GET responses
  extract.py      CSS-selector row extraction (::attr shorthand, Field options)
  provenance.py   per-row JSONL log, canonical content hashing, verify()
  fetcher.py      PoliteFetcher + stdlib UrllibTransport (manual redirects)
  cli.py          extract | robots | verify
```

## Limits and non-goals

- **No JavaScript rendering.** It fetches the HTML the server returns. If a page needs a browser to render, drive a browser yourself and use this kit for the HTTP-shaped parts.
- **No evasion.** There is no proxy rotation, user-agent spoofing, CAPTCHA solving, or retry storm. If a site blocks you, that is a signal to slow down, ask for permission, or use an official API.
- **robots.txt is not the whole law.** It does not cover terms of service, copyright, privacy (GDPR/CCPA), or database rights. PoliteFetch makes good-faith crawling easier to demonstrate; it does not make a scrape lawful for you.
- **Per-process rate limits.** Two processes scraping the same host each get their own limiter. Use one fetcher, or share a limiter via a queue, when you need a global limit.
- **Same-origin robots cache is in-memory.** It is refetched by the next process, bounded by `robots_ttl`.

## License

[MIT](LICENSE)
