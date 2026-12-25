import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from politefetch.cache import DiskCache

URL = "https://example.test/page"


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class DiskCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / "cache"
        self.clock = FakeClock()
        self.cache = DiskCache(self.dir, ttl=60.0, clock=self.clock)

    def put_page(self, url=URL, body=b"<html>hello</html>", **overrides):
        params = dict(
            status=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=body,
        )
        params.update(overrides)
        self.cache.put(url, **params)

    def test_put_then_get_roundtrip(self):
        body = b"<html>hello</html>"
        self.put_page(body=body)

        hit = self.cache.get(URL)

        self.assertIsNotNone(hit)
        self.assertEqual(hit.url, URL)
        self.assertEqual(hit.status, 200)
        self.assertEqual(hit.text, "<html>hello</html>")
        self.assertEqual(hit.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(hit.sha256, hashlib.sha256(body).hexdigest())
        self.assertEqual(hit.fetched_at, 1000.0)
        self.assertTrue(hit.from_cache)
        self.assertTrue(hit.ok)

    def test_fetched_at_defaults_to_cache_clock(self):
        self.put_page()
        hit = self.cache.get(URL)
        self.assertEqual(hit.fetched_at, 1000.0)

    def test_miss_for_unknown_url(self):
        self.assertIsNone(self.cache.get("https://example.test/other"))

    def test_ttl_boundary_and_expiry(self):
        self.put_page()
        self.clock.advance(60.0)
        self.assertIsNotNone(self.cache.get(URL), "age == ttl should still be fresh")
        self.clock.advance(0.001)
        self.assertIsNone(self.cache.get(URL))

    def test_put_refreshes_entry_after_expiry(self):
        self.put_page(body=b"old")
        self.clock.advance(61.0)
        self.assertIsNone(self.cache.get(URL))
        self.put_page(body=b"new")
        hit = self.cache.get(URL)
        self.assertEqual(hit.text, "new")

    def test_entries_are_keyed_by_url_hash(self):
        self.put_page()
        key = self.cache.key_for(URL)
        self.assertEqual(len(key), 64)
        self.assertTrue((self.dir / f"{key}.json").exists())
        self.assertTrue((self.dir / f"{key}.body").exists())
        meta = json.loads((self.dir / f"{key}.json").read_text("utf-8"))
        self.assertEqual(meta["url"], URL)

    def test_future_fetched_at_is_rejected(self):
        self.put_page()
        meta_path = next(self.dir.glob("*.json"))
        meta = json.loads(meta_path.read_text("utf-8"))
        meta["fetched_at"] = self.clock.now + 10
        meta_path.write_text(json.dumps(meta), "utf-8")
        self.assertIsNone(self.cache.get(URL))

    def test_corrupt_or_incomplete_entries_are_misses(self):
        self.put_page()
        meta_path = next(self.dir.glob("*.json"))
        body_path = next(self.dir.glob("*.body"))

        meta_path.write_text("{not json", "utf-8")
        self.assertIsNone(self.cache.get(URL))

        meta_path.write_text(json.dumps({"url": URL, "status": 200, "fetched_at": 1000.0}), "utf-8")
        body_path.unlink()
        self.assertIsNone(self.cache.get(URL))

    def test_missing_status_is_a_miss(self):
        self.put_page()
        meta_path = next(self.dir.glob("*.json"))
        meta = json.loads(meta_path.read_text("utf-8"))
        del meta["status"]
        meta_path.write_text(json.dumps(meta), "utf-8")
        self.assertIsNone(self.cache.get(URL))

    def test_charset_from_content_type_is_used(self):
        body = "café".encode("iso-8859-1")
        self.put_page(body=body, headers={"content-type": "text/html; charset=iso-8859-1"})
        hit = self.cache.get(URL)
        self.assertEqual(hit.text, "café")

    def test_non_ascii_body_roundtrips(self):
        body = "<p>café – naïve</p>".encode("utf-8")
        self.put_page(body=body)
        hit = self.cache.get(URL)
        self.assertEqual(hit.text, "<p>café – naïve</p>")

    def test_clear_removes_everything(self):
        self.put_page()
        self.put_page("https://example.test/two")
        self.assertEqual(self.cache.clear(), 2)
        self.assertIsNone(self.cache.get(URL))
        self.assertEqual(self.cache.clear(), 0)

    def test_cache_creates_missing_directory(self):
        nested = self.dir / "deep" / "nested"
        cache = DiskCache(nested, ttl=5.0, clock=self.clock)
        cache.put(URL, status=200, headers={}, body=b"ok")
        self.assertIsNotNone(cache.get(URL))


if __name__ == "__main__":
    unittest.main()
