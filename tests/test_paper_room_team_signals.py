"""Historical, offline tests for the point-in-time five-role market observations."""
from copy import deepcopy
from datetime import datetime, timezone
from statistics import stdev
import unittest
from unittest.mock import patch

from agents.analysis_app import chart_studies
from agents.analysis_team import Agent, first_round, frame
from agents.analysis_team_signals import analyze
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat


NAMES = ("CHART", "QUANT", "STRATEGY", "FLOW", "HUNTER")


def snapshot(bars, state="HISTORY"):
    close = bars[-1]["timestamp_ms"] + INTERVAL_MS
    asof = close + (INTERVAL_MS if state == "DELAYED" else 0)
    return frame(dict(orders_enabled=False, paper_only=True, live_trading_approved=False,
                      status=state, symbol="BTCUSDT", source="BYBIT",
                      asof=datetime.fromtimestamp(asof / 1000, timezone.utc).isoformat(),
                      market=dict(bars=bars, close_ms=close)))


def result(name, bars):
    return analyze(Agent(name).observe(snapshot(bars)))


class SignalTests(unittest.TestCase):
    def test_distinct_findings_share_correlated_price_family(self):
        frozen = snapshot(candles(200), "CURRENT")
        before = deepcopy(frozen)
        with patch("socket.socket", side_effect=AssertionError("unexpected socket")):
            opinions = first_round(frozen, analyze, NAMES)
        self.assertEqual(frozen, before)
        self.assertEqual([o["agent"] for o in opinions], list(NAMES))
        self.assertEqual(len({o["opinion_id"] for o in opinions}), len(NAMES))
        for opinion in opinions:
            name = opinion["agent"]
            self.assertTrue(opinion["verifiable"])
            self.assertEqual(set(opinion["input_ids"]), {"bars"})
            self.assertEqual(opinion["family"], "VOLUME" if name == "FLOW" else "PRICE")
            self.assertEqual(opinion["status"], "OBSERVED" if name == "CHART" else "PARTIAL")
            self.assertEqual(Agent(name).vote(opinion), "LONG" if name == "CHART" else "WAIT")
            self.assertFalse({"confidence", "probability", "win_rate", "order", "rank"} & opinion["metrics"].keys())
            for key in ("evidence", "counter", "scenarios", "invalid_if"):
                self.assertRegex(opinion[key][0], "[가-힣]")

    def test_fixed_seed_and_chart_calculations(self):
        bars = candles(200)
        last = chart_studies(bars)["points"][-1]
        chart = result("CHART", bars)
        numbers = chart["metrics"]
        self.assertEqual(numbers["rsi14"], last["rsi14"])
        self.assertEqual(numbers["atr14"], last["atr14"])
        self.assertAlmostEqual(numbers["adx14"], 100.)
        # A linear rise of 0.12 per bar gives an EMA lag difference of seven bars.
        self.assertAlmostEqual(numbers["macd"], 7 * .12)
        self.assertAlmostEqual(numbers["macd_signal9"], 7 * .12)
        self.assertAlmostEqual(numbers["sma20"], 122.74)
        self.assertAlmostEqual(numbers["sma50"], 120.94)
        self.assertAlmostEqual(numbers["band_upper"] - numbers["sma20"], 2 * .12 * (399 / 12)**.5)
        self.assertAlmostEqual(numbers["hlc3_vwap20_proxy"], 122.74)
        self.assertEqual(numbers["high20"], bars[-2]["high"])
        self.assertEqual(chart["direction"], "LONG")
        bars[-2]["high"] = bars[-1]["close"]
        self.assertEqual(result("CHART", bars)["direction"], "WAIT")
        for i, b in enumerate(bars):
            price = 200 - i * .1
            b.update(close=price, high=price+.05, low=price-.05, open=price+.04)
        self.assertEqual(result("CHART", bars)["direction"], "SHORT")

    def test_higher_intervals_end_before_any_open_bucket(self):
        bars = candles(200)
        before = result("CHART", bars)["metrics"]
        bars[-1].update(high=400., close=400.)
        after = result("CHART", bars)["metrics"]
        self.assertNotEqual(before["sma20"], after["sma20"])
        for key, count in (("15m", 3), ("1h", 12), ("4h", 48)):
            end = before[f"close_{key}_ms"]
            self.assertEqual(end % (count * INTERVAL_MS), 0)
            self.assertLessEqual(end, bars[-1]["timestamp_ms"])
            i = (end - bars[0]["timestamp_ms"]) // INTERVAL_MS
            expected = 100 * (bars[i-1]["close"] / bars[i-count]["open"] - 1)
            self.assertAlmostEqual(after[f"change_{key}_pct"], expected)
            self.assertEqual(before[f"change_{key}_pct"], after[f"change_{key}_pct"])
        # Fifty-five bars cannot guarantee a complete UTC-aligned 4h bucket.
        short = candles()
        for i, bar in enumerate(short):
            bar["timestamp_ms"] = (48 * 1000 + 1 + i) * INTERVAL_MS
        self.assertNotIn("change_4h_pct", result("CHART", short)["metrics"])

    def test_no_partial_outcome_or_lookahead_and_same_horizon_as_agent(self):
        bars = candles(62)
        # The signal uses only bars 0..54. An intrabar shock at 55 cannot change
        # that setup or enter the return. Keep the final SMA state comparable.
        bars[55].update(open=99., high=220., low=80.)
        agent = Agent("CHART")
        original = agent.analyze(agent.observe(snapshot(bars[:55])), analyze)
        self.assertEqual(agent.vote(original), "LONG")
        close = bars[-1]["timestamp_ms"] + INTERVAL_MS
        evaluated = agent.evaluate(original, bars[56:62],
                                   now=datetime.fromtimestamp(close / 1000, timezone.utc))
        for name, prefix in (("QUANT", "matched"), ("STRATEGY", "breakout")):
            short = result(name, bars[:-1])["metrics"]
            self.assertEqual(short[prefix + "_cases"], 0)
            self.assertNotIn(prefix + "_mean_pct", short)
            complete = result(name, bars)["metrics"]
            self.assertEqual(complete[prefix + "_cases"], 1)
            self.assertAlmostEqual(complete[prefix + "_mean_pct"], 100 * evaluated["change"])
            self.assertEqual(result(name, candles(69))["metrics"][prefix + "_cases"], 1)
            self.assertEqual(result(name, candles(70))["metrics"][prefix + "_cases"], 2)
        # A sustained shock changes today's SMA ordering but cannot retroactively
        # remove the independently measured breakout at 54.
        bars[55]["close"] = 210.
        self.assertEqual(result("QUANT", bars)["metrics"]["matched_cases"], 0)
        self.assertEqual(result("STRATEGY", bars)["metrics"]["breakout_cases"], 1)

    def test_quant_reports_observed_drawdown_and_sample_variation(self):
        bars = flat()
        bars[-2].update(close=90., low=90.)
        metrics = result("QUANT", bars)["metrics"]
        moves = [0.] * 52 + [-10., 100 * (100 / 90 - 1)]
        self.assertEqual(metrics["samples"], len(moves))
        self.assertAlmostEqual(metrics["mean_pct"], sum(moves) / len(moves))
        self.assertAlmostEqual(metrics["sample_sd_pct"], stdev(moves))
        self.assertAlmostEqual(metrics["max_drawdown_pct"], 10.)
        self.assertEqual(metrics["matched_cases"], 0)

    def test_lower_recovery_requires_strict_reentry_and_finished_observation(self):
        bars = candles(62)
        low = min(b["low"] for b in bars[34:54])
        bars[54].update(low=low-1, close=low+.1)
        setup = result("STRATEGY", bars[:55])
        self.assertIn("복귀", setup["summary"])
        self.assertEqual(setup["direction"], "WAIT")
        self.assertNotIn("recovery_mean_pct", setup["metrics"])
        observed = result("STRATEGY", bars)["metrics"]
        self.assertEqual(observed["breakout_cases"], 0)
        self.assertEqual(observed["recovery_cases"], 1)
        bars[54]["close"] = low
        self.assertEqual(result("STRATEGY", bars)["metrics"]["recovery_cases"], 0)

    def test_volume_has_no_book_or_cross_market_substitute(self):
        for vol, close, candidate in ((1299.9999, 100.4, False), (1300., 100.29999, False),
                                      (1300., 100.30001, True), (1300., 99.69999, True)):
            bars = flat()
            bars[-1].update(volume=vol, low=99., high=101., close=close)
            flow = result("FLOW", bars)
            hunter = result("HUNTER", bars)
            self.assertEqual(flow["metrics"]["volume_ratio"], vol / 1000)
            self.assertEqual(flow["metrics"]["prior_mean20"], 1000.)
            self.assertEqual(hunter["metrics"]["observed_symbols"], 1)
            self.assertIs(hunter["metrics"]["candidate"], candidate)
            self.assertEqual(hunter["direction"], "WAIT")
            self.assertNotIn("spread", flow["metrics"])
            self.assertNotIn("rank", hunter["metrics"])
        for b in bars:
            b["volume"] = 0.
        for name in ("FLOW", "HUNTER"):
            self.assertEqual(result(name, bars)["status"], "INSUFFICIENT")
        self.assertNotIn("hlc3_vwap20_proxy", result("CHART", bars)["metrics"])

    def test_invalid_or_future_bars_fail_closed_and_delay_blocks_direction(self):
        for name in NAMES:
            agent = Agent(name)
            delayed = analyze(agent.observe(snapshot(candles(), "DELAYED")))
            self.assertEqual((delayed["status"], delayed["direction"]), ("PARTIAL", "WAIT"))
            self.assertIn("최신 확정봉", delayed["missing"])
            obs = agent.observe(snapshot(candles()))
            for update in (dict(asof_ms=obs["close_ms"]-1), dict(close_ms=obs["close_ms"]+INTERVAL_MS),
                           dict(symbol="ETHUSDT"), dict(status="CURRENT", source="CSV")):
                rejected = analyze(dict(obs, **update))
                self.assertEqual((rejected["status"], rejected["direction"]), ("ERROR", "WAIT"))
            self.assertEqual(analyze(dict(obs, inputs={}))["status"], "INSUFFICIENT")
            obs["inputs"]["bars"][1]["timestamp_ms"] = obs["inputs"]["bars"][0]["timestamp_ms"]
            self.assertEqual(analyze(obs)["status"], "ERROR")

    def test_private_or_unverified_supplements_cannot_change_the_analysis(self):
        frozen = snapshot(candles(200))
        for name in NAMES:
            obs = Agent(name).observe(frozen)
            before = analyze(obs)
            obs["inputs"].update(ledger={"equity": 1e9}, statistics={"win_rate": 1.},
                                 universe={"ETHUSDT": 1}, flow={"spread": .02}, peer={"vote": "SHORT"})
            self.assertEqual(analyze(obs), before)
