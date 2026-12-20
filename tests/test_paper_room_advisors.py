from dataclasses import replace
import unittest
from unittest.mock import patch

from agents.paper_room_advisors import Advisory, Advisor, Panel, TRAIN_BARS, EXIT_OFFSET, FEATURES, train
from agents.paper_room import replay
from agents.paper_room_walkforward import study

if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


def history(n=TRAIN_BARS+56):
    bars = candles(n)
    for i,bar in enumerate(bars):
        price = 100 + .15 * abs(i%50 - 25)
        bar.update(open=price-.05, high=price+.2, low=price-.2,close=price,
                   volume=1800 if i%7==0 else 800)
    return bars


def forced_panel(*classes):
    def weights(choice):
        return tuple((10. if k == choice else 0.,0.,0.,0.) for k in range(3))
    return Panel(tuple(Advisor(name,weights(choice),800,0)
                       for name,choice in zip(FEATURES,classes)), "fixture")


class AdvisorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = history()
        cls.panel = train(cls.bars[:TRAIN_BARS])

    def test_only_labels_known_at_cutoff_reach_each_model(self):
        for model in self.panel.models:
            self.assertEqual(model.observations,TRAIN_BARS-54-EXIT_OFFSET)
            self.assertEqual(model.trained_through_ms,self.bars[TRAIN_BARS-1]["timestamp_ms"])
            with self.assertRaisesRegex(ValueError,"TRAINING_OVERLAP"):
                model.predict(self.bars[TRAIN_BARS-55:TRAIN_BARS])
            forecast = model.predict(self.bars[TRAIN_BARS-54:TRAIN_BARS+1])
            self.assertAlmostEqual(sum(forecast["probabilities"].values()),1.)
        self.assertEqual(len({m.weights for m in self.panel.models}),3)

    def test_observations_after_prediction_do_not_affect_earlier_review(self):
        sample = self.bars[TRAIN_BARS-54:]
        initial = replay(sample[:55],panel=self.panel)
        later = replay(sample,panel=self.panel,trace=True)
        self.assertTrue(initial["model_inference_performed"])
        self.assertEqual(initial["latest"],later["timeline"][0])

    def test_volume_cannot_affect_other_models(self):
        window = candles()
        initial = [m.predict(self.bars[-55:]) for m in self.panel.models]
        changed = [dict(bar) for bar in self.bars[-55:]]
        changed[-1]["volume"] = 0
        after = [m.predict(changed) for m in self.panel.models]
        self.assertEqual(initial[0],after[0])
        self.assertEqual(initial[2],after[2])
        self.assertEqual(after[1]["reason"],"MISSING_FEATURE")
        window[-1]["volume"] = 0
        self.assertEqual(forced_panel(0,0,0).discuss(window,"LONG",False)["reason"],"INCOMPLETE_EVIDENCE")

    def test_cross_review_requires_confirmation_and_honors_risk(self):
        window = candles()
        agreement = forced_panel(0,0,2)
        self.assertEqual(agreement.discuss(window,"LONG",False)["decision"],"LONG")
        self.assertEqual(agreement.discuss(window,"LONG",True)["reason"],"RISK_VETO")
        self.assertEqual(agreement.discuss(window,"WAIT",False)["decision"],"WAIT")
        split = forced_panel(0,1,0).discuss(window,"LONG",False)
        self.assertEqual(split["reason"],"DISAGREEMENT")
        self.assertEqual(split["peer_reviews"][0]["opposition"],["ORBIT"])
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_PANEL"):
            replace(agreement,models=agreement.models[:2]).discuss(window,"LONG",False)

    def test_panel_can_only_veto_no_new_execution_route(self):
        bars = candles(56)
        self.assertGreater(replay(bars)["summary"]["open_quantity"],0)
        self.assertEqual(replay(bars,panel=forced_panel(1,1,1))["executions"],[])
        bars[-2]["volume"] = 1000
        self.assertEqual(replay(bars,panel=forced_panel(0,0,0))["executions"],[])

    def test_independent_walk_forward_with_network_blocked(self):
        bars = history(2880)
        with patch("socket.socket",side_effect=AssertionError("unexpected network")):
            result = study(bars)
        self.assertTrue(result["model_inference_performed"])
        self.assertEqual(result["external_model_calls"],0)
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["validated_edge"])
        for fold in result["folds"]:
            self.assertLess(fold["training_last_ms"],fold["test_first_ms"])
            self.assertEqual(fold["scores"]["ATLAS"]["windows"],41)
            for scenario in ("base", "double_cost"):
                case = fold[scenario]
                for name in ("rules", "reviewed"):
                    closed = case[name + "_diagnostics"]["closed"]
                    self.assertEqual(closed["closed_trades"], case[name]["closed_trades"])
                    self.assertAlmostEqual(closed["net_pnl"], case[name]["realized_pnl"])
        self.assertEqual(result["screen"],"BLOCKED")

    def test_monitor_opinion_requires_shared_history_and_expires(self):
        view = Advisory(self.panel,tuple(self.bars[TRAIN_BARS-55:TRAIN_BARS]))
        window = self.bars[TRAIN_BARS-54:TRAIN_BARS+1]
        meeting = replay(window)["latest"]["meeting"]
        result = view.review(window,meeting)
        self.assertEqual(result["status"],"OBSERVATION_ONLY")
        self.assertFalse(result["used_for_book"])
        self.assertTrue(result["model_inference_performed"])
        changed = [dict(bar) for bar in window]
        changed[0]["volume"] += 1
        self.assertEqual(view.review(changed,meeting)["status"],"UNMATCHED_HISTORY")
        self.assertEqual(view.review(self.bars[TRAIN_BARS-55:],meeting)["status"],"UNMATCHED_HISTORY")
        stale = history(TRAIN_BARS+289)[TRAIN_BARS-54:]
        self.assertEqual(view.review(stale,meeting)["status"],"EXPIRED")

    def test_flat_history_produces_no_fabricated_forecast(self):
        rows = history()
        for row in rows:
            row.update(open=100.,close=100.,low=100.,high=100.)
        panel = train(rows[:TRAIN_BARS])
        result = replay(rows[-55:],panel=panel)
        self.assertFalse(result["model_inference_performed"])
        self.assertEqual(result["latest"]["meeting"]["local_panel"]["reason"],"INCOMPLETE_EVIDENCE")
