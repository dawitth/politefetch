import unittest

from politefetch.ratelimit import PerHostRateLimiter


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class PerHostRateLimiterTests(unittest.TestCase):
    def test_same_host_waits_between_requests(self):
        fake = FakeClock()
        limiter = PerHostRateLimiter(default_delay=1.0, clock=fake.clock, sleep=fake.sleep)

        self.assertEqual(limiter.wait("example.com"), 0.0)
        self.assertEqual(limiter.wait("example.com"), 1.0)
        self.assertEqual(limiter.wait("example.com"), 1.0)
        self.assertEqual(fake.sleeps, [1.0, 1.0])

    def test_hosts_are_independent(self):
        sleeps = []
        limiter = PerHostRateLimiter(
            default_delay=1.0,
            clock=lambda: 0.0,
            sleep=sleeps.append,
        )

        self.assertEqual(limiter.wait("a.example"), 0.0)
        self.assertEqual(limiter.wait("b.example"), 0.0)  # not delayed by a's slot
        self.assertEqual(limiter.wait("b.example"), 1.0)
        self.assertEqual(limiter.wait("a.example"), 1.0)  # a keeps its own slot
        self.assertEqual(sleeps, [1.0, 1.0])

    def test_host_keys_are_case_insensitive(self):
        fake = FakeClock()
        limiter = PerHostRateLimiter(default_delay=2.0, clock=fake.clock, sleep=fake.sleep)

        limiter.wait("Example.COM")
        self.assertEqual(limiter.wait("example.com"), 2.0)

    def test_per_host_override_and_override_only_increases_delay(self):
        limiter = PerHostRateLimiter(
            default_delay=1.0,
            per_host={"Slow.Example": 3.0},
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        self.assertEqual(limiter.delay_for("slow.example"), 3.0)
        self.assertEqual(limiter.delay_for("slow.example", 1.0), 3.0)
        self.assertEqual(limiter.delay_for("slow.example", 5.0), 5.0)
        self.assertEqual(limiter.delay_for("other.example"), 1.0)
        self.assertEqual(limiter.delay_for("other.example", 2.0), 2.0)
        self.assertEqual(limiter.delay_for("other.example", 0.2), 1.0)

    def test_slots_are_reserved_before_sleeping(self):
        sleeps = []
        limiter = PerHostRateLimiter(
            default_delay=1.0,
            clock=lambda: 0.0,
            sleep=sleeps.append,
        )

        self.assertEqual(limiter.wait("h.example"), 0.0)
        self.assertEqual(limiter.wait("h.example"), 1.0)
        self.assertEqual(limiter.wait("h.example"), 2.0)
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_zero_delay_never_sleeps(self):
        sleeps = []
        limiter = PerHostRateLimiter(default_delay=0.0, sleep=sleeps.append)

        self.assertEqual(limiter.wait("h.example"), 0.0)
        self.assertEqual(limiter.wait("h.example"), 0.0)
        self.assertEqual(sleeps, [])

    def test_negative_default_delay_rejected(self):
        with self.assertRaises(ValueError):
            PerHostRateLimiter(default_delay=-0.1)


if __name__ == "__main__":
    unittest.main()
