from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_cost_forecast import (
    TARGETS, _day_sensitivity, _indices, _scores, evaluate, fit, forecast, outcome,
)
if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


class CostForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = history(2880)
        # At this fixture's ~100 USDT price, a 1% share of 800 units
        # cannot fill the 1,000 USDT probe. Vary volume independently
        # of the seven-bar spacing used by the forecast samples.
        for i,row in enumerate(cls.rows):
            row["volume"] = 1600.+100*(i%11)
        cls.models, cls.prior, _ = fit(cls.rows[:TRAIN_BARS])
        cls.window = cls.rows[TRAIN_BARS-54:TRAIN_BARS+1]

    def test_actual_round_trip_cost_boundary_and_strict_net_profit(self):
        rows = [dict(open=100.,close=100.,volume=2000.) for _ in range(8)]
        for change, expected in ((-.1,(0,0,0)),(0,(0,0,0)),(.19,(1,0,0)),
                                 (.2,(1,1,0)),(.38,(1,1,0)),(.4,(1,1,1))):
            rows[-1]["open"] = 100.+change
            label, reason = outcome(rows,0)
            self.assertIsNone(reason)
            self.assertEqual(tuple(label[k] for k in TARGETS),expected)
        with self.assertRaisesRegex(ValueError,"UNFINISHED_OUTCOME"):
            outcome(rows[:-1],0)

    def test_volume_of_fill_bar_cannot_decide_its_own_capacity(self):
        rows = deepcopy(self.rows[:8])
        original = outcome(rows,0)
        rows[1]["volume"] = rows[7]["volume"] = 0.
        self.assertEqual(outcome(rows,0),original)
        rows[6]["volume"] = 0.
        self.assertEqual(outcome(rows,0),(None,"SELL_CAPACITY_REJECTED"))
        rows[0]["volume"] = 0.
        self.assertEqual(outcome(rows,0),(None,"BUY_CAPACITY_REJECTED"))
        rows[0]["volume"] = rows[6]["volume"] = 2000.
        rows[1]["open"] = 300.
        self.assertEqual(outcome(rows,0),(None,"EXPOSURE_REJECTED"))

    def test_only_known_returns_enter_training_and_future_cannot_change_forecast(self):
        indices = _indices(54,TRAIN_BARS)
        self.assertLess(indices[-1]+7,TRAIN_BARS)
        self.assertTrue(all(b-a==7 for a,b in zip(indices,indices[1:])))
        with self.assertRaisesRegex(ValueError,"INVALID_FORECAST_WINDOW"):
            forecast(self.models,self.rows[TRAIN_BARS-55:TRAIN_BARS])
        altered = deepcopy(self.rows)
        altered[TRAIN_BARS+1]["open"] = altered[TRAIN_BARS+1]["low"]
        altered[TRAIN_BARS+7]["volume"] = 0
        self.assertEqual(forecast(self.models,self.window),
                         forecast(self.models,altered[TRAIN_BARS-54:TRAIN_BARS+1]))

    def test_valid_nested_probabilities_and_missing_feature_blocks_pool(self):
        result = forecast(self.models,self.window)
        self.assertIsNotNone(result["equal_weight"])
        self.assertFalse(result["used_for_book"])
        for p in [result["equal_weight"]]+[r["probabilities"] for r in result["agents"].values()]:
            self.assertTrue(1>=p["up"]>=p["net_positive"]>=p["double_cost_positive"]>=0)
        window = deepcopy(self.window)
        window[-1]["volume"] = 0.
        missing = forecast(self.models,window)
        self.assertIsNone(missing["equal_weight"])
        self.assertEqual(missing["agents"]["ORBIT"]["status"],"MISSING_FEATURE")
        for name in ("ATLAS","ECHO"):
            self.assertEqual(missing["agents"][name],result["agents"][name])

    def test_periodic_training_volume_can_leave_an_unseen_state(self):
        rows = history(2880)
        for row in rows:
            row["volume"] *= 2
        models,_,_ = fit(rows[:TRAIN_BARS])
        result = forecast(models, rows[TRAIN_BARS-54:TRAIN_BARS+1])
        self.assertEqual(result["agents"]["ORBIT"]["status"],"UNSEEN_STATE")
        self.assertIsNone(result["equal_weight"])

    def test_incomplete_team_mixed_cutoff_and_unseen_state(self):
        with self.assertRaisesRegex(ValueError,"INCONSISTENT_TEAM"):
            forecast(self.models[:-1],self.window)
        mixed = (replace(self.models[0],cutoff_ms=1),*self.models[1:])
        with self.assertRaisesRegex(ValueError,"INCONSISTENT_TEAM"):
            forecast(mixed,self.window)
        missing = forecast((replace(self.models[0],cells={}),*self.models[1:]),self.window)
        self.assertEqual(missing["agents"]["ATLAS"]["status"],"UNSEEN_STATE")
        self.assertIsNone(missing["equal_weight"])

    def test_no_unfillable_training_or_test_windows_counted_as_losses(self):
        rows = deepcopy(self.rows)
        for row in rows:
            row["volume"] = 0.
        result = evaluate(rows)
        for fold in result["folds"]:
            self.assertEqual(fold["test_exclusions"]["BUY_CAPACITY_REJECTED"],41)
            self.assertIsNone(fold["training_rates"])
            self.assertEqual(fold["scores"]["equal_weight"],{"scored":0,"targets":None})
        self.assertEqual(result["screen"],"BLOCKED")

    def test_omit_whole_utc_days_without_changing_the_benchmark(self):
        prior = dict.fromkeys(TARGETS,.5)
        high = dict.fromkeys(TARGETS,.75)
        correct = (high,dict.fromkeys(TARGETS,1))
        wrong = (high,dict.fromkeys(TARGETS,0))
        records = [correct,correct,wrong]
        self.assertGreater(_scores(records,prior)["up"]["improvement"],0.)
        result = _day_sensitivity(records,["day1","day1","day2"],prior)
        self.assertEqual(result["utc_days"],2)
        for metric in result["targets"].values():
            self.assertEqual(metric["weakest_when_omitting"],"day1")
            self.assertEqual(metric["nonpositive_count"],1)
            self.assertEqual(metric["min_improvement"],-.3125)
            self.assertEqual(metric["max_improvement"],.1875)
        self.assertIsNone(_day_sensitivity(records,["day1"]*3,prior)["targets"])
        self.assertIsNone(_day_sensitivity([],[],prior)["targets"])

    def test_reference_scores_use_same_realizations_and_no_lookahead(self):
        p = dict.fromkeys(TARGETS,.25)
        prior = dict.fromkeys(TARGETS,.5)
        result = _scores([(p,dict.fromkeys(TARGETS,1)),(p,dict.fromkeys(TARGETS,0))],prior)
        for r in result.values():
            self.assertEqual(r["brier"],.3125)
            self.assertEqual(r["frequency_brier"],.25)
            self.assertEqual(r["improvement"],-.0625)
        changed = deepcopy(self.rows)
        changed[-1]["volume"] = 0
        with patch("socket.socket",side_effect=AssertionError("network")):
            baseline = evaluate(self.rows)
            later = evaluate(changed)
        self.assertEqual(baseline["folds"][:2],later["folds"][:2])
        self.assertNotEqual(baseline["input_sha256"],later["input_sha256"])
        self.assertFalse(baseline["orders_enabled"])
        self.assertFalse(baseline["live_trading_approved"])
        self.assertFalse(baseline["validated_edge"])
        self.assertFalse(baseline["independent_oos_verified"])
        json.dumps(baseline,allow_nan=False)
