import unittest

from politefetch.robots import RobotsCache

UA = "PoliteFetch/0.1 (+https://example.test/bot)"

ROBOTS = """\
User-agent: *
Disallow: /private/
Crawl-delay: 9

User-agent: PoliteFetch
Allow: /private/ok
Disallow: /private/
Crawl-delay: 2
"""

ROBOTS_404 = (404, "not found")


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Harness:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        if isinstance(self.response, list):
            current = self.response.pop(0) if self.response else (404, "")
        else:
            current = self.response
        if isinstance(current, Exception):
            raise current
        return current


class RobotsCacheTests(unittest.TestCase):
    def test_specific_agent_group_allows_and_disallows(self):
        harness = Harness((200, ROBOTS))
        robots = RobotsCache(harness.fetch, user_agent=UA)

        self.assertTrue(robots.check("https://site.test/").allowed)
        self.assertTrue(robots.check("https://site.test/products").allowed)
        self.assertFalse(robots.check("https://site.test/private/secret").allowed)
        self.assertTrue(robots.check("https://site.test/private/ok").allowed)
        self.assertTrue(robots.can_fetch("https://site.test/private/ok"))
        self.assertFalse(robots.can_fetch("https://site.test/private/no"))

    def test_crawl_delay_read_for_matching_agent(self):
        harness = Harness((200, ROBOTS))
        robots = RobotsCache(harness.fetch, user_agent=UA)
        self.assertEqual(robots.crawl_delay("https://site.test/page"), 2.0)
        self.assertEqual(robots.check("https://site.test/page").crawl_delay, 2.0)

        other = RobotsCache(Harness((200, ROBOTS)).fetch, user_agent="OtherBot/3.0")
        self.assertEqual(other.crawl_delay("https://site.test/page"), 9.0)
        self.assertFalse(other.can_fetch("https://site.test/private/ok"))

    def test_robots_txt_is_fetched_once_per_origin(self):
        harness = Harness((200, ROBOTS))
        robots = RobotsCache(harness.fetch, user_agent=UA)

        robots.check("https://site.test/a")
        robots.check("https://site.test/b")
        robots.check("https://site.test/c")

        self.assertEqual(harness.calls, ["https://site.test/robots.txt"])

    def test_robots_cache_is_per_origin(self):
        harness = Harness((200, ROBOTS))
        robots = RobotsCache(harness.fetch, user_agent=UA)

        robots.check("https://site.test/a")
        robots.check("http://site.test/a")
        robots.check("https://other.test/a")

        self.assertEqual(
            harness.calls,
            [
                "https://site.test/robots.txt",
                "http://site.test/robots.txt",
                "https://other.test/robots.txt",
            ],
        )

    def test_cache_expires_after_ttl(self):
        clock = FakeClock()
        harness = Harness([(200, ROBOTS), (200, ROBOTS)])
        robots = RobotsCache(harness.fetch, user_agent=UA, ttl=60.0, clock=clock)

        robots.check("https://site.test/")
        clock.advance(61.0)
        robots.check("https://site.test/")
        self.assertEqual(len(harness.calls), 2)

    def test_404_means_no_rules_and_allows(self):
        harness = Harness(ROBOTS_404)
        robots = RobotsCache(harness.fetch, user_agent=UA)

        decision = robots.check("https://site.test/anything")

        self.assertTrue(decision.allowed)
        self.assertIn("404", decision.reason)
        self.assertIsNone(decision.crawl_delay)
        self.assertEqual(decision.robots_url, "https://site.test/robots.txt")

    def test_other_4xx_also_allows(self):
        for status in (400, 410, 418, 451):
            with self.subTest(status=status):
                robots = RobotsCache(Harness((status, "")).fetch, user_agent=UA)
                self.assertTrue(robots.can_fetch("https://site.test/page"))

    def test_401_and_403_disallow_everything(self):
        for status in (401, 403):
            with self.subTest(status=status):
                robots = RobotsCache(Harness((status, "")).fetch, user_agent=UA)
                decision = robots.check("https://site.test/")
                self.assertFalse(decision.allowed)
                self.assertIn(str(status), decision.reason)

    def test_5xx_disallows_conservatively_and_retries_after_error_ttl(self):
        clock = FakeClock()
        harness = Harness([(503, "unavailable"), (200, ROBOTS)])
        robots = RobotsCache(
            harness.fetch, user_agent=UA, ttl=3600.0, error_ttl=10.0, clock=clock
        )

        self.assertFalse(robots.check("https://site.test/").allowed)
        clock.advance(11.0)
        self.assertTrue(robots.check("https://site.test/").allowed)
        self.assertEqual(len(harness.calls), 2)

    def test_network_failure_disallows_conservatively(self):
        robots = RobotsCache(Harness(OSError("boom")).fetch, user_agent=UA)
        decision = robots.check("https://site.test/page")
        self.assertFalse(decision.allowed)
        self.assertIn("unreachable", decision.reason)

    def test_unexpected_3xx_disallows(self):
        robots = RobotsCache(Harness((302, "")).fetch, user_agent=UA)
        self.assertFalse(robots.can_fetch("https://site.test/"))

    def test_query_string_participates_in_matching(self):
        text = "User-agent: *\nDisallow: /search?q=\n"
        robots = RobotsCache(Harness((200, text)).fetch, user_agent=UA)
        self.assertFalse(robots.can_fetch("https://site.test/search?q=shoes"))
        self.assertTrue(robots.can_fetch("https://site.test/search/?q=shoes"))

    def test_decision_as_dict(self):
        robots = RobotsCache(Harness((200, ROBOTS)).fetch, user_agent=UA)
        data = robots.check("https://site.test/page").as_dict()
        self.assertEqual(
            data,
            {
                "allowed": True,
                "reason": "allowed by robots.txt",
                "crawl_delay": 2.0,
                "robots_url": "https://site.test/robots.txt",
            },
        )

    def test_invalid_url_rejected(self):
        robots = RobotsCache(Harness((200, ROBOTS)).fetch, user_agent=UA)
        for bad in ("ftp://site.test/file", "not a url", "/relative"):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    robots.check(bad)

    def test_empty_user_agent_rejected(self):
        for bad in ("", "   ", "*", "*/1.0"):
            with self.subTest(user_agent=bad):
                with self.assertRaises(ValueError):
                    RobotsCache(Harness((200, ROBOTS)).fetch, user_agent=bad)

    def test_bare_product_token_is_accepted(self):
        robots = RobotsCache(Harness((200, ROBOTS)).fetch, user_agent="PoliteFetch")
        self.assertEqual(robots.agent_token, "PoliteFetch")
        self.assertTrue(robots.can_fetch("https://site.test/private/ok"))


if __name__ == "__main__":
    unittest.main()
