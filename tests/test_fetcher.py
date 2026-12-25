import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from politefetch import (
    DEFAULT_USER_AGENT,
    FetchError,
    Field,
    PoliteFetcher,
    RobotsDisallowed,
    TransportError,
    content_hash,
)
from politefetch.models import RawResponse

PAGE = "https://example.test/page"
PAGE2 = "https://example.test/page-2"
ROBOTS_URL = "https://example.test/robots.txt"
ROBOTS_SIMPLE = "User-agent: *\nDisallow: /private/\n"
ROBOTS_POLITE = (
    "User-agent: *\n"
    "Disallow: /private/\n"
    "\n"
    "User-agent: PoliteFetch\n"
    "Disallow: /private/\n"
    "Allow: /private/ok\n"
)
ROBOTS_DELAY = "User-agent: PoliteFetch\nCrawl-delay: 5\nDisallow: /private/\n"

LISTING_HTML = """<html><body>
<article class="book">
  <h2>Book One</h2>
  <a href="/one">Read</a>
  <span class="price">£10.00</span>
</article>
<article class="book">
  <h2>Book Two</h2>
  <a href="/two">Read</a>
  <span class="price">£12.50</span>
</article>
</body></html>"""
LISTING_FIELDS = {"title": "h2", "link": "a::attr(href)", "price": "span.price"}


def raw(url, status=200, body="<html></html>", headers=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    merged = {"content-type": "text/html; charset=utf-8"}
    if headers:
        merged.update({key.lower(): value for key, value in headers.items()})
    return RawResponse(url=url, status=status, headers=merged, body=body)


class CeilingRng:
    def uniform(self, a, b):
        return b


class ZeroRng:
    def uniform(self, a, b):
        return 0.0


class FakeTransport:
    def __init__(self):
        self.routes = {}
        self.calls = []

    def add(self, url, *items):
        self.routes.setdefault(url, []).extend(items)

    def request(self, method, url, headers, timeout):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers), "timeout": timeout}
        )
        queue = self.routes.get(url)
        if not queue:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(method, url, headers, timeout)
        return item

    def calls_for(self, url):
        return [call for call in self.calls if call["url"] == url]


class FetcherTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="politefetch-test-")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.tmp = Path(self._tmp)
        self.sleeps = []

    def make_fetcher(self, transport, **overrides):
        params = dict(
            cache_dir=str(self.tmp / "cache"),
            provenance_path=str(self.tmp / "provenance.jsonl"),
            default_delay=0.0,
            max_attempts=3,
            base_delay=0.5,
            max_delay=10.0,
            transport=transport,
            sleep=self.sleeps.append,
            rng=CeilingRng(),
        )
        params.update(overrides)
        return PoliteFetcher(**params)

    def add_robots(self, transport, body=ROBOTS_SIMPLE, status=200):
        transport.add(ROBOTS_URL, raw(ROBOTS_URL, status=status, body=body))

    def read_provenance(self):
        path = self.tmp / "provenance.jsonl"
        return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


