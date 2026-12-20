from dataclasses import replace
from datetime import datetime, timezone
from math import log
import unittest

from agents.paper_room_advisors import Advisor, FEATURES, Panel
from agents.paper_room_proposal import explain_proposal


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026,1,1,tzinfo=timezone.utc)
        self.window = [dict(timestamp_ms=i,open=100.,close=100.+i/10,
                            high=100.+i/10,low=99.,volume=10.) for i in range(55)]
        self.window[-1]["volume"] = 20.

    def explain(self, proposal, weights):
        panel = Panel(tuple(Advisor(name,weights,800,0) for name in FEATURES),"fit")
        discussion = panel.discuss(self.window,proposal,False)
        return explain_proposal(panel,54,self.at,proposal,discussion)

    def test_signed_terms_match_short_against_strongest_alternative(self):
        weights = ((.1,0.,0.,0.),(.3,.2,-.4,.5),(.2,0.,0.,0.))
        rows = self.explain("SHORT",weights)["traders"]
        for name,row in zip(FEATURES,rows,strict=True):
            contrast = row["contrast"]
            self.assertEqual(contrast["rival"],"WAIT")
            terms = contrast["terms"]
            self.assertAlmostEqual(terms["intercept"],.1)
            self.assertAlmostEqual(sum(terms.values()),log(contrast["probability"]/contrast["rival_probability"]))
            self.assertEqual(row["agent"],name)
        flow = rows[1]["contrast"]["terms"]
        self.assertAlmostEqual(flow["volume_ratio_minus_one"],.2)
        self.assertAlmostEqual(flow["body"],-1.2)
        self.assertAlmostEqual(flow["body_times_volume_ratio"],3.)
        self.assertEqual(rows[2]["contrast"]["terms"]["above_high"],-.4)
        self.assertEqual(rows[2]["contrast"]["terms"]["below_low"],0.)

    def test_thresholds_are_independent_and_ties_follow_class_order(self):
        for probs,shortfalls,reason in [
            ((.49,.255,.255),(1.,0.),"WEAK_MARGIN"),
            ((.51,.46,.03),(0.,5.),"WEAK_MARGIN"),
            ((.10,.80,.10),(40.,80.),"DIRECTIONAL"),
            ((.61,.27,.12),(0.,0.),"DIRECTIONAL"),
        ]:
            with self.subTest(probs=probs):
                row = self.explain("LONG",tuple((log(p),0.,0.,0.) for p in probs))["traders"][0]
                result = row["contrast"]
                self.assertEqual(row["reason"],reason)
                self.assertEqual(result["rival"],"SHORT")
                self.assertAlmostEqual(result["probability_shortfall_pp"],shortfalls[0])
                self.assertAlmostEqual(result["margin_shortfall_pp"],shortfalls[1])

    def test_missing_input_training_and_underflow_do_not_invent_contributions(self):
        self.window[-1]["volume"] = 0.
        rows = self.explain("LONG",())["traders"]
        self.assertTrue(all(r["contrast"] is None for r in rows))
        self.assertEqual(rows[0]["reason"],"INSUFFICIENT_TRAINING")
        self.assertEqual(rows[1]["reason"],"MISSING_FEATURE")
        rows = self.explain("LONG",((0.,)*4,(900.,0.,0.,0.),(0.,)*4))["traders"]
        self.assertEqual(rows[0]["contrast"]["probability"],0.)
        self.assertIsNone(rows[0]["contrast"]["terms"])
        self.assertIsNone(rows[0]["contrast"]["log_ratio"])
        self.assertIsNone(rows[1]["contrast"])

    def test_reject_different_fit_or_model_order(self):
        panel = Panel(tuple(Advisor(name,(),0,0) for name in FEATURES),"fit")
        discussion = panel.discuss(self.window,"SHORT",False)
        for other in (replace(panel,training_sha256="new"),replace(panel,models=panel.models[::-1])):
            with self.assertRaisesRegex(ValueError,"INVALID_PROPOSAL_FIT"):
                explain_proposal(other,54,self.at,"SHORT",discussion)
