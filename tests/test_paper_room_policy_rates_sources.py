"""Opt-in, read-only ECB transport tests. No network requests."""
from datetime import datetime, timezone
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_bls_sources import response
    from .test_paper_room_fx import sample as xml
    from .test_paper_room_policy_rates import AT, ms, policy, receipt, sample
else:
    from test_paper_room_bls_sources import response
    from test_paper_room_fx import sample as xml
    from test_paper_room_policy_rates import AT, ms, policy, receipt, sample


KEY = "ecb_policy"


class PublicPolicyHTTP(TestCase):
    def test_fixed_url_utf8_no_redirect_or_truncation(self):
        opener = self.enterContext(patch.object(sources, "build_opener"))
        read = opener.return_value.open
        url = "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/key_ecb_interest_rates/html/index.en.html"
        raw = sample()
        read.return_value = response(url, raw)
        self.assertEqual(sources._fetch(KEY), raw)
        self.assertTrue(read.return_value.closed)
        req, = read.call_args.args
        self.assertEqual((req.full_url, req.get_method(), req.data), (url, "GET", None))
        self.assertEqual(req.header_items(), [("Accept", "text/html")])
        self.assertEqual(read.call_args.kwargs["timeout"], 6)
        handler, = opener.call_args.args
        self.assertIsNone(handler.redirect_request(req, None, 302, "", {}, "https://invalid.test"))
        duplicate = response(url, raw)
        duplicate.headers["Content-Type"] = "text/html"
        for bad in (response(url, raw, None), duplicate, response(url, raw, "text/xml"),
                    response(url, raw, "text/html; charset=UTF-16"), response(url, raw, status=206),
                    response("https://invalid.test", raw), response(url, raw.ljust(policy.SIZE_LIMIT+1))):
            read.return_value = bad
            with self.assertRaises(ValueError):
                sources._fetch(KEY)
            self.assertTrue(bad.closed)