class GetAndCacheTests(FetcherTestCase):
    def test_get_returns_response_and_second_call_uses_cache(self):
        transport = FakeTransport()
        self.add_robots(transport)
        body = b"<html><body><h1>Hello</h1></body></html>"
        transport.add(PAGE, raw(PAGE, body=body, headers={"X-Test": "yes"}))
        fetcher = self.make_fetcher(transport)

        first = fetcher.get(PAGE)

        self.assertEqual(first.status, 200)
        self.assertEqual(first.url, PAGE)
        self.assertEqual(first.text, "<html><body><h1>Hello</h1></body></html>")
        self.assertEqual(first.sha256, hashlib.sha256(body).hexdigest())
        self.assertEqual(first.headers["x-test"], "yes")
        self.assertFalse(first.from_cache)
        self.assertTrue(first.ok)
        self.assertGreater(first.fetched_at, 0)

        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL, PAGE])
        robots_call, page_call = transport.calls
        self.assertEqual(robots_call["headers"]["User-Agent"], DEFAULT_USER_AGENT)
        self.assertEqual(page_call["headers"]["User-Agent"], DEFAULT_USER_AGENT)
        self.assertEqual(page_call["headers"]["Accept-Encoding"], "identity")
        self.assertEqual(page_call["timeout"], 20.0)

        second = fetcher.get(PAGE)

        self.assertTrue(second.from_cache)
        self.assertEqual(second.text, first.text)
        self.assertEqual(second.sha256, first.sha256)
        self.assertEqual(second.fetched_at, first.fetched_at)
        self.assertEqual(len(transport.calls), 2, "cache hit must not touch the network")
        self.assertIsNotNone(fetcher.cache.get(PAGE))

    def test_cache_disabled_always_hits_network(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body="first"), raw(PAGE, body="second"))
        fetcher = self.make_fetcher(transport, cache_enabled=False)

        first = fetcher.get(PAGE)
        second = fetcher.get(PAGE)

        self.assertFalse(first.from_cache)
        self.assertFalse(second.from_cache)
        self.assertEqual(second.text, "second")
        self.assertEqual(len(transport.calls_for(PAGE)), 2)
        self.assertIsNone(fetcher.cache)

    def test_use_cache_false_forces_refresh_and_updates_cache(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body="one"), raw(PAGE, body="two"))
        fetcher = self.make_fetcher(transport)

        self.assertEqual(fetcher.get(PAGE).text, "one")
        refreshed = fetcher.get(PAGE, use_cache=False)
        self.assertFalse(refreshed.from_cache)
        self.assertEqual(refreshed.text, "two")
        self.assertEqual(fetcher.get(PAGE).text, "two")
        self.assertTrue(fetcher.get(PAGE).from_cache)
        self.assertEqual(len(transport.calls_for(PAGE)), 2)

    def test_custom_headers_are_merged(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE))
        fetcher = self.make_fetcher(transport)

        fetcher.get(PAGE, headers={"X-Trace": "abc", "User-Agent": "Custom/9.0"})

        page_call = transport.calls_for(PAGE)[0]
        self.assertEqual(page_call["headers"]["X-Trace"], "abc")
        self.assertEqual(page_call["headers"]["User-Agent"], "Custom/9.0")
        self.assertEqual(page_call["headers"]["Accept-Encoding"], "identity")

    def test_non_http_scheme_rejected(self):
        fetcher = self.make_fetcher(FakeTransport())
        for bad in ("file:///etc/passwd", "ftp://example.test/x", "not-a-url"):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    fetcher.get(bad)
        self.assertEqual(fetcher._transport.calls, [])


class RobotsEnforcementTests(FetcherTestCase):
    def test_disallowed_url_never_reaches_network(self):
        transport = FakeTransport()
        self.add_robots(transport, ROBOTS_POLITE)
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(RobotsDisallowed) as ctx:
            fetcher.get("https://example.test/private/secret")

        self.assertEqual(ctx.exception.url, "https://example.test/private/secret")
        self.assertIn("disallowed by robots.txt", str(ctx.exception))
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL])

    def test_specific_allow_still_works(self):
        transport = FakeTransport()
        self.add_robots(transport, ROBOTS_POLITE)
        allowed_url = "https://example.test/private/ok"
        transport.add(allowed_url, raw(allowed_url, body="allowed"))
        fetcher = self.make_fetcher(transport)

        response = fetcher.get(allowed_url)

        self.assertEqual(response.text, "allowed")
        self.assertEqual(len(transport.calls_for(ROBOTS_URL)), 1)

    def test_respect_robots_false_skips_robots_fetch(self):
        transport = FakeTransport()
        transport.add(PAGE, raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, respect_robots=False)

        self.assertEqual(fetcher.get(PAGE).text, "ok")
        self.assertEqual([call["url"] for call in transport.calls], [PAGE])

    def test_robots_404_allows_fetch(self):
        transport = FakeTransport()
        transport.add(ROBOTS_URL, raw(ROBOTS_URL, status=404, body="not found"))
        transport.add(PAGE, raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport)
        decision = fetcher.robots_decision(PAGE)

        self.assertTrue(decision.allowed)
        self.assertIn("404", decision.reason)
        self.assertEqual(decision.robots_url, ROBOTS_URL)
        self.assertEqual(fetcher.get(PAGE).text, "ok")

    def test_robots_403_blocks_page(self):
        transport = FakeTransport()
        transport.add(ROBOTS_URL, raw(ROBOTS_URL, status=403))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(RobotsDisallowed):
            fetcher.get(PAGE)
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL])

    def test_robots_fetch_failure_blocks_page_after_retries(self):
        transport = FakeTransport()
        transport.add(
            ROBOTS_URL,
            TransportError("dns failure"),
            TransportError("dns failure"),
            TransportError("dns failure"),
        )
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(RobotsDisallowed) as ctx:
            fetcher.get(PAGE)

        self.assertIn("unreachable", str(ctx.exception))
        self.assertEqual(len(transport.calls_for(ROBOTS_URL)), 3)
        self.assertEqual(transport.calls_for(PAGE), [])
        self.assertEqual(self.sleeps, [0.5, 1.0])

    def test_custom_user_agent_used_for_robots_and_headers(self):
        custom_ua = "MyBot/1.0 (+https://me.example/bot)"
        robots_text = "User-agent: MyBot\nDisallow: /nope\n\nUser-agent: *\nAllow: /\n"
        transport = FakeTransport()
        transport.add(ROBOTS_URL, raw(ROBOTS_URL, body=robots_text))
        transport.add(PAGE, raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, user_agent=custom_ua)

        self.assertEqual(fetcher.get(PAGE).text, "ok")
        with self.assertRaises(RobotsDisallowed):
            fetcher.get("https://example.test/nope")

        for call in transport.calls:
            self.assertEqual(call["headers"]["User-Agent"], custom_ua)
        self.assertEqual(transport.calls_for("https://example.test/nope"), [])
        self.assertEqual(len(transport.calls_for(ROBOTS_URL)), 1)

    def test_crawl_delay_is_a_floor_for_request_pacing(self):
        transport = FakeTransport()
        self.add_robots(transport, ROBOTS_DELAY)
        transport.add(PAGE, raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, default_delay=0.0)

        self.assertEqual(fetcher.get(PAGE).text, "ok")
        self.assertEqual(len(self.sleeps), 1)
        self.assertAlmostEqual(self.sleeps[0], 5.0, delta=0.2)

    def test_public_robots_decision(self):
        transport = FakeTransport()
        self.add_robots(transport, ROBOTS_SIMPLE)
        fetcher = self.make_fetcher(transport)

        allowed = fetcher.robots_decision(PAGE)
        denied = fetcher.robots_decision("https://example.test/private/x")

        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.reason, "allowed by robots.txt")
        self.assertIsNone(allowed.crawl_delay)
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, "disallowed by robots.txt")
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL])


