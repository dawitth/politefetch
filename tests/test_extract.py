import unittest

from politefetch.extract import (
    Field,
    describe_field,
    extract_rows,
    parse_field,
)

HTML = """<!doctype html>
<html><body>
<h1>  The Catalogue  </h1>
<div id="catalogue">
  <article class="book">
    <h3 class="title"><a href="/books/one" title="Book One">Book One</a></h3>
    <p class="price"> £10.00 </p>
    <span class="tag">classic</span><span class="tag">fiction</span>
    <span class="note">  line one
       line two </span>
  </article>
  <article class="book">
    <h3 class="title"><a href="https://cdn.example/books/two" title="Book Two">Book Two</a></h3>
    <p class="price">£12.50</p>
  </article>
  <article class="book empty"></article>
</div>
</body></html>
"""

BASE = "https://books.example/catalogue/"


class FieldSpecTests(unittest.TestCase):
    def test_plain_selector_is_text(self):
        field = parse_field("p.price")
        self.assertEqual(field, Field(selector="p.price"))
        self.assertIsNone(field.attr)
        self.assertFalse(field.all)

    def test_attr_shorthand(self):
        field = parse_field("h3 a::attr(href)")
        self.assertEqual(field.selector, "h3 a")
        self.assertEqual(field.attr, "href")

    def test_attr_shorthand_whitespace_tolerated(self):
        field = parse_field("  a::attr( title )  ")
        self.assertEqual(field.selector, "a")
        self.assertEqual(field.attr, "title")

    def test_field_instance_passes_through(self):
        original = Field("span.tag", all=True, join=",")
        self.assertIs(parse_field(original), original)

    def test_empty_spec_means_the_row_node_itself(self):
        self.assertEqual(parse_field("   "), Field(selector=""))

    def test_non_string_spec_rejected(self):
        with self.assertRaises(TypeError):
            parse_field(123)

    def test_describe_field_is_canonical(self):
        self.assertEqual(describe_field("h3 a::attr(href)"), "h3 a::attr(href)")
        self.assertEqual(describe_field(Field("p.price")), "p.price")
        self.assertEqual(
            describe_field(Field("span.tag", all=True, join=",")),
            "span.tag::all(join=',')",
        )
        self.assertEqual(
            describe_field(Field("span.missing", default="n/a")),
            "span.missing::default('n/a')",
        )


class ExtractRowsTests(unittest.TestCase):
    def setUp(self):
        self.fields = {
            "title": "h3.title a::attr(title)",
            "link": "h3.title a::attr(href)",
            "price": "p.price",
            "tags": Field("span.tag", all=True, join=","),
            "note": "span.note",
            "missing": "span.missing",
            "fallback": Field("span.missing", default="—"),
        }

    def test_extracts_each_row_in_order(self):
        rows = extract_rows(HTML, "article.book", self.fields, base_url=BASE)

        self.assertEqual(len(rows), 3)
        first = rows[0]
        self.assertEqual(first["title"], "Book One")
        self.assertEqual(first["link"], "https://books.example/books/one")
        self.assertEqual(first["price"], "£10.00")
        self.assertEqual(first["tags"], "classic,fiction")
        self.assertEqual(first["note"], "line one line two")
        self.assertIsNone(first["missing"])
        self.assertEqual(first["fallback"], "—")

    def test_absolute_urls_are_left_alone(self):
        rows = extract_rows(HTML, "article.book", self.fields, base_url=BASE)
        self.assertEqual(rows[1]["link"], "https://cdn.example/books/two")

    def test_no_base_url_keeps_relative_hrefs(self):
        rows = extract_rows(HTML, "article.book", self.fields)
        self.assertEqual(rows[0]["link"], "/books/one")

    def test_empty_row_yields_defaults_and_none(self):
        rows = extract_rows(HTML, "article.book", self.fields, base_url=BASE)
        empty = rows[2]
        self.assertIsNone(empty["title"])
        self.assertIsNone(empty["link"])
        self.assertIsNone(empty["price"])
        self.assertIsNone(empty["tags"])
        self.assertEqual(empty["fallback"], "—")

    def test_none_row_selector_treats_document_as_one_row(self):
        rows = extract_rows(HTML, None, {"heading": "h1", "price": "p.price"})
        self.assertEqual(rows, [{"heading": "The Catalogue", "price": "£10.00"}])

        rows = extract_rows(HTML, "", {"heading": "h1"})
        self.assertEqual(rows, [{"heading": "The Catalogue"}])

    def test_missing_row_selector_returns_empty_list(self):
        self.assertEqual(extract_rows(HTML, "article.nope", self.fields), [])

    def test_all_fields_can_use_empty_selector_for_row_itself(self):
        fields = {
            "text": "",
            "href": Field("", attr="href"),
        }
        rows = extract_rows(
            '<a class="row" href="/x"> linked  text </a>',
            "a.row",
            fields,
            base_url="https://site.test/root/",
        )
        self.assertEqual(rows, [{"text": "linked text", "href": "https://site.test/x"}])

    def test_attr_text_reads_visible_text(self):
        rows = extract_rows(HTML, "p.price", {"price": Field("", attr="text")})
        self.assertEqual([row["price"] for row in rows], ["£10.00", "£12.50"])

    def test_attr_text_selector_shorthand(self):
        rows = extract_rows(HTML, None, {"price": "p.price::attr(text)"})
        self.assertEqual(rows, [{"price": "£10.00"}])

    def test_field_attr_list_is_joined(self):
        html = '<div class="row"><a class="a b" href="/x">x</a></div>'
        rows = extract_rows(html, "div.row", {"classes": "a::attr(class)"})
        self.assertEqual(rows, [{"classes": "a b"}])

    def test_missing_attribute_is_none(self):
        rows = extract_rows(HTML, "article.book", {"title": "h3.title a::attr(data-nope)"})
        self.assertEqual([row["title"] for row in rows], [None, None, None])

    def test_all_true_with_no_matches_uses_default(self):
        rows = extract_rows(HTML, "article.book", {"tags": Field("span.none", all=True, default="none")})
        self.assertEqual([row["tags"] for row in rows], ["none", "none", "none"])

    def test_field_order_is_preserved(self):
        rows = extract_rows(HTML, "article.book", {"a": "p.price", "b": "h3.title a::attr(title)"})
        self.assertEqual(list(rows[0].keys()), ["a", "b"])

    def test_empty_fields_rejected(self):
        with self.assertRaises(ValueError):
            extract_rows(HTML, "article.book", {})


if __name__ == "__main__":
    unittest.main()
