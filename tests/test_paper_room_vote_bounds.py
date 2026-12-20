from dataclasses import replace
from math import log
from random import Random
import unittest

from agents.paper_room_advisors import Advisor, CLASSES, FEATURES, Panel, TRAIN_BARS, train
from agents.paper_room_scoring import vote_limits
from agents.paper_room_vote_bounds import historical, joint_vote_limits

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


def fixed(*distributions):
    models = tuple(Advisor(name,tuple((log(p),0.,0.,0.) for p in probs),800,0)
                   for name,probs in zip(FEATURES,distributions,strict=True))
    return Panel(models,"test")


class JointBoundsTests(unittest.TestCase):
    def test_incompatible_extremes_cannot_manufacture_consensus(self):
        zero = (0.,)*4
        panel = Panel((
            # Minimizing either rival separately sends the return to an opposite corner.
            Advisor("ATLAS",(zero,(-.2,1.,0.,0.),(-.2,-1.,0.,0.)),800,0),
            # 3*r - body*r cannot be negative.
            Advisor("ORBIT",(zero,(3.,3.,0.,-1.),zero),800,0),
            # ECHO cannot break the high and low together.
            Advisor("ECHO",(zero,(1.,0.,-1.,-1.),(1.,0.,-1.,-1.)),800,0),
        ),"test")
        result = joint_vote_limits(panel)
        self.assertGreater(vote_limits(panel)["upper_bp"]["ATLAS"]["LONG"],9000)
        self.assertLess(result["bounds"]["ATLAS"]["LONG"]["probability_bp"],3800)
        for name in ("ORBIT","ECHO"):
            self.assertEqual(result["bounds"][name]["LONG"]["probability_bp"],3334)
        self.assertIn("LONG",result["excluded_consensus"])

    def test_lead_alone_can_block_and_a_trader_counts_only_once(self):
        close,clear,neutral = (.51,.46,.03),(.7,.2,.1),(.15,.15,.7)
        panel = fixed(close,close,clear)
        self.assertNotIn("LONG",vote_limits(panel)["excluded_consensus"])
        result = joint_vote_limits(panel)
        self.assertEqual(result["excluded_consensus"],["LONG","SHORT"])
        self.assertEqual(result["bounds"]["ATLAS"]["LONG"],{"probability_bp":5101,"lead_bp":501})
        self.assertNotIn("LONG",joint_vote_limits(fixed(neutral,clear,clear))["excluded_consensus"])

    def test_equality_and_rounding_do_not_exclude_a_vote(self):
        panel = fixed((.50,.30,.20),(.52,.42,.06),(.51,.410001,.079999))
        result = joint_vote_limits(panel)
        self.assertNotIn("LONG",result["excluded_consensus"])
        self.assertEqual(result["bounds"]["ATLAS"]["LONG"]["probability_bp"],5001)
        self.assertEqual(result["bounds"]["ORBIT"]["LONG"]["lead_bp"],1001)
        self.assertEqual(result["bounds"]["ECHO"]["LONG"]["lead_bp"],1000)

    def test_unavailable_bounds_never_count_as_exclusions(self):
        panel = fixed(*[(.3,.3,.4)]*3)
        a,b,c = panel.models
        for value in (float("inf"),float("nan"),101.):
            unknown = replace(panel,models=(replace(a,weights=()),replace(b,weights=((value,)*4,)*3),c))
            result = joint_vote_limits(unknown)
            self.assertEqual(result["excluded_consensus"],[])
            self.assertIsNone(result["bounds"]["ATLAS"]["SHORT"])
            self.assertIsNone(result["bounds"]["ORBIT"]["LONG"])
        with self.assertRaisesRegex(ValueError,"INVALID_TRADER_SET"):
            joint_vote_limits(replace(panel,models=(a,a,c)))

    def test_actual_clipped_predictions_and_interactions_stay_below_both_bounds(self):
        rng = Random(966)
        sample = history(55)
        for case in range(75):
            for bar in sample:
                opening,close = (10**rng.uniform(-4,6) for _ in range(2))
                bar.update(open=opening,high=max(opening,close),low=min(opening,close),close=close,
                           volume=10**rng.uniform(-6,7))
            scale = (.01,.3,5,100)[case%4]
            panel = Panel(tuple(Advisor(name,tuple(tuple(rng.uniform(-scale,scale) for _ in range(4))
                                                   for _ in CLASSES),800,0) for name in FEATURES),"test")
            limits = joint_vote_limits(panel)
            for m in panel.models:
                p = m.predict(sample)["probabilities"]
                for side in CLASSES[:2]:
                    bound = limits["bounds"][m.name][side]
                    self.assertLessEqual(10000*p[side],bound["probability_bp"])
                    self.assertLessEqual(10000*(p[side]-max(p[k] for k in CLASSES if k!=side)),bound["lead_bp"])

    def test_historical_cutoff_precedes_each_new_signal(self):
        rows = history(TRAIN_BARS+289)
        report = historical(rows)
        first,second = report["fit_limits"]
        self.assertFalse(report["orders_enabled"] or report["strategy_approved"] or report["validated_edge"])
        for start,fit in ((0,first),(288,second)):
            panel = train(rows[start:start+TRAIN_BARS])
            self.assertEqual(fit["training_sha256"],panel.training_sha256)
            self.assertEqual(fit["trained_through_ms"],rows[start+TRAIN_BARS-1]["timestamp_ms"])
            self.assertEqual(fit["joint_vote_limits"],joint_vote_limits(panel))
            self.assertFalse(fit["joint_vote_limits"]["used_for_book"] or fit["joint_vote_limits"]["used_for_screen"])