class RetryTests(FetcherTestCase):
    def test_transient_503_and_network_error_are_retried(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=503), TransportError("connection reset"), raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, max_attempts=3, base_delay=0.5, max_delay=10.0)

        response = fetcher.get(PAGE, headers={"X-Custom": "42"})

        self.assertEqual(response.text, "ok")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(transport.calls_for(PAGE)), 3)
        self.assertEqual(self.sleeps, [0.5, 1.0])
        self.assertEqual(transport.calls_for(PAGE)[-1]["headers"]["X-Custom"], "42")

    def test_exhausted_5xx_raises_fetch_error(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=503), raw(PAGE, status=503), raw(PAGE, status=503))
        fetcher = self.make_fetcher(transport, max_attempts=3)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(PAGE)

        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("after 3 attempt(s)", str(ctx.exception))
        self.assertEqual(len(transport.calls_for(PAGE)), 3)
        self.assertEqual(self.sleeps, [0.5, 1.0])

    def test_exhausted_network_errors_raise_fetch_error(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, TransportError("a"), TransportError("b"), TransportError("c"))
        fetcher = self.make_fetcher(transport, max_attempts=3)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(PAGE)

        self.assertIsNone(ctx.exception.status)
        self.assertIn("request failed", str(ctx.exception))
        self.assertEqual(len(transport.calls_for(PAGE)), 3)

    def test_404_is_not_retried(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=404, body="missing"))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(PAGE)

        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(len(transport.calls_for(PAGE)), 1)
        self.assertEqual(self.sleeps, [])

    def test_429_honors_retry_after_header(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=429, headers={"Retry-After": "2"}), raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, rng=ZeroRng())

        self.assertEqual(fetcher.get(PAGE).text, "ok")
        self.assertEqual(self.sleeps, [2.0])

    def test_retry_after_is_capped(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=429, headers={"Retry-After": "999"}), raw(PAGE, body="ok"))
        fetcher = self.make_fetcher(transport, rng=ZeroRng(), retry_after_cap=5.0)

        self.assertEqual(fetcher.get(PAGE).text, "ok")
        self.assertEqual(self.sleeps, [5.0])

    def test_single_attempt_configuration(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=500))
        fetcher = self.make_fetcher(transport, max_attempts=1)

        with self.assertRaises(FetchError):
            fetcher.get(PAGE)
        self.assertEqual(len(transport.calls_for(PAGE)), 1)
        self.assertEqual(self.sleeps, [])


