"""Offline checks of Bybit's pre-settlement FLOW context and adjacent samples."""
from copy import deepcopy
from fractions import Fraction
import json
from unittest import TestCase

from agents import analysis_depth, analysis_prints
from agents.analysis_peer_signals import calculate as peer_signals
from agents.analysis_perp import URL, calculate, parse, valid, valid_previous
from agents.analysis_team import _validated, canonical, unavailable
from agents.analysis_team_answers import answer
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_depth import book
    from .test_paper_room_peer_signals import observation, peer
    from .test_paper_room_prints import CLOSE, RECEIVED, page
    from .test_paper_room_review_memory import _append
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_depth import book
    from test_paper_room_peer_signals import observation, peer
    from test_paper_room_prints import CLOSE, RECEIVED, page
    from test_paper_room_review_memory import _append
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


HOURS8 = 28_800_000


def ticker(close=CLOSE, **fields):
    row = dict(symbol="BTCUSDT", markPrice="99.9", indexPrice="100", openInterest="20.003",
               openInterestValue="1998.30", fundingRate="0.00000683", fundingCap="0.00333",
               fundingIntervalHour="8", nextFundingTime=str((close//HOURS8+1)*HOURS8))
    row.update(fields)
    return dict(retCode=0, time=close+1500, result=dict(category="linear", list=[row]))


def flow(**fields):
    obs = observation("FLOW")
    obs["inputs"]["perp"] = parse(ticker(**fields), RECEIVED)
    return obs


def prior(stamp=CLOSE-I+1500, **fields):
    raw = ticker(CLOSE-I, **dict({"markPrice":"100", "openInterest":"20", "openInterestValue":"2000"}, **fields))
    raw["time"] = stamp
    return dict(previous_seq=7, close_ms=CLOSE-I, asof_ms=stamp, created_ms=stamp,
                receipt=parse(raw, stamp))


class PreviousOpenInterestTests(TestCase):
    def test_timing_and_safe_number_are_strict_and_bad_links_preserve_the_single_observation(self):
        obs = flow()
        base = peer_signals(obs)
        single = canonical(calculate(obs, base))
        data = prior()
        self.assertTrue(valid_previous(dict(data, previous_seq=2**53-1, created_ms=CLOSE-1), CLOSE))
        for key in data:
            self.assertFalse(valid_previous({k:v for k,v in data.items() if k != key}, CLOSE))
        for close in (None, False, float(CLOSE), CLOSE+I, CLOSE-I, CLOSE+1):
            self.assertFalse(valid_previous(data, close))
        bad = [None, [], {}, dict(data, extra=True), dict(data, receipt={}),
               dict(data, asof_ms=data["asof_ms"]-1), dict(data, asof_ms=data["created_ms"]+1),
               dict(data, created_ms=CLOSE), dict(data, close_ms=CLOSE), dict(data, close_ms=CLOSE-2*I)]
        for key in ("previous_seq", "close_ms", "asof_ms", "created_ms"):
            bad.extend(dict(data, **{key:v}) for v in (True, float(data[key]), None, -1, 0, 2**53))
        for change in (dict(source="CSV"), dict(symbol="ETHUSDT"), dict(oi_btc="19.98"),
                       dict(oi_btc="0"), dict(provider_ms=CLOSE), dict(received_ms=CLOSE-1)):
            bad.append(dict(data, receipt=dict(data["receipt"], **change)))
        for previous in bad:
            with self.subTest(previous=previous):
                self.assertFalse(valid_previous(previous, CLOSE))
                obs["inputs"]["oi_change"] = previous
                self.assertEqual(canonical(calculate(obs, base)), single)

    def test_elapsed_is_the_exchange_interval_not_publication_time_or_a_constant_bar(self):
        for first, second in ((CLOSE-1, CLOSE), (CLOSE-I, CLOSE+I-1), (CLOSE-I+9286, CLOSE+1500)):
            obs = observation("FLOW")
            obs["asof_ms"] = second
            earlier = prior(first)
            earlier["created_ms"] = CLOSE-1
            obs["inputs"].update(perp=parse(dict(ticker(), time=second), second), oi_change=earlier)
            row = _validated(calculate(obs, peer_signals(obs)))
            self.assertEqual(row["metrics"]["oi_change"], dict(
                previous_seq=7, close_ms=CLOSE-I, asof_ms=first, created_ms=CLOSE-1, provider_ms=first,
                received_ms=first, oi_btc=20., elapsed_ms=second-first, delta_btc=.003, delta_pct=.015))
            self.assertIn(f"{(second-first)/1000:.3f}초", row["evidence"][-1])
            self.assertIn("미결제약정 증감은 +0.003 BTC (+0.015%)", row["evidence"][-1])
            self.assertIn("5분 변화율로 환산하지 않습니다", row["uncertainty"])
            self.assertEqual((row["direction"], row["status"], row["family"]), ("WAIT", "PARTIAL", "VOLUME"))

    def test_paired_evidence_does_not_shift_quote_or_taker_citations(self):
        obs = flow()
        data = obs["inputs"]
        data.update(depth=analysis_depth.parse(book(), RECEIVED), trades=analysis_prints.parse(page(), RECEIVED))
        base = analysis_depth.calculate(obs, analysis_prints.calculate(obs, peer_signals(obs)))
        original = calculate(obs, base)
        previous = prior()
        previous["receipt"]["received_ms"] += 50
        previous.update(asof_ms=CLOSE-I+2100, created_ms=CLOSE-I+3200)
        data["oi_change"] = previous
        preserved = canonical([obs, base])
        row = _validated(calculate(obs, base))
        self.assertEqual(canonical([obs, base]), preserved)
        self.assertEqual(row, calculate(json.loads(canonical(obs)), base))
        self.assertEqual(row["metrics"]["oi_change"]["received_ms"], CLOSE-I+1550)
        self.assertEqual(row["metrics"]["oi_change"]["elapsed_ms"], I)
        self.assertEqual(row["evidence"][:-1], original["evidence"][:-1])
        self.assertEqual(row["counter"][1:], original["counter"][1:])
        detail = row["evidence"][-1]
        self.assertTrue(detail.startswith(original["evidence"][-1]))
        self.assertIn("2023-11-15 11:50:01.500 KST", detail)
        self.assertIn("직전 분석 #7의 Bybit 2023-11-15 11:45:01.500 KST", detail)
        self.assertIn("두 관측값", row["counter"][0])
        self.assertNotIn("미결제약정 변화 이력", row["missing"])
        self.assertIn("청산 자료", row["missing"])
        self.assertNotEqual(row["scenarios"], original["scenarios"])
        self.assertNotEqual(row["invalid_if"], original["invalid_if"])
        del data["perp"]
        self.assertEqual(calculate(obs, base), base)

    def test_negative_flat_and_extreme_changes_are_not_rounded_before_computing_pct(self):
        for amount, value in (("30", "3000"), ("20.003", "2000.30"), ("20.003001", "2000.30"),
                              ("99999999.999999", "9999999999.99")):
            obs = flow()
            obs["inputs"]["oi_change"] = prior(openInterest=amount, openInterestValue=value)
            row = calculate(obs, peer_signals(obs))
            delta = Fraction("20.003") - Fraction(amount)
            stats = row["metrics"]["oi_change"]
            self.assertEqual(stats["delta_btc"], float(delta))
            self.assertEqual(stats["delta_pct"], float(100*delta / Fraction(amount)))
            self.assertEqual(row["direction"], "WAIT")
        obs["inputs"]["perp"] = parse(ticker(markPrice="1000000", openInterest="0.000001",
                                              openInterestValue="1"), RECEIVED)
        row = calculate(obs, peer_signals(obs))
        self.assertNotIn("(-100%)", row["evidence"][-1])
        self.assertGreater(row["metrics"]["oi_change"]["delta_pct"], -100)


class PerpReceiptTests(TestCase):
    def test_capture_keeps_exact_allowlist_and_original_amount_strings(self):
        self.assertEqual(URL, "https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT")
        raw = ticker(deliveryTime="0", lastPrice="101", singleOpenInterest="10",
                     singleOpenInterestValue="999", bid1Size="2", extra="EXTERNAL")
        original = deepcopy(raw)
        receipt = parse(raw, RECEIVED)
        self.assertEqual(raw, original)
        self.assertEqual(receipt, dict(source="BYBIT", symbol="BTCUSDT", provider_ms=CLOSE+1500,
            received_ms=RECEIVED, next_funding_ms=(CLOSE//HOURS8+1)*HOURS8, interval_hours=8,
            mark_price="99.9", index_price="100", oi_btc="20.003", oi_value_usdt="1998.30",
            funding_rate="0.00000683", funding_cap="0.00333"))
        self.assertTrue(valid(json.loads(canonical(receipt)), CLOSE, RECEIVED))
        for key in receipt:
            self.assertFalse(valid({k: v for k, v in receipt.items() if k != key}, CLOSE, RECEIVED))
        for fields in (dict(symbol="ETHUSDT"), dict(source="OKX"), dict(interval_hours=8.0),
                       dict(interval_hours=1), dict(extra="EXTERNAL"), dict(next_funding_ms="123")):
            self.assertFalse(valid(dict(receipt, **fields), CLOSE, RECEIVED))

    def test_mixed_wrong_or_missing_contracts_cannot_be_selected(self):
        raw = ticker()
        result = raw["result"]
        for invalid in (None, [], {}, dict(raw, retCode=False), dict(raw, retCode="0"),
                        dict(raw, retCode=10006), dict(raw, result=None), dict(raw, result={}),
                        dict(raw, result=dict(result, category="inverse")),
                        dict(raw, result=dict(result, symbol="SOLUSDT")), ticker(category="spot"),
                        ticker(symbol="BTCUSD"), ticker(symbol="BTCUSDT "), ticker(deliveryTime="1"),
                        ticker(fundingIntervalHour=8), ticker(fundingIntervalHour="4"),
                        ticker(nextFundingTime=RECEIVED), ticker(nextFundingTime="９"*13)):
            with self.assertRaisesRegex(ValueError, "^INVALID_PERP$"):
                parse(invalid, RECEIVED)
        for entries in (None, {}, tuple(result["list"]), [], [None], result["list"]*2):
            with self.assertRaises(ValueError):
                parse(dict(raw, result=dict(result, list=entries)), RECEIVED)
        for key in result["list"][0]:
            data = ticker()
            del data["result"]["list"][0][key]
            with self.assertRaises(ValueError):
                parse(data, RECEIVED)

    def test_exact_slot_cutoff_and_receipt_lag(self):
        raw = dict(ticker(), time=CLOSE)
        receipt = parse(raw, CLOSE+10_000)
        self.assertTrue(valid(receipt, CLOSE, CLOSE+10_000))
        self.assertTrue(valid(receipt, CLOSE, CLOSE+I-1))
        self.assertTrue(valid(parse(raw, CLOSE), CLOSE, CLOSE))
        for close, cutoff in ((CLOSE, CLOSE+9999), (CLOSE, CLOSE+I), (CLOSE-1, CLOSE+10_000),
                              (CLOSE+I, CLOSE+I), (float(CLOSE), CLOSE+10_000), (CLOSE, True)):
            self.assertFalse(valid(receipt, close, cutoff))
        for updates in (dict(provider_ms=CLOSE-1), dict(provider_ms=CLOSE+10_001),
                        dict(provider_ms=float(CLOSE)), dict(received_ms=CLOSE+10_001),
                        dict(received_ms=True), dict(received_ms=None)):
            self.assertFalse(valid(dict(receipt, **updates), CLOSE, CLOSE+I-1))
        for now in (CLOSE-1, CLOSE+10_001, CLOSE+I, True, None, float(CLOSE)):
            with self.assertRaises(ValueError):
                parse(raw, now)
        with self.assertRaises(ValueError):
            parse(dict(raw, time=CLOSE-1), RECEIVED)

    def test_next_utc_funding_boundary_changes_exactly_at_settlement(self):
        boundary = (CLOSE//HOURS8+1)*HOURS8
        for close, stamp, upcoming in ((boundary-I, boundary-1, boundary),
                                       (boundary, boundary, boundary+HOURS8)):
            raw = dict(ticker(close), time=stamp)
            receipt = parse(raw, stamp)
            self.assertEqual(receipt["next_funding_ms"], upcoming)
            self.assertTrue(valid(receipt, close, stamp))
            for invalid in (upcoming-1, upcoming+1, upcoming+HOURS8, upcoming-HOURS8):
                self.assertFalse(valid(dict(receipt, next_funding_ms=invalid), close, stamp))
                with self.assertRaises(ValueError):
                    parse(dict(ticker(close, nextFundingTime=str(invalid)), time=stamp), stamp)

    def test_decimal_width_one_cent_tolerance_and_rate_bounds_on_capture_and_replay(self):
        original = parse(ticker(), RECEIVED)
        for field, key in (("markPrice", "mark_price"), ("indexPrice", "index_price"),
                           ("openInterest", "oi_btc"), ("openInterestValue", "oi_value_usdt"),
                           ("fundingRate", "funding_rate"), ("fundingCap", "funding_cap")):
            bad = [None, True, 1, 0.1, float("nan"), "", "00", ".1", "0.", "+0.001", "0.0\n",
                   "NaN", "Infinity", "0.000000001", "0.１", "١", "1e-3", "1"*5000]
            if field != "fundingRate":
                bad.extend(["-0.001", "0.00"])
            if field in ("markPrice", "indexPrice", "openInterest"):
                bad.extend(["100000000", "0.0000001"])
            if field == "openInterestValue":
                bad.extend(["1998.300", "1998.31", "10000000000000000"])
            if field == "fundingRate":
                bad.extend(["-0.00", "-0.00333001", "0.00333001"])
            if field == "fundingCap":
                bad.extend(["1", "0.00000682"])
            for value in bad:
                with self.assertRaisesRegex(ValueError, "^INVALID_PERP$"):
                    parse(ticker(**{field: value}), RECEIVED)
                self.assertFalse(valid(dict(original, **{key: value}), CLOSE, RECEIVED))
        for rate in ("-0.00333", "0.00333", "0", "0.00000000"):
            self.assertTrue(valid(parse(ticker(fundingRate=rate), RECEIVED), CLOSE, RECEIVED))
        for value in ("99.99", "100.01"):
            raw = ticker(markPrice="100", openInterest="1", openInterestValue=value)
            self.assertTrue(valid(parse(raw, RECEIVED), CLOSE, RECEIVED))

    def test_public_metric_must_reproduce_every_cent_even_within_price_tolerance(self):
        # Both mathematically acceptable quotes below lose a cent or more
        # in a JSON number. A large amount that round-trips remains usable.
        exact = ticker(markPrice="99999998", openInterest="99999999", openInterestValue="9999999700000002.00")
        self.assertTrue(valid(parse(exact, RECEIVED), CLOSE, RECEIVED))
        for quantity, quoted in (("10000000", "100000000000000.01"), ("99999999", "9999999800000001.01")):
            raw = ticker(markPrice=quantity, openInterest=quantity, openInterestValue=quoted)
            self.assertEqual(Fraction(quoted)-int(quantity)**2, Fraction(1, 100))
            self.assertNotEqual(Fraction(str(float(quoted))), Fraction(quoted))
            with self.assertRaises(ValueError):
                parse(raw, RECEIVED)
            receipt = dict(parse(exact, RECEIVED), mark_price=quantity, oi_btc=quantity, oi_value_usdt=quoted)
            self.assertFalse(valid(receipt, CLOSE, RECEIVED))


class PerpOpinionTests(TestCase):
    def test_pre_settlement_rate_and_index_denominator_are_not_paid_costs_or_directional_votes(self):
        for rate, text in (("0.00000683", "+0.000683%"), ("-0.00000001", "-0.000001%"), ("0", "+0%")):
            obs = flow(fundingRate=rate, indexPrice="99.7")
            result = _validated(calculate(obs, peer_signals(obs)))
            self.assertEqual((result["status"], result["direction"], result["family"]), ("PARTIAL", "WAIT", "VOLUME"))
            expected = dict(source="BYBIT", symbol="BTCUSDT", provider_ms=CLOSE+1500, received_ms=RECEIVED,
                            next_funding_ms=(CLOSE//HOURS8+1)*HOURS8, interval_hours=8,
                            mark_price=99.9, index_price=99.7, oi_btc=20.003, oi_value_usdt=1998.3,
                            funding_rate=float(rate), funding_cap=.00333, funding_pct=float(100*Fraction(rate)),
                            basis_bps=float(Fraction(20_000, 997)))
            self.assertEqual(result["metrics"]["perp"], expected)
            for fragment in ("Bybit BTCUSDT 무기한", "펀딩비율", "미결제약정", "괴리", "bp", "KST", text):
                self.assertIn(fragment, result["evidence"][-1])
            self.assertIn("확정되지 않았습니다", result["uncertainty"])
            self.assertIn("증감", result["counter"][0])
            self.assertNotIn("미결제약정·펀딩·청산", result["missing"])
            self.assertIn("청산 자료", result["missing"])

    def test_mixed_inputs_retain_all_earlier_evidence_metrics_and_counter_order(self):
        for depth in (False, True):
            for trades in (False, True):
                obs = observation("FLOW", flow=peer("BTCUSDT", close=101.))
                inputs = obs["inputs"]
                inputs["perp"] = parse(ticker(), RECEIVED)
                if trades:
                    inputs["trades"] = analysis_prints.parse(page(), RECEIVED)
                if depth:
                    inputs["depth"] = analysis_depth.parse(book(), RECEIVED)
                base = analysis_depth.calculate(obs, analysis_prints.calculate(obs, peer_signals(obs)))
                before = canonical([obs, base])
                result = _validated(calculate(obs, base))
                self.assertEqual(canonical([obs, base]), before)
                self.assertEqual(calculate(json.loads(canonical(obs)), base), result)
                self.assertEqual(result["metrics"], dict(base["metrics"], perp=result["metrics"]["perp"]))
                self.assertIn("peer", result["metrics"])
                self.assertEqual(result["metrics"]["perp"]["basis_bps"], -10.)
                self.assertEqual(result["evidence"][:-1], base["evidence"])
                self.assertEqual(result["counter"][1:], base["counter"])
                if trades:
                    self.assertIn("테이커", result["evidence"][-2-int(depth)])
                if depth:
                    self.assertIn("5단계 호가", result["evidence"][-2])
                self.assertEqual(result["direction"], "WAIT")

    def test_zero_volume_does_not_invent_a_ratio_or_bypass_missing_history(self):
        obs = flow()
        for bar in obs["inputs"]["bars"][-21:-1]:
            bar["volume"] = 0.
        base = peer_signals(obs)
        self.assertEqual(base["status"], "INSUFFICIENT")
        result = _validated(calculate(obs, base))
        self.assertEqual(set(result["metrics"]), {"perp"})
        self.assertIn(base["missing"][0], result["missing"])
        self.assertIn("호가와 스프레드", result["missing"])
        self.assertEqual(result["direction"], "WAIT")
        obs["inputs"]["bars"] = obs["inputs"]["bars"][-21:]
        short = peer_signals(obs)
        self.assertEqual(calculate(obs, short), short)

    def test_saved_flow_answer_quotes_the_requested_snapshot_without_exponential_notation(self):
        current = report(flat())
        current["sources"] = dict(perp=parse(ticker(), RECEIVED), depth=analysis_depth.parse(book(), RECEIVED),
                                  trades=analysis_prints.parse(page(), RECEIVED))
        events = []
        _append(events, current, "research")
        initial = events[0]["data"]
        users = [row for row in initial["opinions"] if "perp" in row["input_ids"]]
        self.assertEqual([r["agent"] for r in users], ["FLOW"])
        row = users[0]
        current.clear()
        for question, offsets in (("펀딩비율", (1,)), ("Bybit BTCUSDT 호가·펀딩비·미결제약정", (2, 1)),
                                  ("체결 표본", (3,))):
            reply = answer(initial, "FLOW", question)
            self.assertEqual(reply["reference"], row["opinion_id"])
            for i in (1, 2, 3):
                self.assertEqual(row["evidence"][-i] in reply["answer"], i in offsets)
            self.assertEqual("+0.000683%" in reply["answer"], 1 in offsets)

    def test_other_roles_bad_receipts_noncurrent_sources_and_errors_preserve_base(self):
        obs = flow()
        base = peer_signals(obs)
        failure = unavailable("ERROR", error=True)
        self.assertEqual(calculate(obs, failure), failure)
        for change in (dict(agent="WHALE"), dict(source="OKX"), dict(symbol="ETHUSDT"), dict(status="HISTORY"),
                       dict(status="DELAYED"), dict(asof_ms=RECEIVED-1), dict(asof_ms=CLOSE+I)):
            self.assertEqual(canonical(calculate(dict(obs, **change), base)), canonical(base))
        receipt = obs["inputs"].pop("perp")
        self.assertEqual(canonical(calculate(obs, base)), canonical(base))
        for invalid in (None, {}, dict(receipt, oi_btc="20.1"), dict(receipt, funding_rate="1")):
            obs["inputs"]["perp"] = invalid
            self.assertEqual(canonical(calculate(obs, base)), canonical(base))
