"""Offline checks of the fixed five-level FLOW input and its replay."""
from copy import deepcopy
from fractions import Fraction
import json
from unittest import TestCase

from agents import analysis_prints
from agents.analysis_depth import URL, parse, valid, calculate
from agents.analysis_peer_signals import calculate as peer_signals
from agents.analysis_team import _validated, canonical, unavailable
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_peer_signals import observation, peer
    from .test_paper_room_prints import CLOSE, RECEIVED, page
else:
    from test_paper_room_peer_signals import observation, peer
    from test_paper_room_prints import CLOSE, RECEIVED, page


def book():
    return dict(retCode=0, time=CLOSE+1500, result=dict(
        s="BTCUSDT", ts=CLOSE+1000, cts=CLOSE+997, u=987654, seq=87654,
        b=[["99.9", "0.125"], ["99.8", "0.375"], ["99.7", "1"], ["99.6", "0.1"], ["99.5", "0.4"]],
        a=[["100.1", "0.3"], ["100.3", "0.6"], ["100.4", "0.9"], ["100.5", "1.2"], ["100.6", "3"]]))


def with_depth(obs, receipt=None):
    obs["inputs"]["depth"] = parse(book(), RECEIVED) if receipt is None else receipt
    return obs


class DepthReceiptTests(TestCase):
    def test_exact_pairs_survive_serialization_but_update_numbers_and_external_text_do_not(self):
        self.assertEqual(URL, "https://api.bybit.com/v5/market/orderbook?category=linear&symbol=BTCUSDT&limit=5")
        raw = book()
        raw["result"].update(extra="EXTERNAL_TEXT", category="linear")
        before = deepcopy(raw)
        receipt = parse(raw, RECEIVED)
        self.assertEqual(raw, before)
        raw["result"]["b"][2][1] = "5555"
        self.assertEqual(receipt, dict(source="BYBIT", symbol="BTCUSDT", snapshot_ms=CLOSE+1000,
                                       provider_ms=CLOSE+1500, received_ms=RECEIVED,
                                       bids=before["result"]["b"], asks=before["result"]["a"]))
        self.assertTrue(valid(json.loads(canonical(receipt)), CLOSE, RECEIVED))
        self.assertTrue(valid(receipt, CLOSE, CLOSE+I-1))
        # Public responses that omit the optional matching-engine stamp
        # retain the same exchange publication time.
        del before["result"]["cts"]
        self.assertEqual(parse(before, RECEIVED), receipt)

    def test_wrong_venue_category_clock_or_malformed_metadata_is_rejected(self):
        raw = book()
        for data in (None, [], {}, dict(raw, result=None), dict(raw, retCode=False),
                     dict(raw, retCode="0"), dict(raw, retCode=1), dict(raw, time=RECEIVED+1),
                     dict(raw, time=float(RECEIVED)), dict(raw, time=CLOSE)):
            with self.assertRaisesRegex(ValueError, "^INVALID_DEPTH$"):
                parse(data, RECEIVED)
        for change in (dict(s="ETHUSDT"), dict(s="BTCUSDT "), dict(category="inverse"),
                       dict(symbol="BTCUSD"), dict(ts=CLOSE-1), dict(ts=CLOSE+1501), dict(ts=True),
                       dict(cts=CLOSE-1), dict(cts=CLOSE+1501), dict(cts=None),
                       dict(cts=float(CLOSE)), dict(ts=str(CLOSE))):
            with self.assertRaisesRegex(ValueError, "^INVALID_DEPTH$"):
                parse(dict(raw, result=dict(raw["result"], **change)), RECEIVED)
        for now in (None, False, float(RECEIVED), CLOSE+I, CLOSE+1499, CLOSE+11501):
            with self.assertRaisesRegex(ValueError, "^INVALID_DEPTH$"):
                parse(raw, now)
        good = parse(raw, RECEIVED)
        for change in (dict(source="OKX"), dict(symbol="BTCUSD"), dict(unauthorized=True),
                       dict(snapshot_ms=None), dict(snapshot_ms=CLOSE-1), dict(snapshot_ms=CLOSE+1501),
                       dict(provider_ms=RECEIVED+1), dict(received_ms=float(RECEIVED))):
            self.assertFalse(valid(dict(good, **change), CLOSE, RECEIVED))
        for close, cutoff in ((CLOSE, RECEIVED-1), (CLOSE, CLOSE+I), (CLOSE-1, RECEIVED),
                              (CLOSE+I, CLOSE+I), (float(CLOSE), RECEIVED), (CLOSE, None)):
            self.assertFalse(valid(good, close, cutoff))

    def test_exact_time_boundaries_and_both_latency_limits(self):
        raw = book()
        raw["result"].update(ts=CLOSE, cts=CLOSE)
        raw["time"] = CLOSE
        self.assertTrue(valid(parse(raw, CLOSE), CLOSE, CLOSE))
        raw["time"] += 5000
        now = CLOSE+15000
        receipt = parse(raw, now)
        self.assertTrue(valid(receipt, CLOSE, now))
        for updates in (dict(provider_ms=CLOSE+5001), dict(received_ms=now+1)):
            self.assertFalse(valid(dict(receipt, **updates), CLOSE, now+1))
        with self.assertRaises(ValueError):
            parse(dict(raw, time=CLOSE+5001), now)
        raw["result"].update(ts=CLOSE+5001)
        with self.assertRaises(ValueError):
            parse(dict(raw, time=CLOSE+5001), now)

    def test_rejects_reordered_duplicated_locked_or_crossed_book_at_capture_and_replay(self):
        raw = book()
        good = parse(raw, RECEIVED)
        for side, field, crossed, locked in (("b", "bids", "101", "100.10"), ("a", "asks", "99", "99.90")):
            rows = raw["result"][side]
            duplicate = [rows[1][0]+"0", "0.99"]
            for invalid in (None, [], tuple(rows), rows[:-1], rows+[rows[-1]], rows[::-1],
                            [rows[0], rows[2], rows[1], *rows[3:]],
                            rows[:2]+[duplicate]+rows[3:], [[crossed, "1"]]+rows[1:],
                            [[locked, "1"]]+rows[1:], rows[:4]+[tuple(rows[4])],
                            rows[:4]+[None], rows[:4]+[["1"]], rows[:4]+[rows[4]+["extra"]]):
                altered = dict(raw, result=dict(raw["result"], **{side: invalid}))
                with self.assertRaisesRegex(ValueError, "^INVALID_DEPTH$"):
                    parse(altered, RECEIVED)
                self.assertFalse(valid(dict(good, **{field: invalid}), CLOSE, RECEIVED))

    def test_bad_price_or_quantity_rejected_even_at_fifth_level(self):
        for field in ("bids", "asks"):
            for pos in (0, 1):
                for bad in (0, None, True, 1., float("inf"), float("nan"), "", ".5", "0.", "00", "+1",
                            "2 ", "-1", "0.000", "NaN", "Infinity", "0.0000001", "100000000", "1e2",
                            "0.１", "１", "١", "2\n", "0."+"1"*5000):
                    data = parse(book(), RECEIVED)
                    data[field][-1][pos] = bad
                    self.assertFalse(valid(data, CLOSE, RECEIVED))


