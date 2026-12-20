"""Common-window probability comparisons do not withdraw a real ballot."""
from copy import deepcopy
from itertools import product
import unittest

from agents.paper_room_advisors import CLASSES, FEATURES
from agents.paper_room_contributions import Contributions
if __package__:
    from .test_paper_room_advisors import forced_panel, history
else:
    from test_paper_room_advisors import forced_panel, history


def sample(*forecasts,fit="a"):
    return {"training_sha256":fit,"votes":[
        {"agent":name,"probabilities":dict(zip(CLASSES,row)) if row else None}
        for name,row in zip(FEATURES,forecasts)]}


class ContributionTests(unittest.TestCase):
    def test_verified_reasons_partition_all_ballots_and_preserve_veto_priority(self):
        window = history()[-55:]
        counts = Contributions()
        for choices in product(range(3),repeat=3):
            panel = forced_panel(*choices)
            for proposal,risk in product(CLASSES,(True,False)):
                discussion = panel.discuss(window,proposal,risk)
                counts.record(proposal,discussion)
        result = counts.report()
        # No opposition leaves 15 combinations. Four can confirm each side.
        self.assertEqual(result["decisions"],dict(RISK_VETO=81,DISAGREEMENT=36,
                         NO_PROPOSAL=15,TOO_FEW_SUPPORTERS=22,LONG=4,SHORT=4))
        for stats in result["ballots"].values():
            self.assertEqual(stats,dict(LONG=54,SHORT=54,NEUTRAL_CLASS=54))
        self.assertFalse(result["used_for_book"] or result["used_for_screen"])

    def test_incomplete_and_weak_ballots_are_separate(self):
        votes = [dict(agent=name,decision="WAIT",reason=reason) for name,reason in
                 zip(FEATURES,("WEAK_MARGIN","MISSING_FEATURE","INSUFFICIENT_TRAINING"))]
        counts = Contributions()
        counts.record("WAIT",dict(reason="INCOMPLETE_EVIDENCE",votes=votes))
        self.assertEqual(counts.report()["decisions"],{"INCOMPLETE_EVIDENCE":1})
        for v in votes:
            self.assertEqual(counts.report()["ballots"][v["agent"]],{v["reason"]:1})

    def test_removal_gain_is_paired_on_identical_complete_windows(self):
        long,short = (1.,0.,0.),(0.,1.,0.)
        evidence = sample(long,long,short)
        original = deepcopy(evidence)
        counts = Contributions()
        refs = {"a":short,"b":long}
        counts.score(evidence,"LONG",refs)
        counts.score(sample(long,None,short),"SHORT",refs)
        result = counts.report()
        self.assertEqual((result["scored"],result["incomplete"]),(1,1))
        self.assertAlmostEqual(result["mean_probability_brier"],2/9)
        self.assertEqual(result["frequency_brier"],2.)
        for name,score in result["without_minus_all"].items():
            self.assertAlmostEqual(score,(0 if name=="ECHO" else .5)-2/9)
        self.assertEqual(evidence,original)
        counts.score(sample(short,short,short,fit="b"),"LONG",refs)
        result = counts.report()
        self.assertEqual(result["frequency_brier"],1.)
        self.assertAlmostEqual(result["mean_probability_brier"],10/9)
        self.assertAlmostEqual(result["without_minus_all"]["ECHO"],-1/9)

    def test_missing_reference_does_not_hide_available_forecasts(self):
        counts = Contributions()
        wait = (0.,0.,1.)
        counts.score(sample(None,wait,wait),"WAIT",None)
        result = counts.report()
        self.assertIsNone(result["mean_probability_brier"])
        self.assertTrue(all(x is None for x in result["without_minus_all"].values()))
        counts.score(sample(wait,wait,wait),"WAIT",None)
        result = counts.report()
        self.assertEqual(result["mean_probability_brier"],0.)
        self.assertIsNone(result["frequency_brier"])
        self.assertEqual(result["without_minus_all"],dict.fromkeys(FEATURES,0.))

    def test_reject_duplicate_and_missing_participants(self):
        votes = sample(None,None,None)
        votes["votes"][1]["agent"]="ECHO"
        with self.assertRaises(ValueError):
            Contributions().score(votes,"WAIT",None)
