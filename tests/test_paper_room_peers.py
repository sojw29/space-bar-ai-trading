"""Private peer collector over synthetic V225 responses. No external I/O."""
from copy import deepcopy
from datetime import timedelta
from email.utils import format_datetime
from io import BytesIO
from threading import Event
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError

from agents.analysis_peers import Peers, valid
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_observer import POLL_OFFSET
if __package__:
    from .test_paper_room_observer import END, NOW, market
else:
    from test_paper_room_observer import END, NOW, market


def _chart(index=0):
    checked = NOW + timedelta(minutes=5*index)
    bars = completed_bars("BTCUSDT", lambda _: market(index), now=checked, strict=True)
    return dict(close_ms=END+index*I, checked=checked.isoformat(), bars=bars[-200:],
                meeting={"verdict": "PRIVATE"}, models="PRIVATE")


class PeerTests(unittest.TestCase):
    def setUp(self):
        self.at(0)
        self.tick = 0
        self.collector = Peers(lambda: self.now)
        self.fetch = self.enterContext(patch("agents.analysis_peers.fetch_public", side_effect=self.response))
        self.enterContext(patch("agents.analysis_peers.monotonic", side_effect=lambda: self.tick))

    def at(self, index):
        self.index = index
        self.now = NOW + timedelta(minutes=5*index, seconds=POLL_OFFSET)
        self.primary = _chart(index)

    def response(self, symbol, provider):
        raw = market(self.index)
        raw["result"]["symbol"] = symbol
        return raw

    def collect(self):
        self.collector.start(self.now, blocked=False)
        worker = self.collector._worker
        if worker:
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
        return self.collector.snapshot(self.now, self.primary, None)

    def test_only_fixed_symbols_once_per_close_and_no_verdict_or_mutable_alias(self):
        receipt = self.collect()
        self.assertEqual(receipt, self.collect())
        reference = _chart()
        reference.update(checked=self.now.isoformat(), observed_utc=NOW.isoformat())
        now = int(self.now.timestamp()*1000)
        combined = self.collector.snapshot(self.now, self.primary, reference)
        self.assertEqual(set(combined), {"universe", "flow"})
        self.assertEqual(set(combined["universe"]), {"ETHUSDT", "SOLUSDT"})
        self.assertNotIn("PRIVATE", str(combined))
        self.assertEqual(combined["flow"]["received_ms"], END+10000)
        self.assertTrue(valid(combined["flow"], "OKX", "BTCUSDT", END, now))
        for name, peer in combined["universe"].items():
            self.assertTrue(valid(peer, "BYBIT", name, END, now))
            self.assertEqual((peer["received_ms"], peer["provider_ms"]), (now, END+10000))
        for peer in [combined["flow"], *combined["universe"].values()]:
            self.assertEqual([row["timestamp_ms"] for row in peer["bars"]], list(range(END-21*I, END, I)))
            peer["bars"][0]["close"] = 0.
        reread = self.collector.snapshot(self.now, self.primary, reference)
        self.assertEqual(reread["universe"], receipt["universe"])
        self.assertEqual(reference["bars"][-21:], reread["flow"]["bars"])
        self.assertGreater(reread["flow"]["bars"][0]["close"], 0)
        self.assertEqual(self.fetch.call_args_list, [call("ETHUSDT", "bybit"), call("SOLUSDT", "bybit")])

    def test_valid_rechecks_exact_scope_clock_shape_and_data(self):
        peer = self.collect()["universe"]["ETHUSDT"]
        now = peer["received_ms"]
        bad = [dict(peer, **diff) for diff in (
            dict(provider_ms=None), dict(received_ms=False), dict(received_ms=now+1),
            dict(provider_ms=END-1), dict(provider_ms=now+1), dict(received_ms=END-1),
            dict(symbol="BTCUSDT"), dict(source="OKX"), dict(verdict="BUY"),
            dict(bars=peer["bars"][1:]), dict(bars=peer["bars"]*2))]
        for diff in (dict(volume=float("nan")), dict(open=0), dict(low=1e9), dict(close=False),
                     dict(timestamp_ms=END-I), dict(timestamp_ms=END), dict(order=True)):
            item = deepcopy(peer)
            item["bars"][0].update(diff)
            bad.append(item)
        for item in bad:
            self.assertFalse(valid(item, "BYBIT", "ETHUSDT", END, now))
        self.assertFalse(valid(peer, "BYBIT", "ETHUSDT", END, END+I))
        self.assertFalse(valid(peer, "BYBIT", "ETHUSDT", END-I, now))
        self.assertFalse(valid(dict(peer, provider_ms=now+1001), "BYBIT", "ETHUSDT", END, now+2000))
        self.assertFalse(valid(dict(peer, source="OKX", symbol="BTCUSDT"), "OKX", "BTCUSDT", END, now))

    def test_blocked_early_late_and_failed_start_do_not_poll_or_repeat(self):
        self.collector.start(self.now, blocked=True)
        self.collector.start(self.now-timedelta(seconds=11), blocked=False)
        self.collector.start(self.now.replace(tzinfo=None), blocked=False)
        self.collector.start(NOW+timedelta(seconds=275), blocked=False)
        self.fetch.assert_not_called()
        self.assertIsNone(self.collector._worker)
        with patch("agents.analysis_peers.Thread.start", side_effect=RuntimeError):
            self.assertEqual(self.collect(), {})
        self.assertEqual(self.collect(), {})
        self.fetch.assert_not_called()
        self.at(1)
        self.assertIn("universe", self.collect())

    def test_active_fetch_does_not_block_reads_or_duplicate_and_new_block_stops_next_call(self):
        entered, release = Event(), Event()

        def waiting(symbol, provider):
            entered.set()
            release.wait(timeout=5)
            return self.response(symbol, provider)

        self.fetch.side_effect = waiting
        self.assertFalse(self.collector.pending)
        self.collector.start(self.now, False)
        try:
            self.assertTrue(entered.wait(timeout=2))
            self.assertTrue(self.collector.pending)
            self.collector.start(self.now, False)
            self.assertEqual(self.collector.snapshot(self.now, self.primary, None), {})
            self.collector.start(self.now, True)
        finally:
            release.set()
            self.collector._worker.join(timeout=5)
        self.fetch.assert_called_once_with("ETHUSDT", "bybit")
        self.assertFalse(self.collector.pending)

    def test_stale_mismatched_or_unconfirmed_chart_has_no_comparison(self):
        cached = self.collect()
        reference = _chart()
        future = (self.now+timedelta(seconds=1)).isoformat()
        broken = deepcopy(reference)
        broken["bars"][0]["low"] = -1
        for bad in (broken, dict(reference, close_ms=END-I), dict(reference, checked=future),
                    dict(reference, observed_utc=future), dict(reference, checked=NOW.replace(tzinfo=None).isoformat()),
                    dict(reference, bars=reference["bars"][1:])):
            self.assertEqual(self.collector.snapshot(self.now, self.primary, bad), cached)
            self.assertEqual(self.collector.snapshot(self.now, bad, reference), {})
        self.assertEqual(self.collector.snapshot(NOW, self.primary, None), {})
        self.at(1)
        self.assertEqual(self.collector.snapshot(self.now, self.primary, reference), {})
        self.assertEqual(self.fetch.call_count, 2)

    def test_bad_bybit_symbol_metadata_clock_or_revised_overlap_isolated(self):
        self.collect()
        for i, reason in enumerate(("metadata", "clock", "revised", "malformed", "wrong_symbol"), 1):
            self.at(i)

            def changed(symbol, provider):
                raw = self.response(symbol, provider)
                if symbol == "ETHUSDT":
                    result = raw["result"]
                    if reason == "metadata":
                        del result["category"]
                    elif reason == "clock":
                        raw["time"] = int(self.now.timestamp()*1000) + 1001
                    elif reason == "revised":
                        result["list"][100][5] += 1  # outside the 21-row projection
                    elif reason == "malformed":
                        result["list"][1][4] = "NaN"
                    else:
                        result["symbol"] = "SOLUSDT"
                return raw

            self.fetch.side_effect = changed
            self.assertEqual(set(self.collect()["universe"]), {"SOLUSDT"}, reason)

    def test_response_crossing_close_or_clock_rollback_is_never_published(self):
        started = self.now
        for now in (started-timedelta(seconds=1), started+timedelta(minutes=5)):
            self.collector = Peers(iter([started, now]).__next__)
            self.assertEqual(self.collect(), {})
        self.assertEqual(self.fetch.call_count, 2)

    def test_wall_clock_reversal_cannot_revive_a_prior_valid_receipt(self):
        self.assertIn("universe", self.collect())
        self.at(1)
        self.fetch.side_effect = TimeoutError
        self.assertEqual(self.collect(), {})
        self.at(0)
        self.assertEqual(self.collect(), {})
        self.assertEqual(self.fetch.call_count, 3)

    def test_exchange_time_inside_clock_tolerance_is_still_excluded_until_asof(self):
        def ahead(symbol, provider):
            raw = self.response(symbol, provider)
            raw["time"] = int(self.now.timestamp()*1000) + 1000
            return raw
        self.fetch.side_effect = ahead
        self.assertEqual(self.collect(), {})
        self.now += timedelta(milliseconds=999)
        self.assertEqual(self.collect(), {})
        self.now += timedelta(milliseconds=1)
        self.assertEqual(len(self.collect()["universe"]), 2)
        self.assertEqual(self.fetch.call_count, 2)

    def test_provider_rate_limit_and_http_retry_hints_span_both_symbols(self):
        until = format_datetime(self.now+timedelta(seconds=601), usegmt=True)
        for code, hint, wait in ((429, "0", 300), (503, "430", 430), (403, until, 601), (None, None, 300)):
            with self.subTest(code=code):
                self.at(0)
                self.tick = 0
                self.collector = Peers(lambda: self.now)
                self.assertEqual(self.collector.wait, (0, None))
                self.fetch.reset_mock()
                if code:
                    self.fetch.side_effect = HTTPError("https://invalid.test", code, "", {"Retry-After": hint}, BytesIO())
                else:
                    self.fetch.side_effect = lambda *_: {"retCode": 10006}
                self.assertEqual(self.collect(), {})
                reason = {429: "HTTP_RATE_LIMITED", None: "MARKET_RATE_LIMITED"}.get(code, "HTTP_UNAVAILABLE")
                self.assertEqual(self.collector.wait, (wait, reason))
                self.at(3)  # Even a wall clock jump cannot shorten Retry-After.
                self.fetch.side_effect = self.response
                self.tick = wait - .01
                self.assertEqual(self.collect(), {})
                self.fetch.assert_called_once_with("ETHUSDT", "bybit")
                self.tick = wait
                self.assertEqual(len(self.collect()["universe"]), 2)