class RedirectTests(FetcherTestCase):
    def test_redirects_are_followed_and_final_url_is_used(self):
        transport = FakeTransport()
        self.add_robots(transport)
        go = "https://example.test/go"
        final = "https://example.test/final"
        transport.add(
            go,
            raw(go, status=302, headers={"Location": "final"}),
            raw(go, status=302, headers={"Location": "final"}),
        )
        transport.add(final, raw(final, body="landed"))
        fetcher = self.make_fetcher(transport)

        first = fetcher.get(go)
        self.assertEqual(first.url, final)
        self.assertEqual(first.text, "landed")
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL, go, final])

        second = fetcher.get(go)
        self.assertTrue(second.from_cache)
        self.assertEqual(second.url, final)
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL, go, final, go])

    def test_permanent_redirect_to_other_origin_is_followed(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(
            "https://other.test/robots.txt",
            raw("https://other.test/robots.txt", body="User-agent: *\nAllow: /\n"),
        )
        start = "https://example.test/old"
        end = "https://other.test/new"
        transport.add(start, raw(start, status=301, headers={"Location": end}))
        transport.add(end, raw(end, body="new home"))
        fetcher = self.make_fetcher(transport)

        response = fetcher.get(start)

        self.assertEqual(response.url, end)
        self.assertEqual(response.text, "new home")
        self.assertEqual(len(transport.calls_for(ROBOTS_URL)), 1)
        self.assertEqual(
            [call["url"] for call in transport.calls if call["url"] != ROBOTS_URL],
            [start, "https://other.test/robots.txt", end],
        )
        # The redirect target's origin got its own robots.txt check.
        self.assertEqual(len(transport.calls_for("https://other.test/robots.txt")), 1)

    def test_redirect_target_is_checked_against_robots(self):
        transport = FakeTransport()
        self.add_robots(transport)
        start = "https://example.test/start"
        transport.add(start, raw(start, status=302, headers={"Location": "/private/landing"}))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(RobotsDisallowed) as ctx:
            fetcher.get(start)

        self.assertEqual(ctx.exception.url, "https://example.test/private/landing")
        self.assertEqual([call["url"] for call in transport.calls], [ROBOTS_URL, start])

    def test_robots_disallowed_target_on_other_origin_is_not_requested(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add("https://other.test/robots.txt", raw("https://other.test/robots.txt", status=403))
        start = "https://example.test/start"
        transport.add(start, raw(start, status=302, headers={"Location": "https://other.test/x"}))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(RobotsDisallowed) as ctx:
            fetcher.get(start)

        self.assertEqual(ctx.exception.url, "https://other.test/x")
        self.assertEqual(
            [call["url"] for call in transport.calls],
            [ROBOTS_URL, start, "https://other.test/robots.txt"],
        )

    def test_redirect_without_location_raises(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=302))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(PAGE)

        self.assertEqual(ctx.exception.status, 302)
        self.assertIn("Location", str(ctx.exception))

    def test_too_many_redirects_raises(self):
        transport = FakeTransport()
        self.add_robots(transport)
        a = "https://example.test/a"
        b = "https://example.test/b"
        c = "https://example.test/c"
        d = "https://example.test/d"
        transport.add(a, raw(a, status=302, headers={"Location": b}))
        transport.add(b, raw(b, status=302, headers={"Location": c}))
        transport.add(c, raw(c, status=302, headers={"Location": d}))
        fetcher = self.make_fetcher(transport, max_redirects=2)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(a)

        self.assertIn("too many redirects", str(ctx.exception))
        self.assertEqual(
            [call["url"] for call in transport.calls if call["url"] != ROBOTS_URL],
            [a, b, c],
        )
        self.assertEqual(transport.calls_for(d), [])

    def test_304_is_an_error(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, status=304, body=""))
        fetcher = self.make_fetcher(transport)

        with self.assertRaises(FetchError) as ctx:
            fetcher.get(PAGE)
        self.assertEqual(ctx.exception.status, 304)


