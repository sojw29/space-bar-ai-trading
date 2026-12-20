"""Synthetic delayed trades, forecast cutoffs and separate prediction/return screens."""
import json
from math import fsum
import unittest
from unittest.mock import patch

from agents import paper_room_net_outcomes as study
from agents.paper_room_delayed import historical

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


def rising(n):
    rows = history(n)
    for i,bar in enumerate(rows):
        p = 100*1.0006**i
        bar.update(open=p*.9998,high=p*1.0001,low=p*.9997,close=p,volume=5000. if i%3==0 else 2000.)
    return rows


class NetOutcomesTests(unittest.TestCase):
    def test_isolated_entry_uses_two_delayed_fills_and_both_costs(self):
        rows = rising(70)
        steps = study.replay(rows,trace=True)["timeline"]
        result = study._probe(rows,steps)
        self.assertEqual(result["exit_reason"],"TIME_LIMIT")
        self.assertEqual(result["exit_ms"],rows[69]["timestamp_ms"])
        quantity = 1000/rows[54]["close"]
        debit = rows[56]["open"]*(1+8/10000)*(1+11/10000)
        proceeds = rows[69]["open"]*(1-8/10000)*(1-11/10000)
        self.assertAlmostEqual(result["net_usdt"],quantity*(proceeds-debit),delta=1e-9)
        with self.assertRaisesRegex(ValueError,"INVALID_ENTRY_PROBE"):
            study._probe(rows[:-1],steps[:-1])

    def test_early_exit_uses_trigger_close_and_later_open(self):
        for move,reason in ((.96,"STOP"),(1.03,"TAKE")):
            rows = rising(70)
            opening = rows[56]["open"]
            price = opening*move
            rows[56].update(close=price,low=min(opening,price),high=max(opening,price))
            steps = study.replay(rows,trace=True)["timeline"]
            trade = study._probe(rows,steps)
            self.assertEqual((trade["exit_reason"],trade["exit_ms"]),(reason,rows[58]["timestamp_ms"]))
            # A take trigger alone does not guarantee profit at the delayed exit.
            self.assertLess(trade["net_usdt"],0)

    def test_estimators_ties_shrinkage_and_missing_evidence(self):
        samples = [({"ATLAS":float(i%2),"ORBIT":(0.,0.),"ECHO":(i%2,0)},float(i%2)*2-1)
                   for i in range(30)]
        x = {"ATLAS":3.,"ORBIT":(0.,0.),"ECHO":(0,0)}
        result = study._estimate(samples,x)
        self.assertAlmostEqual(result["ATLAS"],30/36)
        self.assertEqual(result["ORBIT"],0.)
        self.assertAlmostEqual(result["ECHO"],-15/21)
        self.assertEqual(result,study._estimate(samples[::-1],x))
        self.assertIsNone(study._estimate(samples[:-1],x))
        self.assertIsNone(study._estimate(samples,None))
        self.assertEqual(study._discussion(None)["decision"],"WAIT")
        self.assertEqual(study._discussion(result)["decision"],"WAIT")
        self.assertEqual(study._discussion(dict(result,ORBIT=.5))["decision"],"LONG")
        for bad in ({"ATLAS":1.},dict(result,ECHO=float("nan"))):
            with self.assertRaisesRegex(ValueError,"INCOMPLETE_NET_PANEL"):
                study._discussion(bad)

    def test_daily_boundary_and_future_exit_do_not_enter_prediction(self):
        rows = rising(2310)
        def forecast(data):
            return study._forecast(data,study.replay(data,trace=True)["timeline"])
        fits,predictions = forecast(rows)
        self.assertEqual([f["cutoff_ms"] for f in fits],[rows[i]["timestamp_ms"] for i in (2015,2303)])
        self.assertEqual(predictions[2304]["cutoff_ms"],rows[2303]["timestamp_ms"])
        self.assertEqual(fits[0]["samples"],len(range(54,2016-15,3)))
        # Change the next candle, including a price used in a prior signal's target.
        rows[2017]["high"] *= 1.1
        rows[2017]["close"] = rows[2017]["high"]
        changed,later = forecast(rows)
        self.assertEqual(fits[0],changed[0])
        self.assertEqual(predictions[2016],later[2016])
        self.assertNotEqual(fits[1]["training_sha256"],changed[1]["training_sha256"])

    def test_disjoint_score_and_rule_controls_reproduce_without_network(self):
        rows = rising(2600)
        with patch("socket.socket",side_effect=AssertionError("network")):
            report = study.evaluate(rows)
        baseline = historical(rows)["delayed"]
        for name,scenario in report["delayed"]["scenarios"].items():
            self.assertEqual(scenario["rules"],baseline["scenarios"][name]["rules"])
            self.assertGreater(scenario["reviewed"]["summary"]["realized_pnl"],0)
            self.assertIn("NO_INCREMENTAL_RETURN",scenario["reviewed"]["failures"])
        scores = report["scores"]
        self.assertEqual((scores["proposals"],scores["pending"]),(195,5))
        distinct = [c for c in scores["cases"] if c["disjoint"] and c["outcome"]]
        self.assertEqual(len(distinct),32)
        for earlier,later in zip(distinct,distinct[1:]):
            self.assertGreater(later["signal_ms"]-earlier["signal_ms"],15*300000)
        for name,value in scores["disjoint"]["mse"].items():
            actual = fsum((c["estimates_usdt"][name]-c["outcome"]["net_usdt"])**2 for c in distinct)
            self.assertAlmostEqual(value,actual/len(distinct),delta=1e-15)
        self.assertEqual(report["screen"],"BLOCKED")
        self.assertIn("DISJOINT_NO_GAIN",report["failures"])
        self.assertIn("DELAYED_EXECUTION_BLOCKED",report["failures"])
        self.assertTrue(report["paper_only"])
        for name in ("orders_enabled","live_trading_approved","observed_forecasts","validated_edge",
                     "independent_oos_verified","strategy_approved"):
            self.assertFalse(report[name])
        json.dumps(report,allow_nan=False)

    def test_unfillable_examples_insufficient_history_and_missing_bars(self):
        rows = history(2510)
        result = study.evaluate(rows)
        self.assertTrue(result["fits"][0]["excluded"])
        self.assertIn("INCOMPLETE_TRAINING",result["failures"])
        self.assertIn("INCOMPLETE_FORECASTS",result["failures"])
        self.assertGreater(result["scores"]["unsettled_or_rejected"],0)
        self.assertTrue(all(c["decision"]=="WAIT" for c in result["scores"]["cases"]))
        self.assertIsNone(result["scores"]["all"])
        self.assertEqual(result["screen"],"BLOCKED")
        with self.assertRaisesRegex(ValueError,"INVALID_HISTORY_LENGTH"):
            study.evaluate(rows[:2016])
        with self.assertRaisesRegex(ValueError,"NONCONTIGUOUS"):
            study.evaluate(rows[:150]+rows[151:])
