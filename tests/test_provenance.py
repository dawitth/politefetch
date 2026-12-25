import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from politefetch.provenance import (
    SCHEMA,
    ProvenanceLog,
    canonical_json,
    content_hash,
    iso_utc,
)

ROWS = [
    {"title": "Book One", "price": "£10.00", "link": "https://books.example/one"},
    {"title": "Book Two", "price": "£12.50", "link": "https://books.example/two"},
]
FIELDS = {"title": "h3 a::attr(title)", "price": "p.price", "link": "h3 a::attr(href)"}
PAGE_SHA = "a" * 64


class HashTests(unittest.TestCase):
    def test_content_hash_is_order_independent(self):
        first = content_hash({"b": "2", "a": "1"})
        second = content_hash({"a": "1", "b": "2"})
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("sha256:"))
        self.assertEqual(len(first), len("sha256:") + 64)

    def test_content_hash_changes_with_content(self):
        self.assertNotEqual(content_hash({"a": "1"}), content_hash({"a": "2"}))
        self.assertNotEqual(content_hash({"a": None}), content_hash({"a": ""}))

    def test_unicode_is_not_escaped(self):
        self.assertIn("£", canonical_json({"price": "£10.00"}))

    def test_iso_utc(self):
        self.assertEqual(iso_utc(0), "1970-01-01T00:00:00.000Z")
        self.assertIsNone(iso_utc(None))


class ProvenanceLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "provenance.jsonl"
        self.log = ProvenanceLog(self.path, run_id="run-abc")

    def read_records(self):
        return [json.loads(line) for line in self.path.read_text("utf-8").splitlines()]

    def test_log_writes_one_record_per_row(self):
        records = self.log.log(
            url="https://books.example/catalogue/page-1.html",
            selector="article.book",
            field_selectors=FIELDS,
            rows=ROWS,
            page_sha256=PAGE_SHA,
            fetched_at="2026-12-25T18:59:00.000Z",
            timestamp="2026-12-25T19:00:00.000Z",
        )

        self.assertEqual(len(records), 2)
        lines = self.read_records()
        self.assertEqual(lines, records)

        first = lines[0]
        self.assertEqual(first["schema"], SCHEMA)
        self.assertEqual(first["run_id"], "run-abc")
        self.assertEqual(first["timestamp"], "2026-12-25T19:00:00.000Z")
        self.assertEqual(first["url"], "https://books.example/catalogue/page-1.html")
        self.assertEqual(first["selector"], "article.book")
        self.assertEqual(first["field_selectors"], FIELDS)
        self.assertEqual(first["row_index"], 0)
        self.assertEqual(first["fields"], ROWS[0])
        self.assertEqual(first["content_hash"], content_hash(ROWS[0]))
        self.assertEqual(first["page_sha256"], PAGE_SHA)
        self.assertEqual(first["fetched_at"], "2026-12-25T18:59:00.000Z")
        self.assertEqual(lines[1]["row_index"], 1)
        self.assertEqual(lines[1]["content_hash"], content_hash(ROWS[1]))

    def test_log_appends_across_calls(self):
        self.log.log(url="https://a.test/", selector="li", field_selectors={}, rows=[{"x": "1"}])
        self.log.log(url="https://b.test/", selector="li", field_selectors={}, rows=[{"x": "2"}])
        lines = self.read_records()
        self.assertEqual([line["url"] for line in lines], ["https://a.test/", "https://b.test/"])
        self.assertEqual([line["run_id"] for line in lines], ["run-abc", "run-abc"])

    def test_timestamp_defaults_to_utc_now(self):
        self.log.log(url="https://a.test/", selector="li", field_selectors={}, rows=[{"x": "1"}])
        timestamp = self.read_records()[0]["timestamp"]
        self.assertTrue(timestamp.endswith("Z"), timestamp)
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        self.assertIsNotNone(parsed.tzinfo)

    def test_empty_rows_write_nothing(self):
        records = self.log.log(url="https://a.test/", selector="li", field_selectors={}, rows=[])
        self.assertEqual(records, [])
        self.assertFalse(self.path.exists())

    def test_run_ids_are_unique_by_default(self):
        first = ProvenanceLog(Path(self._tmp.name) / "one.jsonl")
        second = ProvenanceLog(Path(self._tmp.name) / "two.jsonl")
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertEqual(len(first.run_id), 12)

    def test_verify_accepts_untampered_log(self):
        self.log.log(
            url="https://books.example/",
            selector="article.book",
            field_selectors=FIELDS,
            rows=ROWS,
        )
        result = self.log.verify()
        self.assertEqual(result, {"ok": True, "rows": 2, "errors": []})

    def test_verify_detects_edited_fields(self):
        self.log.log(
            url="https://books.example/",
            selector="article.book",
            field_selectors=FIELDS,
            rows=ROWS,
        )
        lines = self.path.read_text("utf-8").splitlines()
        tampered = json.loads(lines[1])
        tampered["fields"]["price"] = "£0.01"
        lines[1] = json.dumps(tampered, ensure_ascii=False)
        self.path.write_text("\n".join(lines) + "\n", "utf-8")

        result = self.log.verify()
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"], 2)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["line"], 2)
        self.assertEqual(result["errors"][0]["error"], "content_hash mismatch")

    def test_verify_detects_invalid_json_and_keeps_checking(self):
        self.log.log(url="https://a.test/", selector="li", field_selectors={}, rows=[ROWS[0]])
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write("not json at all\n")
        self.log.log(url="https://a.test/", selector="li", field_selectors={}, rows=[ROWS[1]])

        result = self.log.verify()
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"], 3)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["line"], 2)
        self.assertIn("invalid JSON", result["errors"][0]["error"])

    def test_verify_detects_missing_keys_and_wrong_schema(self):
        base = {
            "schema": SCHEMA,
            "timestamp": "2026-01-01T00:00:00.000Z",
            "url": "https://a.test/",
            "selector": "li",
            "fields": {"x": "1"},
            "content_hash": content_hash({"x": "1"}),
        }
        missing_url = {k: v for k, v in base.items() if k != "url"}
        wrong_schema = {**base, "schema": "something.else"}
        self.path.write_text(
            "\n".join(json.dumps(item) for item in (missing_url, wrong_schema)) + "\n",
            "utf-8",
        )

        result = self.log.verify()
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"], 2)
        self.assertIn("missing keys: url", result["errors"][0]["error"])
        self.assertIn("unexpected schema", result["errors"][1]["error"])

    def test_verify_missing_file_is_not_ok(self):
        missing = ProvenanceLog(Path(self._tmp.name) / "nope.jsonl")
        result = missing.verify()
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"], 0)
        self.assertIn("cannot read log", result["errors"][0]["error"])


if __name__ == "__main__":
    unittest.main()
