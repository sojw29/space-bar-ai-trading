"""Local-only HTTP responses and a deterministic background worker queue."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from functools import partial
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_prints, analysis_rates, analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room_observer import POLL_OFFSET

if __package__:
    from .test_paper_room_prints import page
    from .test_paper_room_rates import CLOSE, sample
else:
    from test_paper_room_prints import page
    from test_paper_room_rates import CLOSE, sample


def prints(close):
    raw = page(2)
    raw["time"] = close + 1000
    for i, item in enumerate(raw["result"]["list"]):
        item["time"] = str(close - 1 - i)
    return raw


def response(url, body, status=200):
    stream = BytesIO(body)
    stream.url, stream.status = url, status
    return stream


class SourceHttpTests(TestCase):
    def setUp(self):
        self.builder = self.enterContext(patch.object(sources, "build_opener"))
        self.read = self.builder.return_value.open

    def test_fixed_public_get_only_no_redirects_and_each_byte_limit(self):
        for key, url, cap in (("macro", analysis_rates.URL, 65536), ("trades", analysis_prints.URL, 1048576)):
            self.read.return_value = response(url, b"{}" + b" "*(cap-2))
            self.assertEqual(sources._fetch(key), {})
            self.assertTrue(self.read.return_value.closed)
            req, = self.read.call_args.args
            self.assertEqual((req.full_url, req.get_method(), req.data), (url, "GET", None))
            self.assertEqual(req.header_items(), [("Accept", "application/json")])
            self.assertEqual(self.read.call_args.kwargs["timeout"], 6)
            redirect, = self.builder.call_args.args
            self.assertIsNone(redirect.redirect_request(req, None, 302, "", {}, "https://invalid.test"))
            for bad in (response(url, b"{}" + b" "*(cap-1)), response(url, b"{}", 204),
                        response("https://invalid.test", b"{}")):
                self.read.return_value = bad
                with self.assertRaises(ValueError):
                    sources._fetch(key)
                self.assertTrue(bad.closed)

    def test_nested_duplicate_keys_nonfinite_numbers_and_invalid_bytes(self):
        for body in (b'{"a":1,"a":2}', b'{"a":[{"x":1,"x":1}]}', b'{"a":NaN}',
                     b'{"a":Infinity}', b'{"a":-Infinity}', b'{"a":1e999}', b'{"a":1', b'\xff'):
            self.read.return_value = response(analysis_prints.URL, body)
            with self.assertRaises(ValueError):
                sources._fetch("trades")
            self.assertTrue(self.read.return_value.closed)


class SourceCollectorTests(TestCase):
    def setUp(self):
        self.thread = self.enterContext(patch.object(sources, "Thread", side_effect=self.queue))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.tick))
        self.enterContext(patch.object(sources, "build_opener")).return_value.open.side_effect = self.request
        self.reset()

    def reset(self):
        self.at(0)
        self.tick = 0.
        self.pending, self.errors, self.calls = {}, {}, []
        self.service = sources.Sources(lambda: self.now)

    def at(self, slot, offset=POLL_OFFSET):
        self.close = CLOSE + slot*I
        self.now = datetime.fromtimestamp(self.close/1000, timezone.utc) + timedelta(seconds=offset)
        self.bar = dict(timestamp_ms=self.close-I, open=100., high=100., low=100., close=100., volume=0.003)
        self.raw = dict(macro=sample(), trades=prints(self.close))

    def request(self, req, *, timeout):
        key = {analysis_rates.URL: "macro", analysis_prints.URL: "trades"}[req.full_url]
        self.calls.append(key)
        if key in self.errors:
            raise self.errors[key]
        return response(req.full_url, json.dumps(self.raw[key]).encode())

    def queue(self, *, target, args, name, daemon):
        key = args[0]
        self.assertTrue(daemon)
        self.assertNotIn(key, self.pending)
        return SimpleNamespace(start=lambda: self.pending.update({key: partial(target, *args)}))

    def poll(self, blocked=False):
        return self.service.poll(self.now, {"bars": [self.bar]}, blocked=blocked)

    def drain(self, **kwargs):
        self.poll(**kwargs)
        for key in list(self.pending):
            self.pending.pop(key)()
        return self.poll(**kwargs)

    def seed_open_trades(self):
        for i, row in enumerate(self.raw["trades"]["result"]["list"]):
            row.update(time=str(self.close+2-i))
        first = self.drain()
        self.assertEqual(first["source_coverage"]["trades"], "EMPTY")
        self.assertNotIn("trades", first["sources"])
        self.assertNotIn("trades_origin", first["source_coverage"])
        self.at(1)
        self.raw["trades"]["result"]["list"].clear()

    def test_confirm_only_once_after_next_close_even_when_all_new_rows_are_open(self):
        self.seed_open_trades()
        current = prints(self.close)
        current["result"]["list"] = [dict(current["result"]["list"][0], time=str(self.close))]
        self.raw["trades"] = current
        result = self.drain()
        self.assertEqual(result["source_coverage"]["trades_origin"], "PRE_CLOSE")
        self.assertNotIn("trade_gap", result["source_coverage"])
        confirmed = result["sources"]["trades"]
        self.assertEqual(confirmed["rows"], [[CLOSE+2, "Buy", "0.001"], [CLOSE+1, "Sell", "0.002"]])
        self.assertEqual(confirmed["received_ms"], CLOSE+POLL_OFFSET*1000)
        self.assertEqual(confirmed["confirm_received_ms"], self.close+POLL_OFFSET*1000)
        self.assertEqual(self.drain(), result)
        self.at(1, POLL_OFFSET-1)
        self.assertEqual(self.poll()["source_coverage"]["trades"], "EXPIRED")
        self.assertEqual(self.calls.count("trades"), 2)
        self.at(2)
        self.raw["trades"]["result"]["list"].clear()
        self.assertEqual(self.drain()["sources"]["trades"]["rows"], [[CLOSE+I, "Buy", "0.001"]])
        self.at(3)
        self.raw["trades"]["result"]["list"].clear()
        self.assertEqual(self.drain()["source_coverage"]["trades"], "EMPTY")

    def test_even_one_closed_trade_precedes_provisional_without_combining_pages(self):
        self.seed_open_trades()
        raw = prints(self.close)
        raw["result"]["list"].pop()
        self.raw["trades"] = raw
        result = self.drain()
        self.assertEqual(result["sources"]["trades"], analysis_prints.parse(raw, self.close+POLL_OFFSET*1000))
        self.assertNotIn("trades_origin", result["source_coverage"])

    def test_ineligible_confirmation_never_falls_back(self):
        for case in ("blocked", "limit", "timeout", "invalid", "future", "price", "volume", "late"):
            with self.subTest(case=case):
                self.reset()
                self.seed_open_trades()
                if case == "limit":
                    self.errors["trades"] = HTTPError("https://invalid.test", 429, "", {}, BytesIO())
                elif case == "timeout":
                    self.errors["trades"] = TimeoutError()
                elif case == "invalid":
                    self.raw["trades"]["result"]["list"] = [None]
                elif case == "future":
                    self.raw["trades"]["time"] = self.close+I
                elif case == "price":
                    self.bar.update(high=99., open=99., low=99., close=99.)
                elif case == "volume":
                    self.bar["volume"] = 0.002
                elif case == "late":
                    self.at(2)
                    self.raw["trades"]["result"]["list"].clear()
                result = self.drain(blocked=case=="blocked")
                self.assertNotIn("trades", result["sources"])
                self.assertNotIn("trades_origin", result["source_coverage"])
                self.assertNotEqual(result["source_coverage"]["trades"], "READY")
                self.assertEqual(self.calls.count("trades"), 1 if case=="blocked" else 2)

    def test_prime_window_is_half_open_and_never_requests_rates(self):
        for offset in (0., 1.999, 9., 15., 299.):
            self.at(0, offset)
            self.service.prime(self.now, blocked=False)
        self.thread.assert_not_called()
        for slot, offset in enumerate((2., 8.999), 1):
            self.at(slot, offset)
            self.service.prime(self.now, blocked=False)
            self.service.prime(self.now, blocked=False)
            self.assertEqual(set(self.pending), {"trades"})
            self.pending.pop("trades")()
            self.service.prime(self.now, blocked=False)
            self.assertFalse(self.pending)
            self.assertEqual(self.calls, ["trades"] * slot)

    def test_prime_is_not_published_without_matching_bar_and_is_reused_at_regular_poll(self):
        self.at(0, 2)
        self.service.prime(self.now, blocked=False)
        self.pending.pop("trades")()
        expected = analysis_prints.parse(prints(CLOSE), CLOSE+2000)
        for primary in ({}, {"bars": [dict(self.bar, timestamp_ms=CLOSE-2*I)]},
                        {"bars": [dict(self.bar, volume=0.0029)]}):
            self.assertNotIn("trades", self.service.poll(self.now, primary, blocked=False)["sources"])
        self.assertEqual(self.calls, ["trades"])
        self.at(0, 15)
        self.raw["trades"] = None  # No later page can replace the observed subset.
        result = self.poll()
        self.assertEqual(result["sources"], {"trades": expected})
        self.assertEqual(set(self.pending), {"macro"})
        self.pending.pop("macro")()
        final = self.poll()
        self.assertEqual(final["sources"]["trades"], expected)
        self.assertEqual(final["sources"]["macro"]["received_ms"], CLOSE+15000)
        self.assertEqual(self.calls, ["trades", "macro"])

    def test_delayed_prime_worker_cannot_start_request_at_nine_seconds(self):
        self.at(0, 8.999)
        self.service.prime(self.now, blocked=False)
        self.at(0, 9)
        self.pending.pop("trades")()
        self.assertEqual(self.calls, [])

    def test_unsent_late_prime_preserves_sample_for_one_regular_fetch(self):
        self.seed_open_trades()
        self.at(1, 8.999)
        self.service.prime(self.now, blocked=False)
        self.at(1, 9)
        self.pending.pop("trades")()
        self.assertEqual(self.calls.count("trades"), 1)
        self.at(1, POLL_OFFSET)
        self.raw["trades"]["result"]["list"].clear()
        result = self.drain()
        self.assertEqual(result["source_coverage"]["trades_origin"], "PRE_CLOSE")
        self.assertEqual(self.drain(), result)
        self.assertEqual(self.calls.count("trades"), 2)

    def test_empty_cannot_trigger_journal_reuse_before_response_arrived(self):
        self.at(0, 30.001)
        self.raw["trades"]["result"]["list"].clear()
        self.assertEqual(self.drain()["source_coverage"]["trades"], "EMPTY")
        self.at(0, 30)
        self.assertEqual(self.poll()["source_coverage"]["trades"], "EXPIRED")
        self.assertNotIn("trade_gap", self.poll()["source_coverage"])
        self.at(0, 30.001)
        self.assertEqual(self.poll()["source_coverage"]["trades"], "EMPTY")
        self.assertEqual(self.calls.count("trades"), 1)

    def test_only_a_validated_empty_sample_exposes_page_bounds_in_its_own_slot(self):
        for count, changes, phrase in ((0, {}, "목록이 비었습니다"),
                                       (1, dict(time=str(CLOSE-I-1)), "대상 봉보다 앞섭니다"),
                                       (2, dict(isBlockTrade=True), "일반 체결이 없습니다"),
                                       (1000, dict(time=str(CLOSE)), "모두 다음 봉")):
            with self.subTest(count=count):
                self.reset()
                raw = self.raw["trades"] = page(count)
                raw["time"] = CLOSE+1000
                for i, row in enumerate(raw["result"]["list"]):
                    row["time"] = str(CLOSE-1-i)
                    row.update(changes)
                result = self.drain()
                self.assertNotIn("trades", result["sources"])
                gap = result["source_coverage"]["trade_gap"]
                self.assertTrue(analysis_prints.valid_gap(gap, CLOSE, CLOSE+POLL_OFFSET*1000))
                self.assertIn(phrase, analysis_prints.gap_label(gap, CLOSE))
                self.assertEqual(gap["page_count"], count)
                self.assertNotIn("0건", analysis_prints.gap_label(gap, CLOSE))
                gap["page_count"] = 888
                self.assertEqual(self.poll()["source_coverage"]["trade_gap"]["page_count"], count)
                self.at(1)
                self.errors["trades"] = TimeoutError()
                later = self.drain()["source_coverage"]
                self.assertEqual(later["trades"], "FAILED")
                self.assertNotIn("trade_gap", later)

    def test_blocked_prime_skips_request_regular_poll_can_run_after_release(self):
        self.at(0, 2)
        self.service.prime(self.now, blocked=True)
        self.assertFalse(self.pending)
        self.at(0, 15)
        self.assertEqual(set(self.drain()["sources"]), {"macro", "trades"})
        self.assertEqual(self.calls.count("trades"), 1)

    def test_prime_http_limit_blocks_both_paths_until_monotonic_deadline(self):
        self.at(0, 2)
        self.errors["trades"] = HTTPError("https://invalid.test", 429, "", {"Retry-After": "620"}, BytesIO())
        self.service.prime(self.now, blocked=False)
        self.pending.pop("trades")()
        self.assertEqual(self.service.wait, (620, "HTTP_RATE_LIMITED"))
        self.errors.clear()
        self.at(0, 15)
        result = self.drain()
        self.assertEqual(result["source_coverage"]["trades"], "RATE_LIMIT")
        self.assertEqual(set(result["sources"]), {"macro"})
        self.tick = 619.999
        self.at(3, 2)
        self.service.prime(self.now, blocked=False)
        self.assertFalse(self.pending)
        self.at(3, 15)
        self.assertNotIn("trades", self.drain()["sources"])
        self.assertEqual(self.calls, ["trades", "macro"])
        self.tick = 620
        self.at(4, 2)
        self.service.prime(self.now, blocked=False)
        self.pending.pop("trades")()
        self.at(4, 15)
        self.assertIn("trades", self.drain()["sources"])
        self.assertEqual(self.calls.count("trades"), 2)

    def test_empty_prime_is_not_retried_at_regular_poll(self):
        self.at(0, 2)
        self.raw["trades"]["result"]["list"].clear()
        self.service.prime(self.now, blocked=False)
        self.pending.pop("trades")()
        self.at(0, 15)
        result = self.drain()
        self.assertEqual(result["source_coverage"]["trades"], "EMPTY")
        self.assertEqual(set(result["sources"]), {"macro"})
        self.assertEqual(self.calls, ["trades", "macro"])

    def test_collecting_is_nonblocking_calls_are_independent_and_receipts_are_frozen(self):
        start = self.poll()
        self.assertEqual(start, dict(sources={}, source_coverage=dict(
            close_ms=CLOSE, collecting=True, macro="COLLECTING", trades="COLLECTING")))
        self.assertEqual(self.poll(), start)
        self.assertEqual(self.calls, [])
        self.pending.pop("trades")()
        intermediate = self.poll()
        self.assertEqual(set(intermediate["sources"]), {"trades"})
        self.assertTrue(intermediate["source_coverage"]["collecting"])
        self.now += timedelta(seconds=1)
        self.pending.pop("macro")()
        result = self.poll()
        received = CLOSE + POLL_OFFSET*1000
        self.assertEqual(result, dict(
            sources=dict(trades=analysis_prints.parse(prints(CLOSE), received),
                         macro=analysis_rates.parse(sample(), received+1000)),
            source_coverage=dict(close_ms=CLOSE, collecting=False, macro="READY", trades="READY")))
        result["sources"]["trades"]["rows"][0][2] = "88"
        result["sources"]["macro"]["effr_pct"] = 99.
        again = self.poll()
        self.assertEqual(again["sources"]["trades"], intermediate["sources"]["trades"])
        self.assertEqual(again["sources"]["macro"]["effr_pct"], 4.14)
        self.assertEqual(self.calls, ["trades", "macro"])
        self.assertEqual(self.thread.call_count, 2)

    def test_slot_refresh_hourly_rate_refresh_and_expired_receipts(self):
        first = self.drain()["sources"]
        self.at(1, 1)
        early = self.poll()
        self.assertEqual(early["sources"], {"macro": first["macro"]})
        self.assertEqual(early["source_coverage"]["trades"], "EXPIRED")
        self.at(11)
        later = self.drain()["sources"]
        self.assertEqual(later["macro"], first["macro"])
        self.assertNotEqual(later["trades"], first["trades"])
        self.assertEqual(self.calls.count("macro"), 1)
        self.at(12)
        updated = self.drain()["sources"]
        self.assertGreater(updated["macro"]["received_ms"], first["macro"]["received_ms"])
        self.assertEqual(self.calls.count("macro"), 2)
        self.at(37, 1)
        expired = self.poll()
        self.assertEqual(expired["sources"], {})
        self.assertEqual(expired["source_coverage"]["macro"], "EXPIRED")

    def test_staggered_refresh_is_dates_only_until_next_slot_then_retry(self):
        self.assertIn("macro", self.drain()["sources"])
        self.at(12)
        self.raw["macro"]["refRates"][1].update(effectiveDate="2026-12-24", note="untrusted")
        self.assertEqual(self.poll()["source_coverage"]["macro"], "COLLECTING")
        self.now += timedelta(seconds=1)
        result = self.drain()
        received = self.close + (POLL_OFFSET+1)*1000
        gap = dict(source="NYFED", status="DATE_MISMATCH", received_ms=received,
                   effr_date="2026-12-28", sofr_date="2026-12-24")
        self.assertEqual(set(result["sources"]), {"trades"})
        self.assertEqual(result["source_coverage"], dict(close_ms=self.close, collecting=False,
                                                         macro="INVALID", trades="READY", rate_gap=gap))
        result["source_coverage"]["rate_gap"]["effr_date"] = "changed"
        self.assertEqual(self.poll()["source_coverage"]["rate_gap"], gap)
        self.at(12)  # Before the page actually arrived.
        self.assertNotIn("rate_gap", self.poll()["source_coverage"])
        self.assertEqual(self.poll()["source_coverage"]["macro"], "EXPIRED")
        self.at(12, 299)
        self.assertEqual(self.poll()["source_coverage"]["rate_gap"], gap)
        self.assertEqual(self.calls.count("macro"), 2)
        self.at(13, 1)
        early = self.poll()
        self.assertNotIn("rate_gap", early["source_coverage"])
        self.assertNotIn("macro", early["sources"])
        self.at(13)
        recovered = self.drain()
        self.assertNotIn("rate_gap", recovered["source_coverage"])
        self.assertEqual(recovered["source_coverage"]["macro"], "READY")
        self.assertGreater(recovered["sources"]["macro"]["received_ms"], received)
        self.at(14)
        self.assertEqual(self.drain()["sources"]["macro"], recovered["sources"]["macro"])
        self.assertEqual(self.calls.count("macro"), 3)

    def test_bad_pair_failure_and_unstarted_worker_never_restore_hour_old_rates(self):
        for failure in ("malformed", "timeout", "thread"):
            with self.subTest(failure=failure):
                self.reset()
                self.thread.side_effect = self.queue
                self.assertIn("macro", self.drain()["sources"])
                self.at(12)
                if failure == "malformed":
                    self.raw["macro"]["refRates"][1].update(effectiveDate="2026-12-24", percentRate=True)
                elif failure == "timeout":
                    self.errors["macro"] = TimeoutError()
                else:
                    self.thread.side_effect = RuntimeError("worker unavailable")
                failed = self.drain()
                self.assertNotIn("macro", failed["sources"])
                self.assertNotIn("rate_gap", failed["source_coverage"])
                self.assertEqual(failed["source_coverage"]["macro"],
                                 "INVALID" if failure == "malformed" else "FAILED")
                self.at(13, 1)
                self.assertNotIn("macro", self.poll()["sources"])
                self.assertNotIn("rate_gap", self.poll()["source_coverage"])

    def test_blocked_early_late_and_failed_worker_start_do_not_repeatedly_call(self):
        for offset in (POLL_OFFSET-.01, 294, 299):
            self.at(0, offset)
            self.assertEqual(self.poll()["sources"], {})
        self.thread.assert_not_called()
        self.at(0)
        blocked = self.drain(blocked=True)
        self.assertEqual(set(blocked["sources"]), {"macro"})
        self.assertEqual(blocked["source_coverage"]["trades"], "RATE_LIMIT")
        self.assertEqual(self.calls, ["macro"])
        self.assertIn("trades", self.drain()["sources"])
        self.at(1)
        self.thread.side_effect = RuntimeError("worker unavailable")
        for _ in range(2):
            result = self.poll()
            self.assertEqual(set(result["sources"]), {"macro"})
            self.assertEqual(result["source_coverage"]["trades"], "FAILED")
        self.assertEqual(self.calls, ["macro", "trades"])
        self.assertEqual(self.thread.call_count, 3)

    def test_bybit_block_arriving_before_worker_start_suppresses_queued_request(self):
        self.poll()
        self.assertIn("trades", self.pending)
        result = self.drain(blocked=True)
        self.assertEqual(self.calls, ["macro"])
        self.assertEqual(set(result["sources"]), {"macro"})
        self.assertFalse(result["source_coverage"]["collecting"])
        self.at(1)
        self.assertIn("trades", self.drain()["sources"])

    def test_stale_missing_and_empty_inputs_are_not_last_known_good(self):
        self.drain()
        self.at(12)
        self.raw["trades"]["time"] = self.close-1
        self.raw["macro"] = sample("2020-01-01")
        stale = self.drain()
        self.assertEqual(stale, dict(sources={}, source_coverage=dict(
            close_ms=self.close, collecting=False, macro="INVALID", trades="INVALID")))
        self.at(13)
        for row in self.raw["trades"]["result"]["list"]:
            row["time"] = str(self.close)
        self.errors["macro"] = TimeoutError()
        empty = self.drain()
        self.assertEqual(empty, dict(sources={}, source_coverage=dict(
            close_ms=self.close, collecting=False, macro="FAILED", trades="EMPTY",
            trade_gap=dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS",
                           provider_ms=self.close+1000, received_ms=self.close+POLL_OFFSET*1000,
                           page_count=2, first_ms=self.close, last_ms=self.close))))
        self.at(14)
        self.errors.clear()
        self.assertEqual(set(self.drain()["sources"]), {"macro", "trades"})
        self.at(0)
        self.assertEqual(self.poll()["sources"], {})

    def test_conflicting_sample_volume_or_different_bar_excludes_only_prints(self):
        self.assertEqual(set(self.drain()["sources"]), {"macro", "trades"})
        primary = self.bar.copy()
        for bad in (dict(volume=.0029999999), dict(volume=float("nan")), dict(volume=float("inf")),
                    dict(volume=True), dict(volume="0.003"), dict(timestamp_ms=float(CLOSE-I)),
                    dict(timestamp_ms=CLOSE), dict(volume=None), dict(volume=-1)):
            self.bar = dict(primary, **bad)
            current = self.poll()
            self.assertEqual(set(current["sources"]), {"macro"})
            self.assertEqual(current["source_coverage"]["trades"], "INVALID")
        for primary in ({}, {"bars": []}):
            self.assertNotIn("trades", self.service.poll(self.now, primary, blocked=False)["sources"])
        self.assertEqual(len(self.calls), 2)

    def test_price_extremes_must_fit_an_intact_candle_without_losing_other_sources(self):
        raw = self.raw["trades"]
        raw["result"]["list"][0]["price"] = "99.99"
        raw["result"]["list"][1]["price"] = "100.01"
        initial = self.drain()
        self.assertEqual(initial["source_coverage"]["trades"], "INVALID")
        self.assertEqual(set(initial["sources"]), {"macro"})
        good = dict(self.bar, low=99.99, high=100.01)
        for change in (dict(low=99.991), dict(high=100.009), dict(open=100.02), dict(close=99.98),
                       dict(low=-1), dict(high=float("inf")), dict(open="100"), dict(low=True)):
            self.bar = dict(good, **change)
            self.assertEqual(self.poll(), initial)
        self.bar = dict(timestamp_ms=CLOSE-I, volume=.003)
        self.assertEqual(self.poll(), initial)
        self.bar = good
        recovered = self.poll()
        self.assertEqual(recovered["source_coverage"]["trades"], "READY")
        captured = recovered["sources"]["trades"]
        self.assertEqual(captured, analysis_prints.parse(raw, CLOSE + POLL_OFFSET*1000))
        self.assertEqual(self.calls, ["macro", "trades"])
        for change in (dict(min_price="99.989999999999"), dict(max_price="100.010000000001")):
            self.assertFalse(sources.accepted("trades", dict(captured, **change),
                                              CLOSE, CLOSE + POLL_OFFSET*1000, good))

    def test_waits_are_per_venue_monotonic_and_only_bybit_wait_is_shared(self):
        until = format_datetime(self.now+timedelta(seconds=620), usegmt=True)
        for key in ("trades", "macro"):
            for code, hint, delay in ((429, "0", 300), (429, "600", 600), (503, until, 620)):
                with self.subTest(key=key, code=code, delay=delay):
                    self.reset()
                    stream = BytesIO()
                    self.errors[key] = HTTPError("https://invalid.test", code, "", {"Retry-After": hint}, stream)
                    result = self.drain()
                    self.assertTrue(stream.closed)
                    self.assertEqual(set(result["sources"]), {"macro", "trades"} - {key})
                    self.assertEqual(result["source_coverage"][key], "RATE_LIMIT" if code == 429 else "FAILED")
                    reason = "HTTP_RATE_LIMITED" if code == 429 else "HTTP_UNAVAILABLE"
                    self.assertEqual(self.service.wait, (delay, reason) if key == "trades" else (0, None))
                    self.errors.clear()
                    self.at(5)
                    self.tick = delay-.01
                    self.assertNotIn(key, self.drain()["sources"])
                    self.assertEqual(self.calls.count(key), 1)
                    self.tick = delay
                    self.assertIn(key, self.drain()["sources"])
                    self.assertEqual(self.calls.count(key), 2)

    def test_provider_limit_does_not_pause_nyfed_and_has_a_one_slot_minimum(self):
        self.raw["trades"] = dict(retCode=10006, retMsg="untrusted")
        limited = self.drain()
        self.assertEqual(self.service.wait, (300, "MARKET_RATE_LIMITED"))
        self.assertEqual(set(limited["sources"]), {"macro"})
        self.assertNotIn("untrusted", str(limited))
        self.at(1)
        self.tick = 299.99
        self.assertNotIn("trades", self.drain()["sources"])
        self.tick = 300.
        self.assertIn("trades", self.drain()["sources"])

    def test_clock_switch_before_or_during_read_cannot_publish_stale_receipt(self):
        for shift in (timedelta(seconds=-1), timedelta(minutes=5)):
            for during in (True, False):
                self.reset()
                start = self.now
                self.poll()
                if during:
                    self.service.clock = iter([start, start+shift, start, start+shift]).__next__
                else:
                    self.service.clock = lambda: start+shift
                result = self.drain()
                self.assertEqual(result["sources"], {})
                self.assertFalse(result["source_coverage"]["collecting"])
                self.assertEqual(len(self.calls), 2 if during else 0)
