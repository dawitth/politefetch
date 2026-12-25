import random
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime

from politefetch.retry import backoff_delay, parse_retry_after, retry_call


class ZeroRng:
    def uniform(self, a, b):
        return 0.0


class CeilingRng:
    def uniform(self, a, b):
        return b


class BackoffTests(unittest.TestCase):
    def test_full_jitter_stays_within_doubling_ceiling(self):
        rng = random.Random(42)
        base, cap = 0.25, 2.0
        seen = []
        for attempt in range(6):
            delay = backoff_delay(attempt, base_delay=base, max_delay=cap, rng=rng)
            ceiling = min(cap, base * (2 ** attempt))
            self.assertGreaterEqual(delay, 0.0)
            self.assertLessEqual(delay, ceiling)
            seen.append(delay)
        # Ceiling is reached at attempt 3 (0.25 * 8 = 2.0) and capped after that.
        self.assertLessEqual(max(seen), cap)

    def test_ceiling_is_used_when_rng_picks_the_top(self):
        self.assertEqual(backoff_delay(0, base_delay=0.5, max_delay=10.0, rng=CeilingRng()), 0.5)
        self.assertEqual(backoff_delay(1, base_delay=0.5, max_delay=10.0, rng=CeilingRng()), 1.0)
        self.assertEqual(backoff_delay(2, base_delay=0.5, max_delay=10.0, rng=CeilingRng()), 2.0)
        self.assertEqual(backoff_delay(10, base_delay=0.5, max_delay=10.0, rng=CeilingRng()), 10.0)
        self.assertEqual(backoff_delay(3, base_delay=1.0, max_delay=5.0, rng=CeilingRng()), 5.0)

    def test_zero_jitter_can_produce_zero(self):
        self.assertEqual(backoff_delay(3, rng=ZeroRng()), 0.0)

    def test_negative_attempt_rejected(self):
        with self.assertRaises(ValueError):
            backoff_delay(-1)

    def test_zero_base_delay(self):
        self.assertEqual(backoff_delay(4, base_delay=0.0, rng=CeilingRng()), 0.0)


class RetryAfterTests(unittest.TestCase):
    def test_seconds_and_float(self):
        self.assertEqual(parse_retry_after("2"), 2.0)
        self.assertEqual(parse_retry_after(" 1.5 "), 1.5)
        self.assertEqual(parse_retry_after("0"), 0.0)

    def test_invalid_or_missing(self):
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after(""))
        self.assertIsNone(parse_retry_after("soon"))
        self.assertIsNone(parse_retry_after("-3"))

    def test_http_date_in_future(self):
        now = 1_700_000_000.0
        header = format_datetime(datetime.fromtimestamp(now + 7, tz=timezone.utc), usegmt=True)
        self.assertAlmostEqual(parse_retry_after(header, now=now), 7.0, places=3)

    def test_http_date_in_past_clamps_to_zero(self):
        now = 1_700_000_000.0
        header = format_datetime(datetime.fromtimestamp(now - 30, tz=timezone.utc), usegmt=True)
        self.assertEqual(parse_retry_after(header, now=now), 0.0)


class RetryCallTests(unittest.TestCase):
    def test_retries_until_success_with_jittered_sleeps(self):
        calls, sleeps, retries = [], [], []

        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise ValueError(f"boom {len(calls)}")
            return "ok"

        result = retry_call(
            fn,
            max_attempts=4,
            base_delay=0.5,
            max_delay=10.0,
            rng=CeilingRng(),
            sleep=sleeps.append,
            on_retry=lambda exc, attempt, delay: retries.append((str(exc), attempt, delay)),
        )

        self.assertEqual(result, "ok")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(retries, [("boom 1", 1, 0.5), ("boom 2", 2, 1.0)])

    def test_exhaustion_raises_last_exception(self):
        calls, sleeps = [], []

        def fn():
            calls.append(1)
            raise RuntimeError(f"fail {len(calls)}")

        with self.assertRaisesRegex(RuntimeError, "fail 3"):
            retry_call(fn, max_attempts=3, base_delay=0.5, rng=CeilingRng(), sleep=sleeps.append)

        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_single_attempt_never_sleeps(self):
        sleeps = []

        def fn():
            raise RuntimeError("once")

        with self.assertRaises(RuntimeError):
            retry_call(fn, max_attempts=1, sleep=sleeps.append)
        self.assertEqual(sleeps, [])

    def test_non_retryable_exception_is_raised_immediately(self):
        calls, sleeps = [], []

        def fn():
            calls.append(1)
            raise KeyError("nope")

        with self.assertRaises(KeyError):
            retry_call(
                fn,
                max_attempts=5,
                sleep=sleeps.append,
                retry_if=lambda exc: isinstance(exc, ValueError),
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_retry_after_hint_extends_sleep_even_when_jitter_is_zero(self):
        calls, sleeps = [], []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("slow down")
            return "done"

        result = retry_call(
            fn,
            max_attempts=2,
            rng=ZeroRng(),
            sleep=sleeps.append,
            retry_after=lambda exc: 4.0,
        )

        self.assertEqual(result, "done")
        self.assertEqual(sleeps, [4.0])

    def test_retry_after_is_capped(self):
        calls, sleeps = [], []

        def fn():
            calls.append(1)
            raise RuntimeError("still limited")

        with self.assertRaises(RuntimeError):
            retry_call(
                fn,
                max_attempts=2,
                rng=ZeroRng(),
                sleep=sleeps.append,
                retry_after=lambda exc: 999.0,
                retry_after_cap=30.0,
            )
        self.assertEqual(sleeps, [30.0])

    def test_jitter_backoff_wins_when_longer_than_hint(self):
        calls, sleeps = [], []

        def fn():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("try again")
            return "done"

        result = retry_call(
            fn,
            max_attempts=2,
            base_delay=2.0,
            max_delay=10.0,
            rng=CeilingRng(),
            sleep=sleeps.append,
            retry_after=lambda exc: 0.5,
        )

        self.assertEqual(result, "done")
        self.assertEqual(sleeps, [2.0])

    def test_invalid_max_attempts(self):
        with self.assertRaises(ValueError):
            retry_call(lambda: None, max_attempts=0)


if __name__ == "__main__":
    unittest.main()
