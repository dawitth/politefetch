import contextlib
import functools
import io
import json
import shutil
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from politefetch import cli
from politefetch.provenance import ProvenanceLog

PAGE_HTML = """<html><body>
<article class="card"><h2>One</h2><a href="/one">go</a></article>
<article class="card"><h2>Two</h2><a href="/two">go</a></article>
</body></html>"""


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="politefetch-cli-")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.tmp = Path(self._tmp)

        self.site = self.tmp / "site"
        (self.site / "private").mkdir(parents=True)
        (self.site / "robots.txt").write_text(
            "User-agent: *\nDisallow: /private/\n", encoding="utf-8"
        )
        (self.site / "index.html").write_text(PAGE_HTML, encoding="utf-8")
        (self.site / "private" / "secret.html").write_text(
            "<html><body><h2>Secret</h2></body></html>", encoding="utf-8"
        )

        handler = functools.partial(QuietHandler, directory=str(self.site))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.page_url = self.base + "/index.html"

        self.cache_dir = str(self.tmp / "cache")
        self.prov_path = str(self.tmp / "provenance.jsonl")

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def extract_args(self, *extra):
        return [
            "extract",
            self.page_url,
            "--row-selector",
            "article.card",
            "--field",
            "name=h2",
            "--field",
            "link=a::attr(href)",
            "--delay",
            "0",
            "--cache-dir",
            self.cache_dir,
            "--provenance",
            self.prov_path,
            "--user-agent",
            "PoliteFetchTest/0.1",
            *extra,
        ]


class ExtractCommandTests(CliTestCase):
    def test_extract_prints_jsonl_and_writes_provenance(self):
        code, out, err = self.run_cli(self.extract_args())

        self.assertEqual(code, 0, err)
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(
            rows,
            [
                {"name": "One", "link": self.base + "/one"},
                {"name": "Two", "link": self.base + "/two"},
            ],
        )
        self.assertIn("provenance:", err)
        self.assertIn("2 row(s)", err)

        lines = Path(self.prov_path).read_text("utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        first = json.loads(lines[0])
        self.assertEqual(first["url"], self.page_url)
        self.assertEqual(first["selector"], "article.card")
        self.assertEqual(first["field_selectors"], {"name": "h2", "link": "a::attr(href)"})
        self.assertEqual(first["fields"], rows[0])

    def test_extract_writes_out_file_and_summary(self):
        out_file = self.tmp / "rows" / "books.jsonl"
        code, out, err = self.run_cli(self.extract_args("--out", str(out_file)))

        self.assertEqual(code, 0, err)
        self.assertIn("wrote 2 row(s)", out)
        rows = [json.loads(line) for line in out_file.read_text("utf-8").splitlines()]
        self.assertEqual([row["name"] for row in rows], ["One", "Two"])
        self.assertNotIn('"name"', out)

    def test_extract_no_provenance(self):
        code, out, err = self.run_cli(self.extract_args("--no-provenance"))

        self.assertEqual(code, 0, err)
        self.assertEqual(len(out.splitlines()), 2)
        self.assertNotIn("provenance:", err)
        self.assertFalse(Path(self.prov_path).exists())

    def test_extract_no_cache_still_works(self):
        code, out, err = self.run_cli(self.extract_args("--no-cache"))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(out.splitlines()), 2)

    def test_second_run_uses_cache(self):
        code, first_out, err = self.run_cli(self.extract_args())
        self.assertEqual(code, 0, err)

        # Stop the origin server: a cached second run must still succeed.
        self._stop_server()

        code, second_out, err = self.run_cli(self.extract_args())
        self.assertEqual(code, 0, err)
        self.assertEqual(first_out, second_out)
        self.assertEqual(len(Path(self.prov_path).read_text("utf-8").splitlines()), 4)

    def test_disallowed_url_fails_without_provenance(self):
        code, out, err = self.run_cli(
            [
                "extract",
                self.base + "/private/secret.html",
                "--field",
                "name=h2",
                "--delay",
                "0",
                "--cache-dir",
                self.cache_dir,
                "--provenance",
                self.prov_path,
                "--user-agent",
                "PoliteFetchTest/0.1",
            ]
        )

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("robots.txt disallows", err)
        self.assertFalse(Path(self.prov_path).exists())

    def test_server_error_status_fails_cleanly(self):
        code, out, err = self.run_cli(
            [
                "extract",
                self.base + "/missing.html",
                "--field",
                "name=h2",
                "--delay",
                "0",
                "--max-attempts",
                "1",
                "--cache-dir",
                self.cache_dir,
                "--provenance",
                self.prov_path,
            ]
        )

        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("HTTP 404", err)

    def test_field_validation_errors(self):
        cases = [
            ([], "at least one --field"),
            (["--field", "nope"], "--field expects NAME=SELECTOR"),
            (["--field", "=h2"], "--field expects NAME=SELECTOR"),
            (["--field", "x="], "--field expects NAME=SELECTOR"),
            (["--field", "a=h2", "--field", "a=p"], "duplicate field"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                argv = ["extract", self.page_url, "--cache-dir", self.cache_dir, *extra]
                code, out, err = self.run_cli(argv)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertIn(message, err)


class RobotsCommandTests(CliTestCase):
    def test_robots_allowed_exits_zero(self):
        code, out, err = self.run_cli(["robots", self.page_url, "--delay", "0"])

        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["url"], self.page_url)
        self.assertTrue(payload["allowed"])
        self.assertEqual(payload["reason"], "allowed by robots.txt")
        self.assertIsNone(payload["crawl_delay"])
        self.assertEqual(payload["robots_url"], self.base + "/robots.txt")
        self.assertIn("user_agent", payload)

    def test_robots_disallowed_exits_two(self):
        code, out, err = self.run_cli(
            ["robots", self.base + "/private/secret.html", "--delay", "0"]
        )

        self.assertEqual(code, 2, err)
        payload = json.loads(out)
        self.assertFalse(payload["allowed"])
        self.assertIn("disallowed", payload["reason"])

    def test_robots_custom_user_agent(self):
        code, out, err = self.run_cli(
            [
                "robots",
                self.page_url,
                "--user-agent",
                "PoliteFetchTest/0.1",
                "--delay",
                "0",
            ]
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["user_agent"], "PoliteFetchTest/0.1")


class VerifyCommandTests(CliTestCase):
    def make_log(self, tamper=False):
        log = ProvenanceLog(self.prov_path, run_id="cli-test")
        log.log(
            url="https://books.example/",
            selector="article.book",
            field_selectors={"title": "h2"},
            rows=[{"title": "One"}, {"title": "Two"}],
        )
        if tamper:
            lines = Path(self.prov_path).read_text("utf-8").splitlines()
            record = json.loads(lines[0])
            record["fields"]["title"] = "Edited"
            lines[0] = json.dumps(record)
            Path(self.prov_path).write_text("\n".join(lines) + "\n", "utf-8")

    def test_verify_valid_log(self):
        self.make_log()
        code, out, err = self.run_cli(["verify", self.prov_path])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"ok": True, "rows": 2, "errors": []})

    def test_verify_tampered_log_exits_one(self):
        self.make_log(tamper=True)
        code, out, err = self.run_cli(["verify", self.prov_path])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["errors"][0]["error"], "content_hash mismatch")

    def test_verify_missing_log_exits_one(self):
        code, out, err = self.run_cli(["verify", str(self.tmp / "nope.jsonl")])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["ok"])


if __name__ == "__main__":
    unittest.main()
