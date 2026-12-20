import unittest
from copy import deepcopy

from agents.paper_room import replay
from agents.paper_room_attribution import attribute, diagnostics, passive_comparison, signal_regimes
from agents.paper_room_research import evaluate
from test_paper_room import candles


class PaperAttributionTests(unittest.TestCase):
    def test_signal_label_precedes_fill_even_when_fill_bar_changes_regime(self):
        rows = candles(90)
        before = signal_regimes(rows)
        rows[55].update(high=140., close=130.)
        after = signal_regimes(rows)
        signal = rows[54]["timestamp_ms"]
        self.assertEqual(before[signal], after[signal])
        self.assertEqual(after[signal], "UPTREND")
        self.assertEqual(after[rows[55]["timestamp_ms"]], "HIGH_VOLATILITY")
        report = attribute(replay(rows), after)
        self.assertEqual(report["by_entry_signal"]["UPTREND"], report["closed"])
        self.assertEqual(report["closed"]["closed_trades"], 1)

    def test_both_legs_reconciled_under_stress_and_net_win_erased(self):
        rows = candles(90)
        rows[67]["open"] = rows[55]["open"] + .10
        rows[67]["low"] = rows[55]["open"]
        for stress in (False, True):
            result = replay(rows, stress=stress)
            entry, exit_fill = [e["fill"] for e in result["executions"]]
            closed = attribute(result, signal_regimes(rows))["closed"]
            self.assertAlmostEqual(closed["gross_pnl"], entry["quantity"] * .10)
            for key in ("spread_cost", "slippage_cost"):
                self.assertAlmostEqual(closed[key], entry[key] + exit_fill[key])
            self.assertAlmostEqual(closed["fees"], result["summary"]["total_fees"])
            self.assertLess(closed["net_pnl"], 0.)
            self.assertEqual(closed["wins_erased_by_costs"], 1)
            self.assertEqual(closed["net_wins"], 0)

    def test_pending_exit_defers_costs_until_first_successful_retry(self):
        rows = candles(90)
        rows[55].update(low=80., close=80., volume=0)
        regimes = signal_regimes(rows)
        pending = replay(rows[:57])
        partial = diagnostics(rows[:57], pending, regimes)
        self.assertEqual(partial["closed"]["closed_trades"], 0)
        self.assertGreater(partial["deferred_entry_fee"], 0.)
        self.assertEqual(partial["deferred_entry_fee"], pending["summary"]["total_fees"])
        self.assertEqual(partial["passive"]["status"], "SELL_CAPACITY_REJECTED")
        settled = attribute(replay(rows), regimes)
        self.assertEqual(settled["closed"]["closed_trades"], 1)
        self.assertEqual(settled["deferred_entry_fee"], 0.)

    def test_inconsistent_ledger_and_unmatched_fills_are_rejected(self):
        rows = candles(90)
        result = replay(rows)
        regimes = signal_regimes(rows)
        for key in ("realized_pnl", "closed_trades", "total_fees", "open_quantity"):
            changed = deepcopy(result)
            changed["summary"][key] += 1
            with self.assertRaisesRegex(ValueError, "ATTRIBUTION_MISMATCH"):
                attribute(changed, regimes)
        result["executions"].pop(0)
        with self.assertRaisesRegex(ValueError, "INVALID_ROUND_TRIP"):
            attribute(result, regimes)

    def test_passive_uses_first_and_last_tradable_opens_and_both_costs(self):
        rows = candles(68)  # the rule exit coincides with the scheduled reference exit
        for stress in (False, True):
            result = replay(rows, stress=stress)
            comparison = passive_comparison(rows, result)
            self.assertEqual(comparison["buy_ms"], rows[55]["timestamp_ms"])
            self.assertEqual(comparison["sell_ms"], rows[-1]["timestamp_ms"])
            self.assertAlmostEqual(comparison["excess_pct_points"], 0)
            self.assertAlmostEqual(comparison["passive_return_pct"], result["summary"]["return_pct"])

    def test_no_comparison_when_open_or_reference_cannot_fill(self):
        rows = candles(60)
        for expected in ("OPEN_ACTIVE_BOOK", "EXPOSURE_REJECTED", "BUY_CAPACITY_REJECTED"):
            if expected == "EXPOSURE_REJECTED":
                rows[55].update(open=300., high=300.)
            if expected == "BUY_CAPACITY_REJECTED":
                rows[54]["volume"] = 0.
            reference = passive_comparison(rows, replay(rows))
            self.assertEqual(reference["status"], expected)
            self.assertIsNone(reference["excess_pct_points"])

    def test_each_scenario_is_reconciled_separately(self):
        rows = candles(300)
        for index in range(54, len(rows), 22):
            rows[index]["volume"] = 3000.
        report = evaluate(rows)
        for fold in report["folds"]:
            for scenario in ("base", "double_cost"):
                closed = fold[scenario + "_diagnostics"]["closed"]
                self.assertAlmostEqual(closed["net_pnl"], fold[scenario]["realized_pnl"])
                self.assertEqual(closed["closed_trades"], fold[scenario]["closed_trades"])
