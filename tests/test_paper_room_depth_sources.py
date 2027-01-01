"""Controlled public-response transport. No threads, account or remote access."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from functools import partial
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_depth, analysis_prints, analysis_rates, analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room_observer import POLL_OFFSET

if __package__:
    from .test_paper_room_depth import book
    from .test_paper_room_sources import CLOSE, prints, response, sample
else:
    from test_paper_room_depth import book
    from test_paper_room_sources import CLOSE, prints, response, sample


BYBIT = {"depth", "trades"}
URL = "https://api.bybit.com/v5/market/orderbook?category=linear&symbol=BTCUSDT&limit=5"


class DepthTransportTests(TestCase):
    def test_exact_public_get_only_with_fixed_size_and_no_auth_redirect_or_unsafe_json(self):
        cap = 65536
        with patch.object(sources, "build_opener") as opener:
            read = opener.return_value.open
            read.return_value = response(URL, b"{}"+b" "*(cap-2))
            self.assertEqual(sources._fetch("depth"), {})
            self.assertTrue(read.return_value.closed)
            request, = read.call_args.args
            self.assertEqual((request.full_url, request.get_method(), request.data), (URL, "GET", None))
            self.assertEqual(request.header_items(), [("Accept", "application/json")])
            self.assertEqual(read.call_args.kwargs["timeout"], 6)
            redirect, = opener.call_args.args
            self.assertIsNone(redirect.redirect_request(request, None, 302, "", {}, "https://invalid.test"))
            for invalid in (response(URL, b"{}"+b" "*(cap-1)), response(URL, b"{}", 204),
                            response(analysis_prints.URL, b"{}"), response(URL, b'{"result":{"ts":1,"ts":2}}'),
                            response(URL, b'{"time":1e999}'), response(URL, b'{"a":[NaN]}'), response(URL, b'\xff')):
                read.return_value = invalid
                with self.assertRaises(ValueError):
                    sources._fetch("depth")
                self.assertTrue(invalid.closed)


class DepthCollectorTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(sources, "Thread", side_effect=self.queue))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.tick))
        self.enterContext(patch.object(sources, "build_opener")).return_value.open.side_effect = self.request
        self.reset()

    def reset(self):
        self.at(0)
        self.tick = 0.
        self.pending, self.calls, self.during = {}, [], {}
        self.service = sources.Sources(lambda: self.now, depth=True)

    def at(self, slot, offset=POLL_OFFSET):
        self.close = CLOSE + slot*I
        self.now = datetime.fromtimestamp(self.close/1000, timezone.utc) + timedelta(seconds=offset)
        self.bar = dict(timestamp_ms=self.close-I, open=100., high=100., low=100., close=100., volume=.003)
        raw = book()
        raw["time"] = self.close + int(offset*1000)-50
        raw["result"].update(ts=raw["time"]-150, cts=raw["time"]-153)
        self.raw = dict(macro=sample(), trades=prints(self.close), depth=raw)

    def queue(self, *, target, args, name, daemon):
        key = args[0]
        self.assertTrue(daemon)
        self.assertNotIn(key, self.pending)
        if key in BYBIT:
            self.assertFalse(BYBIT.intersection(self.pending), "two queued Bybit requests")
        return SimpleNamespace(start=lambda: self.pending.update({key: partial(target, *args)}))

    def request(self, request, *, timeout):
        key = {analysis_rates.URL: "macro", analysis_prints.URL: "trades", URL: "depth"}[request.full_url]
        self.calls.append(key)
        if key in self.during:
            self.during.pop(key)()
        if isinstance(self.raw[key], Exception):
            raise self.raw[key]
        return response(request.full_url, json.dumps(self.raw[key]).encode())

    def poll(self, blocked=False):
        return self.service.poll(self.now, {"bars": [self.bar]}, blocked=blocked)

    def drain(self, blocked=False):
        for _ in range(4):
            state = self.poll(blocked)
            if not self.pending:
                self.assertFalse(state["source_coverage"]["collecting"])
                return state
            for key in list(self.pending):
                self.pending.pop(key)()
        self.fail("unexpected repeat background request")

    def bybit(self):
        return [key for key in self.calls if key in BYBIT]

    def test_opt_in_and_read_boundaries_do_not_issue_background_requests_early(self):
        self.service = sources.Sources(lambda: self.now)
        old = self.drain()
        self.assertEqual(set(old["sources"]), {"macro", "trades"})
        self.assertNotIn("depth", old["source_coverage"])
        self.assertEqual(self.bybit(), ["trades"])
        self.reset()
        for offset in (POLL_OFFSET-.001, 294, 299):
            self.at(0, offset)
            self.assertEqual(self.drain()["sources"], {})
        self.assertEqual(self.calls, [])

    def test_one_bybit_request_at_a_time_trades_then_depth_and_frozen_receipts(self):
        def reenter():
            state = self.poll()
            self.assertTrue(state["source_coverage"]["collecting"])
            self.assertFalse(BYBIT.intersection(self.pending))

        self.during = dict(trades=reenter, depth=reenter)
        self.assertEqual(self.poll(), self.poll())
        self.assertEqual(self.calls, [])
        self.assertEqual(set(self.pending), {"macro", "trades"})
        state = self.drain()
        self.assertFalse(self.during)
        self.assertEqual(set(state["sources"]), {"macro", "trades", "depth"})
        self.assertEqual(self.bybit(), ["trades", "depth"])
        self.assertEqual(state["source_coverage"]["depth"], "READY")
        expected = analysis_depth.parse(self.raw["depth"], self.close+POLL_OFFSET*1000)
        self.assertEqual(state["sources"]["depth"], expected)
        state["sources"]["depth"]["bids"].clear()
        self.raw["depth"] = None
        self.now += timedelta(seconds=200)
        self.assertEqual(self.drain()["sources"]["depth"], expected)
        self.assertEqual(self.bybit(), ["trades", "depth"])
        self.at(1, .2)
        self.assertNotIn("depth", self.drain()["sources"])
        self.at(1)
        updated = self.drain()
        self.assertGreater(updated["sources"]["depth"]["snapshot_ms"], expected["snapshot_ms"])
        self.assertEqual(self.bybit(), ["trades", "depth"]*2)

    def test_early_prime_only_keeps_trades_then_collects_the_book_at_regular_poll(self):
        self.at(0, 2)
        self.service.prime(self.now, blocked=False)
        self.assertEqual(set(self.pending), {"trades"})
        self.pending.pop("trades")()
        self.at(0, POLL_OFFSET-.001)
        self.assertEqual(set(self.drain()["sources"]), {"trades"})
        self.assertEqual(self.calls, ["trades"])
        self.at(0)
        self.raw["trades"] = None
        result = self.drain()
        self.assertEqual(self.bybit(), ["trades", "depth"])
        self.assertEqual(result["sources"]["trades"]["received_ms"], CLOSE+2000)
        self.assertEqual(result["sources"]["depth"]["received_ms"], CLOSE+POLL_OFFSET*1000)
        self.assertIn("macro", result["sources"])

    def test_venue_limits_cover_both_endpoints_until_exact_deadline(self):
        hints = ((429, "0", 300), (429, "620", 620), (503, "date", 620), (10006, None, 300))
        for key in ("trades", "depth"):
            for code, hint, seconds in hints:
                with self.subTest(key=key, code=code, hint=hint):
                    self.reset()
                    if code == 10006:
                        self.raw[key] = dict(retCode=10006, retMsg="UNTRUSTED")
                        reason = "MARKET_RATE_LIMITED"
                    else:
                        if hint == "date":
                            hint = format_datetime(self.now+timedelta(seconds=seconds), usegmt=True)
                        url = URL if key == "depth" else analysis_prints.URL
                        error = HTTPError(url, code, "", {"Retry-After": hint}, BytesIO())
                        self.raw[key] = error
                        reason = "HTTP_RATE_LIMITED" if code == 429 else "HTTP_UNAVAILABLE"
                    limited = self.drain()
                    self.assertNotIn("UNTRUSTED", str(limited))
                    self.assertIn("macro", limited["sources"])
                    self.assertNotIn("depth", limited["sources"])
                    self.assertEqual(self.bybit(), ["trades"] if key == "trades" else ["trades", "depth"])
                    self.assertEqual(self.service.wait, (seconds, reason))
                    if code != 10006:
                        self.assertTrue(error.fp.closed)
                    state = "FAILED" if code == 503 else "RATE_LIMIT"
                    self.assertEqual(limited["source_coverage"][key], state)
                    attempts = self.bybit()
                    self.tick = seconds-.001
                    self.at(1, 2)
                    self.service.prime(self.now, blocked=False)
                    self.assertFalse(self.pending)
                    self.at(1)
                    pending = self.drain()
                    self.assertEqual(self.bybit(), attempts)
                    self.assertEqual(set(pending["sources"]), {"macro"})
                    self.assertEqual([pending["source_coverage"][k] for k in BYBIT], [state, state])
                    self.tick = seconds
                    recovered = self.drain()
                    self.assertEqual(self.bybit(), attempts+["trades", "depth"])
                    self.assertEqual(set(recovered["sources"]), {"macro", "trades", "depth"})

    def test_macro_limit_does_not_suppress_either_bybit_read(self):
        self.raw["macro"] = HTTPError(analysis_rates.URL, 429, "", {"Retry-After": "900"}, BytesIO())
        for slot in (0, 1):
            result = self.drain()
            self.assertEqual(result["source_coverage"]["macro"], "RATE_LIMIT")
            self.assertEqual(set(result["sources"]), BYBIT)
            self.assertEqual(self.service.wait, (0, None))
            self.at(slot+1)
        self.assertEqual(self.calls.count("macro"), 1)
        self.assertEqual(self.bybit(), ["trades", "depth"]*2)

    def test_block_before_and_during_collection_prevents_the_next_request(self):
        self.assertEqual(set(self.drain(blocked=True)["sources"]), {"macro"})
        self.assertFalse(self.bybit())
        self.assertIn("depth", self.drain()["sources"])
        self.reset()
        self.poll()
        self.drain(blocked=True)
        self.assertEqual(self.bybit(), [])
        self.at(1)
        self.poll()
        self.during["trades"] = lambda: self.poll(blocked=True)
        self.pending.pop("trades")()
        self.assertNotIn("depth", self.drain(blocked=True)["sources"])
        self.assertEqual(self.bybit(), ["trades"])
        self.at(2)
        self.assertIn("depth", self.drain()["sources"])
        self.assertEqual(self.bybit(), ["trades", "trades", "depth"])

    def test_queued_book_rechecks_admission_and_is_not_retried_after_block(self):
        self.poll()
        self.pending.pop("trades")()
        self.assertEqual(self.poll()["source_coverage"]["depth"], "COLLECTING")
        blocked = self.drain(blocked=True)
        self.assertEqual(blocked["source_coverage"]["depth"], "RATE_LIMIT")
        self.assertNotIn("depth", self.drain()["sources"])
        self.assertEqual(self.bybit(), ["trades"])
        self.at(1)
        self.assertIn("depth", self.drain()["sources"])
        self.assertEqual(self.bybit(), ["trades", "trades", "depth"])

    def test_invalid_book_is_isolated_and_not_replaced_by_previous_slot(self):
        self.assertIn("depth", self.drain()["sources"])
        self.at(1)
        self.raw["depth"]["result"]["b"][0][0] = "100.1"
        result = self.drain()
        self.assertEqual(set(result["sources"]), {"macro", "trades"})
        self.assertEqual(result["source_coverage"]["depth"], "INVALID")
        self.assertEqual(self.service.wait, (0, None))
        self.assertEqual(self.drain(), result)
        self.at(2)
        self.raw["trades"]["result"]["list"] = []
        result = self.drain()
        self.assertEqual(set(result["sources"]), {"macro", "depth"})
        self.assertEqual(result["source_coverage"]["trades"], "EMPTY")
        self.assertEqual(self.bybit(), ["trades", "depth"]*3)

    def test_read_crossing_slot_boundary_never_publishes_a_late_book(self):
        self.at(0, 293)
        self.during["depth"] = lambda: setattr(self, "now", self.now+timedelta(seconds=7))
        self.assertNotIn("depth", self.drain()["sources"])
        self.assertEqual(self.bybit(), ["trades", "depth"])
        self.at(1)
        self.assertIn("depth", self.drain()["sources"])
        self.assertEqual(self.bybit(), ["trades", "depth"]*2)
