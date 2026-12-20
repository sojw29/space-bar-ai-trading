import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, replay
from agents.paper_room_research import evaluate


def candles(count=55):
    bars = []
    for i in range(count):
        close = 100 + i * .12
        bars.append(dict(timestamp_ms=1_700_000_100_000+i*INTERVAL_MS,
                         open=close-.04, high=close+.05, low=close-.05,
                         close=close, volume=2000. if i == 54 else 1000.))
    return bars


class RoomTests(unittest.TestCase):
    def test_complete_consensus_stays_pending_without_next_bar(self):
        last = replay(candles())["latest"]
        self.assertEqual(last["meeting"]["verdict"], "LONG")
        self.assertEqual(last["next_intent"]["side"], "BUY")
        self.assertIsNone(last["execution"])
        self.assertEqual(last["quantity"], 0)

    def test_price_only_majority_fails_review(self):
        rows = candles()
        rows[-1]["volume"] = 1000.
        last = replay(rows)["latest"]
        self.assertEqual(last["meeting"]["analysis"]["commander"]["decision"], "LONG")
        self.assertEqual(last["meeting"]["review"], "VOLUME_UNCONFIRMED")
        self.assertIsNone(last["next_intent"])

    def test_prefix_and_fill_do_not_see_future_prices_or_volume(self):
        short = replay(candles(56), trace=True)
        rows = candles(70)
        rows[55].update(high=140., close=130., volume=0)
        long = replay(rows, trace=True)
        self.assertEqual(short["timeline"][0], long["timeline"][0])
        self.assertEqual(short["executions"][0], long["executions"][0])
        fill = short["executions"][0]
        self.assertEqual(fill["timestamp_ms"], rows[55]["timestamp_ms"])
        self.assertEqual(fill["fill"]["reference_price"], rows[55]["open"])
        self.assertGreater(fill["fill"]["fill_price"], rows[55]["open"])
        self.assertEqual(fill["intent"]["decided_at_ms"], fill["timestamp_ms"])

    def test_costs_and_mark_reconcile(self):
        result = replay(candles(68))
        buy, sell = [e["fill"] for e in result["executions"]]
        net = sell["notional"] - buy["notional"] - buy["fee"] - sell["fee"]
        self.assertEqual(result["summary"]["closed_trades"], 1)
        self.assertAlmostEqual(result["summary"]["realized_pnl"], net)
        self.assertAlmostEqual(result["summary"]["marked_equity"], INITIAL_EQUITY + net)
        self.assertLess(replay(candles(68), stress=True)["summary"]["realized_pnl"], net)
        self.assertEqual(result["latest"]["reason"], "COOLDOWN")

    def test_open_gap_cannot_breach_exposure_cap(self):
        rows = candles(56)
        rows[-1].update(open=300., high=300.)
        result = replay(rows)
        self.assertEqual(result["executions"][0]["status"], "EXPOSURE_REJECTED")
        self.assertEqual(result["summary"]["open_quantity"], 0)

    def test_blocked_exit_stays_pending_after_recovery(self):
        rows = candles(58)
        rows[55].update(low=80., close=80., volume=0)
        result = replay(rows, trace=True)
        self.assertEqual(result["timeline"][1]["guard"], "DAILY_STOP")
        self.assertEqual(result["executions"][1]["status"], "CAPACITY_REJECTED")
        self.assertEqual(result["executions"][2]["intent"]["reason"], "DAILY_STOP")
        self.assertEqual(result["summary"]["closed_trades"], 1)
        self.assertEqual(result["latest"]["guard"], "DAILY_STOP")

    def test_portfolio_halt_survives_midnight(self):
        rows = candles(60)
        midnight = 1_700_006_400_000
        for i, row in enumerate(rows):
            row["timestamp_ms"] = midnight + (i-56)*INTERVAL_MS
        rows[55].update(low=11., close=11.)
        result = replay(rows, trace=True)
        self.assertTrue(result["summary"]["halted"])
        self.assertEqual(result["latest"]["guard"], "DRAWDOWN_HALT")
        self.assertEqual(result["latest"]["quantity"], 0)

    def test_reject_invalid_input_before_analysis(self):
        for value in [float("nan"), True, -1]:
            rows = candles(60)
            rows[-1]["volume"] = value
            with patch("agents.paper_room.analyze") as analyze, self.assertRaises(ValueError):
                replay(rows)
            analyze.assert_not_called()
        with self.assertRaises(ValueError):
            replay(candles(54))

    def test_folds_disjoint_and_later_prices_cannot_affect_earlier_results(self):
        rows = candles(300)
        report = evaluate(rows)
        first, second, last = report["folds"]
        self.assertEqual(first["end_ms"]+INTERVAL_MS, second["start_ms"])
        self.assertEqual(second["end_ms"]+INTERVAL_MS, last["start_ms"])
        self.assertEqual(sum(f["bars"] for f in report["folds"]), len(rows)-54)
        changed = deepcopy(rows)
        changed[-1]["volume"] = 0
        newer = evaluate(changed)
        self.assertEqual(report["folds"][:2], newer["folds"][:2])
        self.assertNotEqual(report["input_sha256"], newer["input_sha256"])
        self.assertEqual(report["screen"], "BLOCKED")
        self.assertIn("LOW_SAMPLE", report["failures"][0]["reasons"])

    def test_no_network_model_or_order_approval(self):
        with patch("socket.socket", side_effect=AssertionError("unexpected socket")):
            report = evaluate(candles(300))
        for record in (report, report["continuous"]):
            self.assertIs(record["orders_enabled"], False)
            self.assertIs(record["model_inference_performed"], False)
            self.assertIs(record["live_trading_approved"], False)
            self.assertIs(record["validated_edge"], False)
        self.assertEqual(json.loads(json.dumps(report, allow_nan=False)), report)
