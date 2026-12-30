"""Synthetic, local Bybit trade pages. No network or private observations."""
from copy import deepcopy
from unittest import TestCase

from agents.analysis_peer_signals import calculate as baseline
from agents.analysis_prints import URL, calculate, confirm, parse, split_page, valid, valid_metrics
from agents.analysis_team import _validated, canonical, unavailable
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_peer_signals import observation, peer
    from .test_paper_room_rule_evidence import flat
else:
    from test_paper_room_peer_signals import observation, peer
    from test_paper_room_rule_evidence import flat


CLOSE = flat()[-1]["timestamp_ms"] + I
RECEIVED = CLOSE + 2000


def page(count=100):
    rows = [dict(execId=f"test-only-{i}", time=str(CLOSE-1-i), symbol="BTCUSDT",
                 side="Buy" if i % 2 == 0 else "Sell", size=str((i+1)/1000),
                 price="100", isBlockTrade=False) for i in range(count)]
    return dict(retCode=0, time=CLOSE+1000, result=dict(category="linear", list=rows))


def observed(role, receipt, **extra):
    obs = observation(role, **extra)
    obs["inputs"]["trades"] = receipt
    return obs


class TradePageTests(TestCase):
    def test_split_at_exact_boundary_and_keep_dedup_separate_from_confirmation(self):
        raw = page(4)
        rows = raw["result"]["list"]
        rows[0].update(time=str(CLOSE+1), price="104")
        rows[1].update(time=str(CLOSE), price="101")
        rows.insert(1, rows[0].copy())
        rows.append(dict(rows[-1], execId="block", isBlockTrade=True, price="90"))
        closed, active = split_page(raw, RECEIVED)
        self.assertEqual(closed, parse(raw, RECEIVED))
        self.assertEqual((closed["min_price"], closed["max_price"]), ("100", "100"))
        self.assertEqual((active["min_price"], active["max_price"]), ("101", "104"))
        self.assertEqual([r[0] for r in active["rows"]], [CLOSE+1, CLOSE])
        self.assertEqual([r[0] for r in closed["rows"]], [CLOSE-3, CLOSE-4])
        self.assertNotIn("execId", canonical([active, closed]))
        self.assertFalse(valid(active, CLOSE, RECEIVED))
        self.assertFalse(valid(active, CLOSE+I, RECEIVED+I))
        self.assertIsNone(confirm(closed, CLOSE+I, CLOSE+I, RECEIVED+I))
        self.assertIsNone(confirm(active, CLOSE, CLOSE+1, RECEIVED))
        self.assertIsNone(confirm(active, CLOSE+2*I, CLOSE+2*I, RECEIVED+2*I))
        self.assertTrue(valid(confirm(active, CLOSE+I, CLOSE+I, RECEIVED+I), CLOSE+I, RECEIVED+I))

    def test_two_clocks_are_required_and_preserved_in_metrics(self):
        closed, active = split_page(dict(page(), time=CLOSE-1), CLOSE-1)
        self.assertIsNone(closed)
        sample = confirm(active, CLOSE, CLOSE+1000, RECEIVED)
        self.assertTrue(valid(sample, CLOSE, RECEIVED))
        self.assertIsNone(confirm(sample, CLOSE, CLOSE+1000, RECEIVED))
        for key in ("min_price", "max_price", "confirm_provider_ms", "confirm_received_ms"):
            self.assertFalse(valid({k:v for k,v in sample.items() if k != key}, CLOSE, RECEIVED))
        for role in ("FLOW", "WHALE"):
            obs = observed(role, sample)
            out = _validated(calculate(obs, baseline(obs)))
            data = out["metrics"]["prints"]
            self.assertEqual((data["received_ms"], data["confirm_received_ms"]), (CLOSE-1, RECEIVED))
            self.assertIn("마감 전", " ".join(out["evidence"]))
            for row, check in ((sample, valid), (data, lambda r,c,t: valid_metrics(role,r,c,t))):
                self.assertTrue(check(row, CLOSE, RECEIVED))
                self.assertFalse(check(row, CLOSE, RECEIVED-1))
                self.assertFalse(check(row, CLOSE, CLOSE+I))
                for change in (dict(provider_ms=CLOSE-2), dict(received_ms=CLOSE),
                               dict(confirm_provider_ms=CLOSE-1), dict(confirm_received_ms=CLOSE),
                               dict(confirm_received_ms=True), dict(confirm_provider_ms=RECEIVED+1)):
                    self.assertFalse(check(dict(row, **change), CLOSE, RECEIVED))
            for change in (dict(count=99), dict(volume_btc=float("nan")), dict(volume_btc=0),
                           dict(median_btc=1) if role=="WHALE" else dict(buy_btc=1)):
                self.assertFalse(valid_metrics(role, dict(data, **change), CLOSE, RECEIVED))


    def test_one_closed_candle_only_without_ids_or_provider_metadata(self):
        self.assertEqual(URL, "https://api.bybit.com/v5/market/recent-trade?category=linear&symbol=BTCUSDT&limit=1000")
        raw = page(7)
        rows = raw["result"]["list"]
        for row, ms in zip(rows, (CLOSE+1000, CLOSE, CLOSE-1, CLOSE-2, CLOSE-3, CLOSE-I, CLOSE-I-1)):
            row.update(time=str(ms), unused="EXTERNAL_TEXT")
        for row, price in zip(rows, ("500", "499", "100.01", "600", "99.99", "100", "1")):
            row["price"] = price
        rows[3]["isBlockTrade"] = True
        before = deepcopy(raw)
        data = parse(raw, RECEIVED)
        self.assertEqual(raw, before)
        self.assertEqual(data, dict(source="BYBIT", symbol="BTCUSDT", provider_ms=CLOSE+1000,
                                    min_price="99.99", max_price="100.01",
                                    received_ms=RECEIVED, rows=[[CLOSE-1, "Buy", "0.003"],
                                                              [CLOSE-3, "Buy", "0.005"],
                                                              [CLOSE-I, "Sell", "0.006"]]))
        self.assertTrue(valid(data, CLOSE, RECEIVED))
        self.assertTrue(valid(data, CLOSE, CLOSE+I-1))
        self.assertNotIn("test-only", canonical(data))
        self.assertNotIn("EXTERNAL_TEXT", canonical(data))

    def test_bound_pair_is_exact_validated_and_optional_only_for_legacy_receipts(self):
        raw = page(2)
        raw["result"]["list"][0]["price"] = "0.000000000001"
        bounded = parse(raw, RECEIVED)
        self.assertEqual((bounded["min_price"], bounded["max_price"]), ("0.000000000001", "100"))
        self.assertTrue(valid(bounded, CLOSE, RECEIVED))
        legacy = {k: v for k, v in bounded.items() if k not in ("min_price", "max_price")}
        self.assertTrue(valid(legacy, CLOSE, RECEIVED))
        for fields in (dict(min_price="1"), dict(max_price="100"), dict(min_price="101", max_price="100"),
                       dict(min_price="1", max_price="100", rows=legacy["rows"][:1])):
            self.assertFalse(valid(dict(legacy, **fields), CLOSE, RECEIVED))
        for key in ("min_price", "max_price"):
            for bad in (None, -1, 100., False, "NaN", "0", "-1", "1e4", "99.0000000000001"):
                self.assertFalse(valid(dict(bounded, **{key:bad}), CLOSE, RECEIVED))
        raw["result"]["symbol"] = "ETHUSDT"
        with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
            parse(raw, RECEIVED)

    def test_deduplication_never_collapses_distinct_same_millisecond_fills(self):
        raw = page(1)
        rows = raw["result"]["list"]
        rows.extend([rows[0].copy(), dict(rows[0], execId="different")])
        data = parse(raw, RECEIVED)
        self.assertEqual(data["rows"], [[CLOSE-1, "Buy", "0.001"]] * 2)
        self.assertTrue(valid(data, CLOSE, RECEIVED))
        for change in (dict(size="0.1"), dict(side="Sell"), dict(price="101"), dict(isBlockTrade=True)):
            rows[1] = dict(rows[0], **change)
            with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
                parse(raw, RECEIVED)

    def test_empty_is_distinct_from_corrupt_and_stale(self):
        for raw in (page(0), page(1), page(2), page(3)):
            rows = raw["result"]["list"]
            for row in rows:
                row.update({1: dict(time=str(CLOSE)), 2: dict(time=str(CLOSE-I-1)),
                            3: dict(isBlockTrade=True)}[len(rows)])
            with self.assertRaisesRegex(ValueError, "^EMPTY_PRINTS$"):
                parse(raw, RECEIVED)
        raw = page()
        for invalid in (None, [], {}, page(1001), dict(raw, result=None), dict(raw, retCode=False),
                        dict(raw, retCode=10006), dict(raw, retCode="0"), dict(raw, time=CLOSE-1),
                        dict(raw, time=RECEIVED+1), dict(raw, time=float(CLOSE)),
                        dict(raw, result=dict(raw["result"], category="inverse")),
                        dict(raw, result=dict(category="linear", list=[None]))):
            with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
                parse(invalid, RECEIVED)
        for received in (True, RECEIVED/1000, None, CLOSE+I):
            with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
                parse(raw, received)

    def test_bad_trade_invalidates_even_discarded_parts_of_page(self):
        for change in (dict(time=str(CLOSE+1001)), dict(time="0000000000000"), dict(time=CLOSE),
                       dict(execId=""), dict(execId="   "), dict(execId="a"*129), dict(side="BUY"),
                       dict(symbol="ETHUSDT"), dict(category="inverse"), dict(isBlockTrade=1),
                       dict(side=None), dict(execId=1)):
            raw = page(2)
            raw["result"]["list"][0].update(change)
            with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
                parse(raw, RECEIVED)
        raw = page(2)
        raw["result"]["list"].reverse()
        with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
            parse(raw, RECEIVED)
        for key in ("size", "price"):
            for amount in (0.1, None, True, "", "00", "NaN", "-1", "1e2", "0.0000", "1"*60, "０.００１"):
                raw = page(3)
                raw["result"]["list"][0].update(time=str(CLOSE), **{key: amount})
                with self.assertRaisesRegex(ValueError, "^INVALID_PRINTS$"):
                    parse(raw, RECEIVED)

    def test_replay_validates_strict_schema_order_and_original_cutoff(self):
        receipt = parse(page(1000), RECEIVED)
        self.assertTrue(valid(receipt, CLOSE, RECEIVED))
        self.assertEqual(len(receipt["rows"]), 1000)
        for close, asof in ((CLOSE, RECEIVED-1), (CLOSE, CLOSE+I), (CLOSE-1, RECEIVED),
                            (CLOSE+I, CLOSE+I), (float(CLOSE), RECEIVED), (CLOSE, None)):
            self.assertFalse(valid(receipt, close, asof))
        for change in (dict(provider_ms=True), dict(received_ms=float(RECEIVED)),
                       dict(provider_ms=CLOSE-1), dict(provider_ms=RECEIVED+1), dict(symbol="ETHUSDT"),
                       dict(source="OKX"), dict(extra="untrusted"), dict(rows=[]),
                       dict(rows=receipt["rows"]*2), dict(rows=receipt["rows"][::-1])):
            self.assertFalse(valid(dict(receipt, **change), CLOSE, RECEIVED))
        for row in (None, [0], [CLOSE-1, "Buy", "1", "id"], [CLOSE, "Buy", "1"],
                    [CLOSE-I-1, "Sell", "1"], [CLOSE-1, "Buy", -3], [CLOSE-1, "Buy", "NaN"],
                    [CLOSE-1, "Side", "1"], (CLOSE-1, "Buy", "1")):
            self.assertFalse(valid(dict(receipt, rows=[row]), CLOSE, RECEIVED))