class DepthOpinionTests(TestCase):
    def test_preserves_volume_venue_trade_and_voting_evidence(self):
        for extra in ({}, dict(flow=peer("BTCUSDT", close=101., volume=2000.))):
            for sample in (None, analysis_prints.parse(page(), RECEIVED)):
                obs = with_depth(observation("FLOW", **extra))
                if sample:
                    obs["inputs"]["trades"] = sample
                base = analysis_prints.calculate(obs, peer_signals(obs))
                original = canonical([obs, base])
                result = _validated(calculate(obs, base))
                self.assertEqual(canonical([obs, base]), original)
                self.assertEqual(calculate(json.loads(canonical(obs)), base), result)
                self.assertEqual((result["status"], result["family"], result["direction"]),
                                 ("PARTIAL", "VOLUME", "WAIT"))
                self.assertEqual(result["metrics"], dict(base["metrics"], depth=dict(
                    source="BYBIT", symbol="BTCUSDT", snapshot_ms=CLOSE+1000, provider_ms=CLOSE+1500,
                    received_ms=RECEIVED, levels=5, best_bid=99.9, best_ask=100.1, spread=0.2,
                    spread_bps=20., bid_btc=2., ask_btc=6., imbalance_pct=-50.)))
                self.assertEqual(result["evidence"][:-1], base["evidence"])
                self.assertEqual(len(result["counter"]), len(base["counter"])+1)
                for item in ("KST", "5단계 호가", "잔량", "bp", "불균형"):
                    self.assertIn(item, result["evidence"][-1])
                self.assertNotIn("호가와 스프레드", result["missing"])
                self.assertIn("미결제약정·펀딩·청산", result["missing"])
                self.assertIn("현재가", result["uncertainty"])
                if sample:
                    self.assertIn("테이커", result["evidence"][-2])
                    self.assertIn("체결", result["counter"][1])
                    self.assertIn("5분봉 전체 매수·매도별 체결", result["missing"])
                else:
                    self.assertIn("매수·매도별 체결", result["missing"])

    def test_imbalance_sign_and_spread_use_exact_strings_and_midpoint(self):
        raw = book()
        bids, asks = raw["result"]["b"], raw["result"]["a"]
        bids[0] = ["99999999.999994", "7.123456"]
        for i, ask in enumerate(asks):
            ask[0] = f"99999999.99999{i+5}"
        obs = with_depth(observation("FLOW"), parse(raw, RECEIVED))
        row = calculate(obs, peer_signals(obs))
        metrics = row["metrics"]["depth"]
        self.assertEqual(metrics["spread"], 0.000001)
        self.assertEqual(metrics["spread_bps"], float(Fraction(20000, 199999999999989)))
        self.assertEqual(metrics["imbalance_pct"], float(Fraction(100*2998456, 14998456)))
        self.assertEqual(row["direction"], "WAIT")
        for bid, ask in zip(bids, asks):
            bid[1] = ask[1] = "0.000001"
        obs = with_depth(obs, parse(raw, RECEIVED))
        self.assertEqual(calculate(obs, peer_signals(obs))["metrics"]["depth"]["imbalance_pct"], 0.)

    def test_quote_exists_even_with_zero_mean_but_does_not_mask_missing_window_or_failure(self):
        obs = with_depth(observation("FLOW"))
        for bar in obs["inputs"]["bars"][-21:-1]:
            bar["volume"] = 0.
        base = peer_signals(obs)
        self.assertEqual(base["status"], "INSUFFICIENT")
        result = _validated(calculate(obs, base))
        self.assertEqual(set(result["metrics"]), {"depth"})
        self.assertIn(base["missing"][0], result["missing"])
        self.assertEqual(result["direction"], "WAIT")
        obs["inputs"]["bars"] = obs["inputs"]["bars"][-21:]
        short = peer_signals(obs)
        self.assertEqual(calculate(obs, short), short)
        failure = unavailable("ERROR", error=True)
        self.assertEqual(calculate(obs, failure), failure)

    def test_missing_malformed_delayed_and_unrelated_receipts_cannot_change_the_old_result(self):
        data = parse(book(), RECEIVED)
        for role in ("FLOW", "WHALE", "HUNTER"):
            obs = observation(role)
            base = peer_signals(obs)
            self.assertEqual(canonical(calculate(obs, base)), canonical(base))
            for invalid in (None, {}, dict(data, symbol="ETHUSDT"), dict(data, bids=[])):
                obs["inputs"]["depth"] = invalid
                self.assertEqual(calculate(obs, base), base)
            obs["inputs"]["depth"] = data
            if role != "FLOW":
                self.assertEqual(calculate(obs, base), base)
            for change in (dict(status="DELAYED"), dict(status="HISTORY"), dict(source="CSV"),
                           dict(symbol="ETHUSDT"), dict(asof_ms=RECEIVED-1), dict(asof_ms=CLOSE+I)):
                self.assertEqual(calculate(dict(obs, **change), base), base)
