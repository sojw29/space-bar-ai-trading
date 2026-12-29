"""Cross-check isolated desks against the unmodified V26 and paper-room review."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from math import sqrt
import unittest
from unittest.mock import patch

from agents import analysis_desk_evidence as desk
from agents.analysis_app import market_view
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK, replay

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_advisors import forced_panel
    from .test_paper_room_rule_evidence import flat
else:
    from test_paper_room import candles
    from test_paper_room_advisors import forced_panel
    from test_paper_room_rule_evidence import flat


def snapshot(bars):
    return dict(bars=bars, close_ms=bars[-1]["timestamp_ms"] + INTERVAL_MS,
                meeting=replay(bars[-LOOKBACK:])["latest"]["meeting"])


class DeskEvidenceTests(unittest.TestCase):
    def assert_equivalent(self, market):
        source = market["meeting"]
        original = deepcopy(market)
        rows = desk.inspect_market(market)
        self.assertEqual(tuple(rows), ("ATLAS", "ORBIT", "ECHO", "PULSE", "QUANT", "APEX", "COMMANDER"))
        self.assertEqual(desk.run(market, "ALL"), rows)
        for name, row in rows.items():
            self.assertEqual(row, desk.run(market, name))
            self.assertEqual(row["agent"], name)
            self.assertEqual(set(row), {"agent", "task", "decision", "status", "metrics",
                                       "result", "evidence", "counter", "risk", "invalid_if"})
            for key in ("task", "result", "evidence", "counter", "risk", "invalid_if"):
                self.assertRegex(row[key], "[가-힣]")
            self.assertTrue(row["metrics"])
            for key, value in row["metrics"].items():
                self.assertRegex(key, "[가-힣]")
                self.assertIn(type(value), (str, float, int))
        for ballot in source["analysis"]["agents"]:
            self.assertEqual(rows[ballot["agent"]]["decision"], ballot["decision"])
        self.assertEqual(rows["COMMANDER"]["decision"], source["verdict"])
        self.assertIs(rows["APEX"]["metrics"]["거부권"] == "발동",
                      source["analysis"]["commander"]["risk_veto"])
        self.assertEqual(json.loads(json.dumps(rows, allow_nan=False)), rows)
        self.assertEqual(market, original)
        return rows

    def test_historical_market_with_separate_advisory_review(self):
        bars = candles(240)
        bars[-1]["volume"] = 2000.
        with patch("socket.socket", side_effect=AssertionError("network requested")):
            market = market_view(bars)
            plain = self.assert_equivalent(market)
            self.assertEqual(plain["COMMANDER"]["decision"], "LONG")
            market["models"] = forced_panel("SHORT", "SHORT", "SHORT").discuss(
                bars[-LOOKBACK:], "LONG", False)
            market["model_check"] = {"status": "VERIFIED", "used_for_book": False}
            self.assertEqual(market["models"]["decision"], "WAIT")
            self.assertEqual(self.assert_equivalent(market), plain)

    def test_one_desk_cannot_read_prior_meeting_or_invoke_other_agents(self):
        bars = candles()
        expected = desk.run(snapshot(bars), "ALL")
        minimal = {"bars": bars, "close_ms": bars[-1]["timestamp_ms"] + INTERVAL_MS}
        with patch.object(desk, "meeting", side_effect=AssertionError("unexpected meeting")):
            for name in desk.AGENTS:
                with patch.dict(desk._ANALYSTS, {name: desk._ANALYSTS[name]}, clear=True):
                    self.assertEqual(desk.run(minimal, name), expected[name])
        with self.assertRaisesRegex(ValueError, "UNKNOWN_DESK"):
            desk.run(minimal, "SHIELD")

    def test_thresholds_use_raw_data_and_exclude_current_bar_from_baselines(self):
        for volume, close, flow, pulse in ((1299.9999, 100.299999, "WAIT", "WAIT"),
                                          (1300., 100.300001, "LONG", "LONG"),
                                          (1300., 99.699999, "SHORT", "SHORT"),
                                          (2000., 100., "WAIT", "WAIT")):
            with self.subTest(volume=volume, close=close):
                bars = flat()
                bars[-1].update(close=close, high=200., low=50., volume=volume)
                rows = self.assert_equivalent(snapshot(bars))
                self.assertEqual(rows["ORBIT"]["decision"], flow)
                self.assertEqual(rows["PULSE"]["decision"], pulse)
                self.assertEqual(rows["ECHO"]["metrics"]["직전 20봉 고점"], 100.)
                self.assertEqual(rows["ORBIT"]["metrics"]["직전 20봉 평균 거래량"], 1000.)
                self.assertEqual(rows["QUANT"]["metrics"]["표본 수"], 54)
                self.assertEqual(rows["QUANT"]["status"], "ABSTAIN")

    def test_review_blocks_price_only_consensus_and_apex_veto(self):
        price_only = market_view(candles(200))
        self.assertEqual(price_only["meeting"]["analysis"]["commander"]["decision"], "LONG")
        self.assertEqual(self.assert_equivalent(price_only)["COMMANDER"]["decision"], "WAIT")
        for offset, decision in ((-1e-8, "LONG"), (1e-8, "WAIT")):
            bars = flat()
            close = 100 * (1 + .02 * sqrt(20) + offset)
            bars[-1].update(close=close, high=close, volume=2000.)
            market = snapshot(bars)
            self.assertEqual(market["meeting"]["analysis"]["metrics"]["realized_volatility"], .02)
            rows = self.assert_equivalent(market)
            self.assertEqual(rows["COMMANDER"]["decision"], decision)

    def test_opposed_observations_are_visible_and_do_not_create_consensus(self):
        bars = candles()
        bars[-1]["open"] = bars[-1]["high"]
        rows = self.assert_equivalent(snapshot(bars))
        self.assertEqual(rows["ATLAS"]["decision"], "LONG")
        self.assertEqual(rows["ORBIT"]["decision"], "SHORT")
        self.assertEqual(rows["COMMANDER"]["decision"], "WAIT")
        response = next(t for t in desk.discussion(rows)
                        if t["agent"] == "ORBIT" and t["target"] == "ATLAS")
        self.assertIn("상승", response["text"])
        self.assertIn("하락", response["text"])

    def test_missing_data_and_calculation_failure_do_not_fabricate_votes(self):
        limited = {"bars": candles(54), "close_ms": candles()[-1]["timestamp_ms"]}
        rows = desk.run(limited, "ALL")
        self.assertTrue(all(r["status"] == "INSUFFICIENT" and r["decision"] == "WAIT" for r in rows.values()))
        self.assertTrue(all(line["target"] is None for line in desk.discussion(rows)))
        bars = candles()
        for b in bars[:-1]:
            b["volume"] = 0.
        rows = self.assert_equivalent(snapshot(bars))
        self.assertEqual(rows["ORBIT"]["status"], "INSUFFICIENT")
        self.assertNotIn("거래량 배수", rows["ORBIT"]["metrics"])
        self.assertEqual(rows["COMMANDER"]["decision"], "WAIT")
        market = snapshot(candles())
        with patch.dict(desk._ANALYSTS, {"APEX": lambda _: 1 / 0}):
            failed = desk.run(market, "ALL")
        self.assertEqual(failed["APEX"]["status"], "ERROR")
        self.assertEqual(failed["COMMANDER"]["status"], "ERROR")
        self.assertEqual(failed["COMMANDER"]["decision"], "WAIT")
        self.assertEqual(failed["ATLAS"]["decision"], "LONG")

    def test_rejects_tampered_opinions_wrong_slot_and_future_data(self):
        original = snapshot(candles())
        for change in (
            lambda m: m["meeting"]["analysis"]["agents"][0].update(decision="WAIT"),
            lambda m: m["meeting"]["analysis"].update(orders_enabled=True),
            lambda m: m["meeting"].update(verdict="WAIT"),
        ):
            bad = deepcopy(original)
            change(bad)
            with self.assertRaises(ValueError):
                desk.inspect_market(bad)
            self.assertEqual(desk.run(bad, "ALL"), desk.inspect_market(original))
        for change in (
            lambda m: m.update(close_ms=m["close_ms"] - INTERVAL_MS),
            lambda m: m["bars"][-1].update(timestamp_ms=m["bars"][-2]["timestamp_ms"]),
            lambda m: m["bars"][-1].update(volume=float("nan")),
            lambda m: m["bars"][-1].update(high=1.),
        ):
            bad = deepcopy(original)
            change(bad)
            with self.assertRaises(ValueError):
                desk.run(bad, "ATLAS")
        now = int(datetime.now(timezone.utc).timestamp() * 1000)
        first = (now // INTERVAL_MS + 1) * INTERVAL_MS
        for i, bar in enumerate(original["bars"]):
            bar["timestamp_ms"] = first + i * INTERVAL_MS
        original["close_ms"] = first + LOOKBACK * INTERVAL_MS
        with self.assertRaisesRegex(ValueError, "UNFINISHED_CANDLE"):
            desk.run(original, "ALL")

    def test_discussion_targets_and_counterarguments_follow_actual_input(self):
        bars = candles()
        first = desk.run(snapshot(bars), "ALL")
        bars[-1]["volume"] = 1234.
        second = desk.run(snapshot(bars), "ALL")
        for rows in (first, second):
            lines = desk.discussion(rows)
            self.assertEqual([line["agent"] for line in lines if line["target"] is None], list(desk.NAMES))
            self.assertEqual(lines[-1]["agent"], "COMMANDER")
            self.assertIn(rows["COMMANDER"]["result"], lines[-1]["text"])
            for question, reply in zip(lines[6:-1:2], lines[7:-1:2], strict=True):
                self.assertEqual(question["target"], reply["agent"])
                self.assertEqual(reply["target"], question["agent"])
                self.assertIn(rows[reply["agent"]]["evidence"], reply["text"])
                self.assertIn(rows[reply["agent"]]["counter"], reply["text"])
        self.assertNotEqual(desk.discussion(first)[7], desk.discussion(second)[7])
        self.assertIn("1234", desk.discussion(second)[7]["text"])
        with self.assertRaisesRegex(ValueError, "INVALID_DESK_ROSTER"):
            desk.discussion(dict(first, ORBIT=first["ATLAS"]))