class TradeEvidenceTests(TestCase):
    def test_valid_taker_sample_is_independent_of_a_zero_average_on_new_receipts(self):
        bounded = parse(page(), RECEIVED)
        obs = observed("FLOW", bounded)
        for bar in obs["inputs"]["bars"][-21:-1]:
            bar["volume"] = 0.
        base = baseline(obs)
        self.assertEqual(base["status"], "INSUFFICIENT")
        saved = canonical([obs, base])
        row = _validated(calculate(obs, base))
        self.assertEqual(canonical([obs, base]), saved)
        self.assertEqual((row["status"], row["family"], row["direction"]), ("PARTIAL", "VOLUME", "WAIT"))
        self.assertEqual(set(row["metrics"]), {"volume", "prints"})
        self.assertEqual(row["metrics"]["volume"], 1000.)
        self.assertEqual(row["metrics"]["prints"]["buy_btc"], 2.5)
        self.assertEqual(row["metrics"]["prints"]["sell_btc"], 2.55)
        self.assertIn(base["missing"][0], row["missing"])
        self.assertIn("호가와 스프레드", row["missing"])
        self.assertIn("테이커", row["evidence"][-1])
        # Versionless saved evidence keeps its original insufficient opinion.
        legacy = {k: v for k, v in bounded.items() if k not in ("min_price", "max_price")}
        for receipt in (legacy, dict(bounded, min_price="99"), dict(bounded, max_price="101")):
            obs["inputs"]["trades"] = receipt
            self.assertEqual(canonical(calculate(obs, base)), canonical(base))
        obs["inputs"]["trades"] = bounded
        obs["inputs"]["bars"][-1]["volume"] = 5.049
        self.assertEqual(calculate(obs, base), base)
        obs["inputs"]["bars"] = obs["inputs"]["bars"][-21:]
        obs["inputs"]["bars"][-1]["volume"] = 1000.
        short = baseline(obs)
        self.assertEqual(calculate(obs, short), short)

    def test_whale_distribution_is_observed_only_and_no_raw_prints_are_returned(self):
        for n, expected in ((100, (0.0505, 0.099, 0.1)), (101, (0.051, 0.1, 0.101)),
                            (1000, (0.5005, 0.99, 1.0))):
            obs = observed("WHALE", parse(page(n), RECEIVED))
            result = _validated(calculate(obs, baseline(obs)))
            self.assertEqual((result["status"], result["family"], result["direction"]),
                             ("PARTIAL", "VOLUME", "WAIT"))
            self.assertEqual(result["metrics"], dict(prints=dict(
                source="BYBIT", symbol="BTCUSDT", provider_ms=CLOSE+1000, received_ms=RECEIVED,
                count=n, first_ms=CLOSE-n, last_ms=CLOSE-1, volume_btc=n*(n+1)/2000,
                median_btc=expected[0], p99_btc=expected[1], max_btc=expected[2])))
            self.assertIn("의도", result["counter"][0])
            self.assertIn("온체인", result["uncertainty"])
            self.assertIn("일부", result["evidence"][0])
            self.assertNotIn("rows", canonical(result))
            self.assertNotIn("confidence", canonical(result))

    def test_whale_abstains_when_p99_would_always_be_the_maximum(self):
        obs = observed("WHALE", parse(page(99), RECEIVED))
        result = _validated(calculate(obs, baseline(obs)))
        self.assertEqual(result["status"], "INSUFFICIENT")
        self.assertIn("99건", result["missing"][0])
        self.assertEqual(result["metrics"], {})
        self.assertEqual(result["evidence"], [])

    def test_flow_keeps_venue_measurements_and_reports_only_observed_taker_sides(self):
        for extra in ({}, dict(flow=peer("BTCUSDT", close=101., volume=2000.))):
            obs = observed("FLOW", parse(page(), RECEIVED), **extra)
            base = baseline(obs)
            original = deepcopy((obs, base))
            result = _validated(calculate(obs, base))
            self.assertEqual((obs, base), original)
            self.assertEqual((result["status"], result["family"], result["direction"]),
                             ("PARTIAL", "VOLUME", "WAIT"))
            self.assertEqual(result["metrics"], dict(base["metrics"], prints=dict(
                source="BYBIT", symbol="BTCUSDT", provider_ms=CLOSE+1000, received_ms=RECEIVED,
                count=100, first_ms=CLOSE-100, last_ms=CLOSE-1, volume_btc=5.05,
                buy_count=50, buy_btc=2.5, sell_count=50, sell_btc=2.55)))
            self.assertEqual(result["evidence"][:-1], base["evidence"])
            self.assertIn("테이커", result["evidence"][-1])
            self.assertIn("호가와 스프레드", result["missing"])
            self.assertIn("5분봉 전체", result["missing"][0])
            self.assertNotIn("매수·매도별 체결", result["missing"])
        obs = observed("FLOW", parse(page(1), RECEIVED))
        sample = calculate(obs, baseline(obs))["metrics"]["prints"]
        self.assertEqual((sample["buy_count"], sample["sell_count"], sample["sell_btc"]), (1, 0, 0.))

    def test_no_optional_receipt_no_signal_and_errors_are_never_masked(self):
        receipt = parse(page(), RECEIVED)
        for name in ("WHALE", "FLOW", "HUNTER"):
            obs = observation(name)
            base = baseline(obs)
            self.assertEqual(canonical(calculate(obs, base)), canonical(base))
            for other in (None, {}, dict(receipt, source="CSV"), dict(receipt, received_ms=CLOSE+10001)):
                obs["inputs"]["trades"] = other
                self.assertEqual(calculate(obs, base), base)
            obs["inputs"]["trades"] = receipt
            failure = unavailable("ERROR", error=True)
            self.assertEqual(calculate(obs, failure), failure)
            if name == "HUNTER":
                self.assertEqual(calculate(obs, base), base)
            for change in (dict(source="CSV"), dict(status="HISTORY"), dict(status="DELAYED"),
                           dict(symbol="SOLUSDT"), dict(asof_ms=RECEIVED-1)):
                self.assertEqual(calculate(dict(obs, **change), base), base)