class ExtractIntegrationTests(FetcherTestCase):
    def test_fetch_extract_logs_provenance_for_every_row(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body=LISTING_HTML))
        fetcher = self.make_fetcher(transport)

        rows = fetcher.fetch_extract(PAGE, "article.book", LISTING_FIELDS)

        self.assertEqual(
            rows,
            [
                {"title": "Book One", "link": "https://example.test/one", "price": "£10.00"},
                {"title": "Book Two", "link": "https://example.test/two", "price": "£12.50"},
            ],
        )

        records = self.read_provenance()
        self.assertEqual(len(records), 2)
        first = records[0]
        self.assertEqual(first["url"], PAGE)
        self.assertEqual(first["selector"], "article.book")
        self.assertEqual(first["field_selectors"], LISTING_FIELDS)
        self.assertEqual(first["row_index"], 0)
        self.assertEqual(first["fields"], rows[0])
        self.assertEqual(first["content_hash"], content_hash(rows[0]))
        self.assertEqual(first["page_sha256"], hashlib.sha256(LISTING_HTML.encode("utf-8")).hexdigest())
        self.assertTrue(first["timestamp"].endswith("Z"))
        self.assertTrue(first["fetched_at"].endswith("Z"))
        self.assertEqual(records[1]["content_hash"], content_hash(rows[1]))

        verification = fetcher.provenance.verify()
        self.assertEqual(verification, {"ok": True, "rows": 2, "errors": []})

    def test_cached_page_still_logs_new_provenance_rows(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body=LISTING_HTML))
        fetcher = self.make_fetcher(transport)

        fetcher.fetch_extract(PAGE, "article.book", LISTING_FIELDS)
        calls_after_first = len(transport.calls)
        fetcher.fetch_extract(PAGE, "article.book", LISTING_FIELDS)

        self.assertEqual(len(transport.calls), calls_after_first, "second fetch should be cached")
        records = self.read_provenance()
        self.assertEqual(len(records), 4)
        self.assertEqual({record["page_sha256"] for record in records}, {records[0]["page_sha256"]})
        self.assertEqual(fetcher.provenance.verify()["rows"], 4)
        self.assertTrue(fetcher.provenance.verify()["ok"])

    def test_extract_with_fields_objects_and_row_selector_none(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body="<html><body><h1>Title</h1><p class='price'>£5</p></body></html>"))
        fetcher = self.make_fetcher(transport)

        rows = fetcher.fetch_extract(
            PAGE,
            None,
            {"title": "h1", "price": Field("p.price"), "missing": Field("p.nope", default="none")},
        )

        self.assertEqual(rows, [{"title": "Title", "price": "£5", "missing": "none"}])
        record = self.read_provenance()[0]
        self.assertEqual(record["selector"], "")
        self.assertEqual(record["field_selectors"]["missing"], "p.nope::default('none')")
        self.assertEqual(
            record["field_selectors"]["price"], "p.price"
        )

    def test_extract_raw_html_requires_url(self):
        fetcher = self.make_fetcher(FakeTransport())
        with self.assertRaises(ValueError):
            fetcher.extract("<h1>x</h1>", None, {"title": "h1"})

    def test_extract_raw_html_logs_page_hash(self):
        fetcher = self.make_fetcher(FakeTransport())
        html = "<ul><li class='item'><span>One</span></li><li class='item'><span>Two</span></li></ul>"

        rows = fetcher.extract(html, "li.item", {"name": "span"}, url="https://list.example/items")

        self.assertEqual(rows, [{"name": "One"}, {"name": "Two"}])
        records = self.read_provenance()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["page_sha256"], hashlib.sha256(html.encode("utf-8")).hexdigest())
        self.assertIsNone(records[0]["fetched_at"])
        self.assertEqual(fetcher.provenance.verify(), {"ok": True, "rows": 2, "errors": []})

    def test_log_false_skips_provenance(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body=LISTING_HTML))
        fetcher = self.make_fetcher(transport)

        rows = fetcher.fetch_extract(PAGE, "article.book", LISTING_FIELDS, log=False)

        self.assertEqual(len(rows), 2)
        self.assertFalse((self.tmp / "provenance.jsonl").exists())

    def test_provenance_can_be_disabled(self):
        transport = FakeTransport()
        self.add_robots(transport)
        transport.add(PAGE, raw(PAGE, body=LISTING_HTML))
        fetcher = self.make_fetcher(transport, provenance_path=None)

        rows = fetcher.fetch_extract(PAGE, "article.book", LISTING_FIELDS)

        self.assertEqual(len(rows), 2)
        self.assertIsNone(fetcher.provenance)
        self.assertFalse((self.tmp / "provenance.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
