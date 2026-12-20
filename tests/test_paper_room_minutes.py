from copy import deepcopy
from itertools import product
from math import nextafter
import unittest

from agents.paper_room_minutes import verify_discussion
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_advisors import forced_panel
else:
    from test_paper_room import candles
    from test_paper_room_advisors import forced_panel


def meeting(proposal="LONG", risk=False):
    return {"verdict":proposal,"analysis":{"commander":{"risk_veto":risk}}}


class MinutesTests(unittest.TestCase):
    def setUp(self):
        self.window=candles()[-55:]
        self.split=forced_panel(0,1,0).discuss(self.window,"LONG",False)

    def test_all_directional_and_neutral_combinations_under_each_risk_state(self):
        for choices in product(range(3),repeat=3):
            panel=forced_panel(*choices)
            for proposal,risk in product(("LONG","SHORT","WAIT"),(False,True)):
                result=panel.discuss(self.window,proposal,risk)
                verify_discussion(self.window,meeting(proposal,risk),result)
                if risk or (0 in choices and 1 in choices):
                    self.assertEqual(result["decision"],"WAIT")

    def test_reject_missing_participant_false_support_or_suppressed_objection(self):
        for change in (lambda d:d["votes"].pop(),
                       lambda d:d["peer_reviews"].pop(),
                       lambda d:d["votes"][1].update(agent="ECHO"),
                       lambda d:d["peer_reviews"][0].update(support=["ORBIT"]),
                       lambda d:d["peer_reviews"][2].update(opposition=[]),
                       lambda d:d.update(reason="CONFIRMED",decision="LONG"),
                       lambda d:d.update(orders_enabled=True)):
            bad=deepcopy(self.split)
            change(bad)
            with self.assertRaises(ValueError):
                verify_discussion(self.window,meeting(),bad)

    def test_cannot_override_risk_or_turn_an_abstention_into_a_signal(self):
        result=forced_panel(0,0,2).discuss(self.window,"LONG",False)
        for original in (meeting(risk=True),meeting("WAIT"),meeting("SHORT")):
            with self.assertRaisesRegex(ValueError,"INVALID_PANEL_VERDICT"):
                verify_discussion(self.window,original,result)
        result["votes"][2]["decision"]="LONG"
        with self.assertRaisesRegex(ValueError,"MODEL_VOTE_MISMATCH"):
            verify_discussion(self.window,meeting(),result)

    def test_missing_evidence_has_priority_even_when_two_support_entry(self):
        self.window[-1]["volume"]=0
        result=forced_panel(0,0,0).discuss(self.window,"LONG",False)
        verify_discussion(self.window,meeting(),result)
        self.assertEqual(result["reason"],"INCOMPLETE_EVIDENCE")
        result.update(reason="CONFIRMED",decision="LONG")
        with self.assertRaisesRegex(ValueError,"INVALID_PANEL_VERDICT"):
            verify_discussion(self.window,meeting(),result)

    def test_feature_cutoff_distribution_and_margin_integrity(self):
        for change in ({"features":(8,9,10)},{"training_samples":True},
                       {"trained_through_ms":self.window[-1]["timestamp_ms"]},
                       {"probabilities":{"LONG":True,"SHORT":0,"WAIT":0}},
                       {"probabilities":{"LONG":.51,"SHORT":.46,"WAIT":.03}},
                       {"probabilities":{"LONG":.55,"SHORT":.45,"WAIT":.2}},
                       {"probabilities":{"LONG":float("nan"),"SHORT":.3,"WAIT":.1}}):
            bad=deepcopy(self.split)
            bad["votes"][0].update(change)
            with self.assertRaises(ValueError):
                verify_discussion(self.window,meeting(),bad)

    def test_equal_python_values_and_nearby_probabilities_cannot_change_journal_bytes(self):
        panel = forced_panel(0,1,0)
        for field in ("numeric_flag","signed_zero","cutoff","probability"):
            row = deepcopy(self.split)
            vote = row["votes"][2]
            if field=="cutoff":
                vote["trained_through_ms"] = float(vote["trained_through_ms"])
            elif field=="probability":
                p = vote["probabilities"]
                p["LONG"] = nextafter(p["LONG"],0.)
            else:
                flags = list(vote["features"])
                self.assertEqual(flags[-1],0.)
                flags[-1] = False if field=="numeric_flag" else -0.
                vote["features"] = flags
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,"MODEL_"):
                verify_discussion(self.window,meeting(),row,panel=panel)

    def test_fitted_identity_and_distribution_checks_survive_consistent_labels(self):
        panel = forced_panel(0,0,2)
        valid = panel.discuss(self.window,"LONG",False)
        verify_discussion(self.window,meeting(),valid,panel=panel)
        for field in ("sample","digest","cutoff","suppressed","rounded","extra"):
            record = deepcopy(valid)
            vote = record["votes"][0]
            if field == "sample":
                vote["training_samples"] -= 1
            if field == "digest":
                record["training_sha256"] = "another window"
            if field == "cutoff":
                for v in record["votes"]:
                    v["trained_through_ms"] += 300000
            if field == "suppressed":
                vote.update(probabilities=None,decision="WAIT",reason="INSUFFICIENT_TRAINING")
            if field == "rounded":
                vote["probabilities"] = dict(LONG=.99,SHORT=.005,WAIT=.005)
            if field == "extra":
                vote["details"] = "unverified field"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,"MODEL_"):
                verify_discussion(self.window,meeting(),record,panel=panel)
