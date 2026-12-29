"""Isolated, deterministic checks of the V26 opportunity and filter diagnostic."""
from dataclasses import replace
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

from agents import paper_room_filter_study as study

if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


class FilterStudyTests(TestCase):
    def test_common_entry_and_exit_with_independent_fee_accounting(self):
        rows = candles(63)
        case, = study._period(rows, 54, 63)
        self.assertEqual(case["signal_ms"], rows[54]["timestamp_ms"] + 300000)
        self.assertEqual(case["start_ms"], rows[56]["timestamp_ms"])
        self.assertEqual(case["end_ms"], rows[62]["timestamp_ms"])
        self.assertEqual(case["end_ms"] - case["start_ms"], 6 * 300000)
        self.assertTrue(case["selected"])
        qty = Decimal("1000") / Decimal("106.48")
        self.assertAlmostEqual(case["quantity"], float(qty))
        buy, sell = qty * Decimal("106.68"), qty * Decimal("107.40")
        for name, factor in (("base", 1), ("double_cost", 2)):
            impact = Decimal(".0004") * factor
            cost = (buy + sell) * impact
            fees = (buy * (1+impact) + sell * (1-impact)) * Decimal(".00055") * factor
            quote = case[name]
            self.assertEqual(quote["reasons"], [])
            self.assertAlmostEqual(quote["gross_usdt"], float(sell-buy))
            self.assertAlmostEqual(quote["fees_usdt"], float(fees))
            self.assertAlmostEqual(quote["spread_usdt"], float(cost / 4))
            self.assertAlmostEqual(quote["slippage_usdt"], float(cost * 3 / 4))
            self.assertAlmostEqual(quote["cost_usdt"], float(fees+cost))
            self.assertAlmostEqual(quote["net_usdt"], float(sell-buy-fees-cost))

    def test_signal_never_reads_future_prices_or_execution_volumes(self):
        rows = candles(63)
        before, = study._period(rows, 54, 63)
        for i in (55, 56, 61, 62):
            rows[i].update(volume=0., high=400., close=300.)
        self.assertEqual(study._period(rows, 54, 63), [before])
        rows[62]["open"] = 201.
        after, = study._period(rows, 54, 63)
        for key in ("signal_ms", "filters", "selected", "quantity", "entry_open", "reference_price"):
            self.assertEqual(after[key], before[key])
        self.assertNotEqual(after["base"], before["base"])
        rows[60]["volume"] = 0.
        denied, = study._period(rows, 54, 63)
        self.assertEqual(denied["exit_volume"], 0.)
        self.assertEqual(denied["base"]["reasons"], ["EXIT_CAPACITY_REJECTED"])
        self.assertIsNone(denied["base"]["net_usdt"])
        for row in rows[:55]:
            row["volume"] *= .01
        both, = study._period(rows, 54, 63)
        self.assertEqual(both["entry_volume"], 20.)
        self.assertEqual(both["double_cost"]["reasons"],
                         ["ENTRY_CAPACITY_REJECTED", "EXIT_CAPACITY_REJECTED"])

    def test_filtered_skip_reserves_same_non_overlapping_window(self):
        rows = candles(71)
        # First V26 LONG remains eligible, but the signal did not break the last 20 highs.
        rows[34]["high"] = 110.
        rows[55]["volume"] = rows[62]["volume"] = 2000.
        self.assertTrue(all(study._filters(rows[1:56]).values()))
        first, second = study._period(rows, 54, 71)
        self.assertEqual(first["filters"], dict(chart_long=False, hunter_positive=True, orbit_long=True))
        self.assertFalse(first["selected"])
        self.assertTrue(second["selected"])
        self.assertEqual(second["signal_ms"], first["end_ms"] + 300000)
        self.assertEqual(study._period(rows, 54, 70), [first])
        self.assertEqual(study._period(rows, 54, 62), [])
        result = study._compare([first, second], "base", 1, [])
        self.assertEqual(result["paired_windows"], 2)
        self.assertEqual(result["filtered"]["skipped"], 1)
        self.assertAlmostEqual(result["delta_net_usdt"], -first["base"]["net_usdt"])
        self.assertAlmostEqual(result["delta_per_opportunity_usdt"], result["delta_net_usdt"] / 2)

    def test_hunter_and_v26_are_required(self):
        rows = candles()
        rows[-1]["volume"] = 1000.
        self.assertIsNone(study._filters(rows))
        rows[-1]["volume"] = 2000.
        for i in range(50, 55):
            close = rows[49]["close"] + .04 * (i-49)
            rows[i].update(open=close-.02, close=close, high=close+.02, low=close-.04)
        self.assertEqual(study._filters(rows), dict(chart_long=True, hunter_positive=False, orbit_long=True))

    def test_partials_and_cost_cap_cannot_create_realized_profit(self):
        case, = study._period(candles(63), 54, 63)
        # Price gap uses up the entire cap before trading costs.
        gap = dict(case, entry_open=2000. / case["quantity"])
        self.assertEqual(study._quote(gap, "base"), dict(reasons=["EXPOSURE_REJECTED"], net_usdt=None))
        simulate = study.simulate_fill

        def partial(**kwargs):
            return replace(simulate(**kwargs), quantity=kwargs["quantity"] / 2)

        with patch.object(study, "simulate_fill", side_effect=partial), \
             patch.object(study, "OfflineTradeSession", side_effect=AssertionError):
            self.assertEqual(study._quote(case, "base"),
                             dict(reasons=["ENTRY_PARTIAL_REJECTED", "EXIT_PARTIAL_REJECTED"], net_usdt=None))
        with self.assertRaisesRegex(ValueError, "INVALID_FILTER_QUANTITY"):
            study._quote(dict(case, quantity=1e-15), "base")
        with self.assertRaisesRegex(ValueError, "INVALID_FILTER_SCENARIO"):
            study._quote(case, "free")

    def test_unpriced_skip_blocks_relative_comparison_and_retains_failures(self):
        rows = candles(63)
        rows[34]["high"] = 110.
        rows[60]["volume"] = 0.
        cases = study._period(rows, 54, 63)
        failures = []
        result = study._compare(cases, "base", 1, failures)
        self.assertEqual(result["rules"]["rejected"], 1)
        self.assertEqual(result["rules"]["rejection_reasons"], {"EXIT_CAPACITY_REJECTED": 1})
        self.assertEqual(result["filtered"]["rejected"], 0)
        self.assertEqual(result["paired_windows"], 0)
        self.assertIsNone(result["delta_net_usdt"])
        self.assertIsNone(result["delta_per_opportunity_usdt"])
        self.assertIsNone(result["rules"]["mean_net_usdt"])
        self.assertIsNone(result["rules"]["closed_curve_max_drawdown_usdt"])
        self.assertEqual(failures[0]["reasons"], ["EXIT_CAPACITY_REJECTED", "LOW_SAMPLE", "NONPOSITIVE_RESULT"])
        self.assertIn("NO_COMPLETE_COMPARISON", failures[1]["reasons"])

    def test_sample_gates_and_ordered_fixed_budget_drawdown(self):
        # Small bookkeeping fixtures isolate thresholds from signal generation.
        def sample(net, selected=True):
            return dict(selected=selected,
                        base=dict(reasons=[], net_usdt=net, gross_usdt=net+2., fees_usdt=1.,
                                  spread_usdt=.25, slippage_usdt=.75, cost_usdt=2.))

        figures = study._summary([sample(n)["base"] for n in (2., -1., -3., 5., -1.)], 5)
        self.assertEqual(figures["closed_curve_max_drawdown_usdt"], 4.)
        self.assertEqual(figures["net_usdt"], 2.)
        self.assertEqual(figures["mean_net_usdt"], .4)
        self.assertEqual(figures["worst_loss_usdt"], -3.)
        self.assertEqual(figures["loss_sum_usdt"], -5.)
        self.assertEqual(figures["wins_erased_by_costs"], 2)
        self.assertEqual((figures["wins"], figures["losses"], figures["flat"]), (2, 3, 0))
        for fold, minimum, reason in ((1, 30, "LOW_SAMPLE"), (None, 100, "LOW_TOTAL_SAMPLE")):
            failures = []
            cases = [sample(1.)] * minimum + [sample(-1., False)]
            study._compare(cases, "base", fold, failures)
            self.assertEqual(failures, [])
            study._compare(cases[1:], "base", fold, failures)
            self.assertEqual(failures, [dict(fold=fold, scenario="base", arm="filtered", reasons=[reason])])
            study._compare(cases[:-1], "base", fold, failures)
            self.assertEqual(failures[-1]["reasons"], ["NO_INCREMENTAL_RETURN"])

    def test_8064_bars_warmup_and_three_complete_periods_only(self):
        rows = candles(8064)
        for start in (2016, 4032, 6048):
            rows[start]["volume"] = rows[start+2016-8]["volume"] = 2000.
        original = [dict(row) for row in rows]
        with patch("socket.socket", side_effect=AssertionError):
            result = study.study(rows)
        self.assertEqual(rows, original)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertEqual(result["screen"], "BLOCKED")
        self.assertEqual(len(result["failures"]), 16)
        self.assertEqual(len(result["folds"]), 3)
        for index, fold in enumerate(result["folds"], 1):
            self.assertEqual(fold["index"], index)
            case, = fold["cases"]
            self.assertEqual(case["signal_ms"], rows[2016*index]["timestamp_ms"] + 300000)
            self.assertEqual(fold["test_last_ms"], rows[2016*(index+1)-1]["timestamp_ms"])
        for scenario in ("base", "double_cost"):
            self.assertEqual(result["totals"][scenario]["rules"]["closed_trades"], 3)
            self.assertEqual(result["totals"][scenario]["filtered"]["closed_trades"], 0)
        for flag in ("validated_edge", "independent_oos_verified", "orders_enabled", "used_for_book",
                     "strategy_approved", "live_trading_approved", "weights_changed"):
            self.assertFalse(result[flag])

    def test_bad_history_is_rejected_before_comparison(self):
        rows = candles(8064)
        with patch.object(study, "_period", side_effect=AssertionError):
            for invalid in (rows[:-1], rows+[rows[-1]]):
                with self.assertRaisesRegex(ValueError, "INVALID_FILTER_LENGTH"):
                    study.study(invalid)
            with self.assertRaisesRegex(ValueError, "NONCONTIGUOUS_OR_DUPLICATE_CANDLES"):
                study.study(rows[:-1]+[rows[-2]])
            with self.assertRaisesRegex(ValueError, "NONFINITE_CANDLE"):
                study.study(rows[:-1]+[dict(rows[-1], high=float("nan"))])
