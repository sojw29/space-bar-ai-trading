"""Proposal selection precedes availability checks and delayed outcomes."""
import unittest

from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import FEATURES, TRAIN_BARS
from agents.paper_room_signal_skill import historical, signal_skill
if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


FIRST = LOOKBACK-1
REFS = {"a":(.2,.3,.5), "b":(.4,.1,.5)}


def fixture(n, proposals):
    bars = [dict(open=100.) for _ in range(n+FIRST)]
    steps = [dict(meeting=dict(verdict=proposals.get(i,"WAIT"))) for i in range(n)]
    receipts = set(range(FIRST,len(bars)))
    votes = {i:(None,dict(training_sha256="a",votes=[
        dict(agent=name,probabilities=dict(LONG=p,SHORT=.1,WAIT=.9-p))
        for name,p in zip(FEATURES,(.1,.4,.7))])) for i in receipts}
    return (bars,steps,receipts),votes


def compare(evidence,votes,refs=REFS,limit=None):
    if limit is None:
        limit = len(evidence[0])-1
    return signal_skill(evidence,votes,limit,refs)["sides"]


class SignalSkillTests(unittest.TestCase):
    def test_one_clock_for_both_sides_and_refits_separate_past_only_rates(self):
        evidence,votes = fixture(36,{0:"LONG",8:"SHORT",9:"SHORT",18:"LONG",27:"SHORT"})
        bars = evidence[0]
        bars[FIRST+1]["open"] = 140.  # Delayed entry uses i+2.
        bars[FIRST+8]["open"] = 101.
        bars[FIRST+17]["open"] = 101.  # Reversal of SHORT.
        bars[FIRST+35]["open"] = 99.
        for i in range(FIRST+8,FIRST+36):
            votes[i][1]["training_sha256"] = "b"
        result = compare(evidence,votes)
        long,short = result["LONG"],result["SHORT"]
        self.assertEqual(short["excluded"]["overlap"],1)
        for row in (short,long):
            self.assertEqual((row["scored"],row["hits"]),(2,1))
        a,b = long["scores"],short["scores"]
        self.assertAlmostEqual(a["frequency_brier"],(.8**2+.4**2)/2)
        self.assertAlmostEqual(a["prior_brier"],(.8**2+.7**2)/2)
        self.assertAlmostEqual(b["prior_brier"],(.1**2+.95**2)/2)
        self.assertAlmostEqual(b["forecasts"]["ECHO"]["brier"],(.1**2+.9**2)/2)
        for name,p in zip((*FEATURES,"mean"),(.1,.4,.7,.4)):
            row = a["forecasts"][name]
            loss = ((1-p)**2+p**2)/2
            self.assertAlmostEqual(row["brier"],loss)
            self.assertAlmostEqual(row["frequency_minus_model"],a["frequency_brier"]-loss)
            self.assertAlmostEqual(row["prior_minus_model"],a["prior_brier"]-loss)

    def test_exclusions_cannot_shift_selection_or_update_prior(self):
        evidence,votes = fixture(39,{i:"LONG" for i in (0,1,2,10,11,19,20,28,29,37)})
        evidence[2].difference_update((FIRST,FIRST+14))
        del votes[FIRST+1]
        votes[FIRST+19][1]["votes"][0]["probabilities"] = None
        row = compare(evidence,votes)["LONG"]
        self.assertEqual(row["excluded"],dict(indirect=1,overlap=4,unrecorded=1,
                         gap=1,incomplete=1,pending=1,no_reference=0))
        self.assertEqual(row["proposals"],10)
        self.assertEqual(row["scored"],1)
        self.assertAlmostEqual(row["scores"]["prior_brier"],.04)

    def test_open_slot_no_reference_and_expired_fit(self):
        evidence,votes = fixture(10,{0:"LONG",9:"SHORT"})
        self.assertIsNone(compare(evidence,votes)["SHORT"]["scores"])
        del votes[FIRST+9]
        self.assertEqual(compare(evidence,votes)["SHORT"]["excluded"]["unrecorded"],1)
        rows = compare(evidence,votes,None,FIRST)
        self.assertEqual(rows["LONG"]["excluded"]["no_reference"],1)
        self.assertIsNone(rows["LONG"]["scores"])
        self.assertEqual(rows["SHORT"]["proposals"],0)
        votes[FIRST][1]["votes"][1]["agent"] = "ATLAS"
        with self.assertRaisesRegex(ValueError,"INVALID_TRADER_SET"):
            compare(evidence,votes)

    def test_start_at_first_vote_pending_until_exit_observed(self):
        evidence,votes = fixture(10,{0:"LONG",1:"SHORT"})
        del votes[FIRST]
        bars = evidence[0]
        bars[-1]["open"] = 99.82  # A small decline is neutral.
        self.assertEqual(compare(evidence,votes)["LONG"]["proposals"],0)
        self.assertEqual(compare(evidence,votes)["SHORT"]["hits"],0)
        bars.pop()
        self.assertEqual(compare(evidence,votes)["SHORT"]["excluded"]["pending"],1)

    def test_offline_daily_replay_is_exploratory_and_complete(self):
        bars = history(TRAIN_BARS+340)
        # Include bearish bodies for the volume trader in each downswing.
        for i,bar in enumerate(bars):
            if i%50 < 25:
                bar["open"] = bar["close"]+.05
        result = historical(bars)
        self.assertEqual(result["daily_fits"],2)
        self.assertFalse(any(result[k] for k in ("orders_enabled","validated_edge",
                                               "observed_forecasts","independent_oos_verified")))
        metric = result["signal_skill"]
        self.assertFalse(metric["used_for_book"] or metric["used_for_screen"])
        self.assertEqual(metric["span_bars"],9)
        for row in metric["sides"].values():
            self.assertGreater(row["scored"],0)
            self.assertEqual(row["proposals"],row["scored"]+sum(row["excluded"].values()))