class PolicyPoll(TestCase):
    def setUp(self):
        self.ms = AT
        self.thread = self.enterContext(patch.object(sources, "Thread"))
        self.fetch = self.enterContext(patch.object(sources, "_fetch"))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.ms/1000))
        self.reader = sources.Sources(self.clock, ecb_policy=True)

    def clock(self):
        return datetime.fromtimestamp(self.ms/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def finish(self, body, key=KEY):
        task, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == key]
        self.thread.reset_mock()
        self.fetch.reset_mock()
        self.fetch.side_effect = body if isinstance(body, Exception) or callable(body) else None
        self.fetch.return_value = body
        task["target"](*task["args"])
        self.fetch.assert_called_once_with(key)
        return self.poll()

    def test_reuse_immutable_observation_then_drop_on_invalid_refresh(self):
        disabled = sources.Sources(self.clock).poll(self.clock(), {}, blocked=True)
        self.assertNotIn(KEY, disabled["source_coverage"])
        self.thread.reset_mock()
        for _ in range(2):
            data = self.poll()
            self.assertEqual(data["source_coverage"][KEY], "COLLECTING")
            self.assertNotIn("fx", data["source_coverage"])
            self.assertNotIn(KEY, data["sources"])
        first = self.finish(sample())
        self.assertEqual(first["sources"][KEY], receipt(AT))
        self.assertEqual(first["source_coverage"][KEY], "READY")
        first["sources"][KEY]["current"]["deposit"] = "3.00"
        for age in (0, I, policy.MAX_AGE_MS):
            self.ms = AT + age
            self.assertEqual(self.poll()["sources"][KEY], receipt(AT))
        self.thread.assert_not_called()
        self.ms += 1
        state = self.poll()
        self.assertEqual(state["source_coverage"][KEY], "COLLECTING")
        self.assertNotIn(KEY, state["sources"])
        failed = self.finish(b"malformed")
        self.assertEqual(failed["source_coverage"][KEY], "INVALID")
        self.assertNotIn(KEY, failed["sources"])
        self.thread.assert_not_called()

    def test_ecb_workers_serialize_and_429_preserves_valid_fx_and_other_venues(self):
        self.reader = sources.Sources(self.clock, ecb_policy=True, fx=True, bls=True)
        state = self.poll()["source_coverage"]
        self.assertEqual((state["cpi"], state["fx"], state[KEY]), ("COLLECTING", "COLLECTING", "WAITING"))
        data = self.finish(xml(AT), "fx")
        self.assertEqual((data["source_coverage"]["fx"], data["source_coverage"][KEY]), ("READY", "COLLECTING"))
        limited = self.finish(HTTPError(policy.URL, 429, "private", {"Retry-After": "600"}, BytesIO(b"private")))
        self.assertNotIn("private", str(limited))
        self.assertNotIn(KEY, limited["sources"])
        self.assertEqual(self.reader.wait, (0, None))
        self.assertEqual(set(self.reader._wait), {"ecb"})
        for offset in (0, I):
            self.ms = AT + offset
            state = self.poll()["source_coverage"]
            self.assertEqual((state[KEY], state["fx"]), ("RATE_LIMIT", "READY"))
        self.thread.assert_not_called()
        self.ms += I
        self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        self.assertEqual(self.finish(sample())["sources"][KEY], receipt(self.ms))

    def test_no_ecb_starvation_after_shared_cooldown(self):
        self.reader = sources.Sources(self.clock, ecb_policy=True, fx=True)
        for first, other in (("fx", KEY), (KEY, "fx"), ("fx", KEY)):
            state = self.poll()["source_coverage"]
            self.assertEqual((state[first], state[other]), ("COLLECTING", "WAITING"))
            url = policy.URL if first == KEY else sources.analysis_fx.URL
            self.finish(HTTPError(url, 429, "busy", {"Retry-After": "300"}, BytesIO()), first)
            self.ms += I - 1
            state = self.poll()["source_coverage"]
            self.assertEqual((state[first], state[other]), ("RATE_LIMIT", "RATE_LIMIT"))
            self.thread.assert_not_called()
            self.ms += 1
        self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        fresh = self.finish(sample())
        self.assertEqual(fresh["sources"][KEY], receipt(self.ms))
        self.assertEqual(fresh["source_coverage"]["fx"], "COLLECTING")
        limited = self.finish(HTTPError(sources.analysis_fx.URL, 429, "busy", {}, BytesIO()), "fx")
        self.assertEqual(limited["source_coverage"]["fx"], "RATE_LIMIT")
        self.assertEqual(limited["sources"][KEY], receipt(self.ms))
        self.thread.assert_not_called()

    def test_sibling_cooldown_does_not_relabel_completed_ecb_failure(self):
        stale = xml(AT - 7*86_400_000)
        for failure, expected in ((b"invalid", "INVALID"), (TimeoutError(), "FAILED"), (stale, "EXPIRED")):
            with self.subTest(expected=expected):
                self.reader = sources.Sources(self.clock, ecb_policy=True, fx=True)
                self.poll()
                current = self.finish(failure, "fx")
                self.assertEqual(current["source_coverage"]["fx"], expected)
                limited = self.finish(HTTPError(policy.URL, 429, "busy", {"Retry-After": "600"}, BytesIO()))
                self.assertEqual(limited["source_coverage"][KEY], "RATE_LIMIT")
                self.assertEqual(limited["source_coverage"]["fx"], expected)
                self.assertNotIn("fx", limited["sources"])
                self.ms += I
                self.assertEqual(self.poll()["source_coverage"]["fx"], "RATE_LIMIT")
                self.thread.assert_not_called()

    def test_midnight_refetch_and_failed_workers_do_not_serve_old_policy(self):
        self.ms = ms("2026-12-22T22:55:20")
        self.poll()
        self.assertEqual(self.finish(sample())["sources"][KEY]["current"]["date"], "2026-09-16")
        self.ms = ms("2026-12-22T23:00:00")
        self.assertEqual(self.poll()["source_coverage"][KEY], "EXPIRED")
        self.assertNotIn(KEY, self.poll()["sources"])
        self.ms += 20_000
        self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        self.assertEqual(self.finish(sample())["sources"][KEY]["current"]["date"], "2026-12-23")
        self.ms += policy.MAX_AGE_MS + 1
        self.poll()
        unavailable = self.finish(TimeoutError())
        self.assertEqual(unavailable["source_coverage"][KEY], "FAILED")
        self.assertNotIn(KEY, unavailable["sources"])

    def test_slow_response_crossing_candle_is_discarded(self):
        self.poll()

        def delayed(key):
            self.ms = AT//I*I + I
            return sample()

        data = self.finish(delayed)
        self.assertEqual(self.reader._status[KEY], "EXPIRED")
        self.assertNotIn(KEY, data["sources"])
