"""Cross-check historical grid diagnostics against seven independently anchored journals."""
from dataclasses import replace
from datetime import timedelta
from itertools import combinations, product
from math import exp, fsum, log
from pathlib import Path
import tempfile
import unittest

from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import Advisor, CLASSES, FEATURES, Panel, train
from agents.paper_room_daily import DailyModels
from agents.paper_room_delayed import historical
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_observer import encode, observe
from agents.paper_room_scoring import PairedScores, _omission_ranges, timing_sensitivity, vote_limits

if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


class VoteLimitTests(unittest.TestCase):
    def test_all_corners_and_intermediate_features_are_bounded(self):
        panel = train(seed_data())
        bounds = vote_limits(panel)["upper_bp"]
        grid = {"ATLAS":((-3,0,3),)*3, "ORBIT":((-1,0,3),(-3,0,3),(-12,0,12)),
                "ECHO":((-2,-1,0,1,2),(0,1),(0,1))}
        for m in panel.models:
            for x in product(*grid[m.name]):
                scores = [exp(sum(a*b for a,b in zip(row,(1,*x)))) for row in m.weights]
                for side,p in zip(CLASSES[:2],scores):
                    self.assertLessEqual(p/sum(scores),bounds[m.name][side]/10000)

    def test_rounding_cannot_exclude_a_vote_at_the_threshold(self):
        def model(name,p):
            bias = log(2*p/(1-p))
            return Advisor(name,((bias,0,0,0),(0,)*4,(0,)*4),800,0)
        models = tuple(model(name,p) for name,p in zip(FEATURES,(.5,.49999,.49)))
        panel = Panel(models,"fixture")
        result = vote_limits(panel)
        self.assertEqual(result["upper_bp"]["ORBIT"]["LONG"],5000)
        self.assertEqual(result["excluded_consensus"],["SHORT"])
        self.assertEqual(models[0].predict(seed_data()[-55:])["decision"],"LONG")
        weaker = replace(panel,models=(models[0],model("ORBIT",.49),models[2]))
        self.assertEqual(vote_limits(weaker)["excluded_consensus"],["LONG","SHORT"])

    def test_missing_or_unsupported_coefficients_do_not_prove_exclusion(self):
        models = tuple(Advisor(name,w,800,0) for name,w in zip(FEATURES,
                       ((),((101.,)*4,)*3,((0.,)*4,)*3)))
        result = vote_limits(Panel(models,"fixture"))
        self.assertEqual(result["excluded_consensus"],[])
        for name in ("ATLAS","ORBIT"):
            self.assertEqual(result["upper_bp"][name],{"LONG":None,"SHORT":None})


class OmissionTests(unittest.TestCase):
    def test_extremes_match_all_subsets_including_ties_and_cancellation(self):
        for values in ([1.], [2.,-2.], [1.,1e-20,-1.], [1.,1.,1.,1.],
                       [.2,.1,.2,-.1,.3,-.5,-.5,.15]):
            ranges = _omission_ranges(values,len(values))
            self.assertEqual(len(ranges),min(len(values)-1,2))
            for k,row in enumerate(ranges,1):
                retained = len(values)-k
                means = [fsum(subset)/retained for subset in combinations(values,retained)]
                self.assertEqual(row,dict(omitted=k,retained=retained,
                                          min_improvement=min(means),max_improvement=max(means)))

    def test_training_reference_is_paired_before_omitting_and_missing_predictions_are_not_zero(self):
        scores = PairedScores({"first":(0.,1.,0.),"later":(1.,0.,0.)})
        unsupported = PairedScores(None)
        for i,fit in enumerate(("first","later","later")):
            # Actual class LONG. ATLAS gains +2, -2, 0. ORBIT misses the middle result.
            probs = {"LONG":float(i!=1),"SHORT":float(i==1),"WAIT":0.}
            votes = [{"agent":name,"decision":"WAIT",
                      "probabilities":None if name=="ORBIT" and i==1 else probs}
                     for name in ("ATLAS","ORBIT")]
            for group in (scores,unsupported):
                group.add({"training_sha256":fit,"votes":votes},"LONG")
            if i==0:
                self.assertEqual(scores.report()["ATLAS"]["omission_ranges"],[])
        stats = scores.report()
        self.assertEqual(stats["ATLAS"]["frequency_minus_model"],0.)
        self.assertEqual(stats["ATLAS"]["omission_ranges"],[
            dict(omitted=1,retained=2,min_improvement=-1.,max_improvement=1.),
            dict(omitted=2,retained=1,min_improvement=-2.,max_improvement=2.)])
        self.assertEqual(stats["ORBIT"]["scored"],2)
        self.assertEqual(stats["ORBIT"]["omission_ranges"],[])
        self.assertEqual(stats["ECHO"]["omission_ranges"],[])
        self.assertEqual(unsupported.report()["ATLAS"]["omission_ranges"],[])


class ForecastProfileTests(unittest.TestCase):
    @staticmethod
    def discussion(digest,atlas,orbit=None):
        def vote(name,values):
            return {"agent":name,"decision":"WAIT",
                    "probabilities":dict(zip(CLASSES,values)) if values is not None else None}
        return {"training_sha256":digest,"votes":[vote("ATLAS",atlas),vote("ORBIT",orbit),vote("ECHO",None)]}

    def test_same_means_can_hide_opposite_timing_even_when_all_abstain(self):
        scores = PairedScores({"model":(.25,.25,.5)})
        a,b = (.375,.125,.5),(.125,.375,.5)
        scores.add(self.discussion("model",a,b),"LONG")
        scores.add(self.discussion("model",b,a),"SHORT")
        report = scores.report()
        for name,change in (("ATLAS",.21875),("ORBIT",-.28125)):
            stats = report[name]
            result = stats["forecast_profile"]
            self.assertEqual(stats["directional"],0)
            self.assertEqual(result["within_fit_samples"],2)
            self.assertEqual(result["mean_reference"],result["mean_probabilities"])
            self.assertEqual(result["observed_frequencies"],dict(LONG=.5,SHORT=.5,WAIT=0.))
            self.assertEqual(result["frequency_minus_fit_mean"],0.)
            self.assertEqual(result["fit_mean_minus_model"],change)
            self.assertEqual(result["fit_mean_brier"],stats["frequency_brier"])
            self.assertEqual(change,stats["frequency_minus_model"])

    def test_use_only_each_traders_scored_windows_within_the_issuing_fit(self):
        ref = {"a":(0.,1.,0.),"b":(0.,0.,1.)}
        scores = PairedScores(ref)
        x,y,z = (1.,0.,0.),(0.,1.,0.),(0.,0.,1.)
        scores.add(self.discussion("a",x,x),"LONG")
        first = scores.report()
        scores.add(self.discussion("a",y),"SHORT")
        scores.add(self.discussion("a",x),"LONG")
        scores.add(self.discussion("b",z,z),"WAIT")
        self.assertEqual(first["ATLAS"]["forecast_profile"]["within_fit_samples"],0)
        atlas = scores.report()["ATLAS"]
        result = atlas["forecast_profile"]
        self.assertEqual((result["fits"],result["within_fit_samples"]),(2,3))
        self.assertEqual(result["mean_reference"],dict(LONG=0.,SHORT=.75,WAIT=.25))
        self.assertEqual(result["mean_probabilities"],dict(LONG=.5,SHORT=.25,WAIT=.25))
        self.assertEqual(result["observed_frequencies"],result["mean_probabilities"])
        self.assertAlmostEqual(result["fit_mean_brier"],1/3)
        self.assertAlmostEqual(result["frequency_minus_fit_mean"],2/3)
        self.assertAlmostEqual(result["fit_mean_minus_model"],1/3)
        self.assertAlmostEqual(atlas["frequency_minus_model"],1.)
        orbit = scores.report()["ORBIT"]["forecast_profile"]
        self.assertEqual(orbit["observed_frequencies"],dict(LONG=.5,SHORT=0.,WAIT=.5))
        self.assertEqual(orbit["mean_reference"],dict(LONG=0.,SHORT=.5,WAIT=.5))
        self.assertEqual((orbit["within_fit_samples"],orbit["fit_mean_minus_model"]),(0,0.))
        self.assertIsNone(scores.report()["ECHO"]["forecast_profile"])

    def test_empty_reference_and_corrected_input_cannot_invent_a_profile(self):
        scores = PairedScores(None)
        self.assertIsNone(scores.report()["ATLAS"]["forecast_profile"])
        row = self.discussion("fit",(.5,.25,.25))
        scores.add(row,"LONG")
        self.assertIsNone(scores.report()["ATLAS"]["forecast_profile"])
        paired = PairedScores({"fit":(.2,.3,.5)})
        paired.add(row,"LONG")
        before = paired.report()
        row["votes"][0]["probabilities"]["LONG"] = 1.
        self.assertEqual(paired.report(),before)


class TimingTests(unittest.TestCase):
    def test_each_grid_matches_a_separate_journal_with_its_own_first_vote(self):
        training = seed_data()
        daily = DailyModels.from_history(training)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db, log = root/"room.sqlite", root/"room.jsonl"
            journals = [root/f"grid-{offset}.sqlite" for offset in range(7)]
            rows = list(training)
            for i in range(24):
                now = NOW + timedelta(minutes=i*5)
                poll = observe(db,provider="bybit",market_fetch=lambda _:market(i),
                               news_fetch=rss,clock=lambda:now)
                with log.open("a") as stream:
                    stream.write(encode(poll)+"\n")
                rows.append(completed_bars("BTCUSDT",lambda _:market(i),now=now)[-1])
                self.assertTrue(record(db,log,journals[i%7],daily,clock=lambda:now))
            result = historical(rows)
            check = result["timing_sensitivity"]
            self.assertFalse(check["used_for_book"])
            self.assertFalse(check["used_for_screen"])
            self.assertEqual([g["windows"] for g in check["grids"]],[3,3,2,2,2,2,2])
            for offset, journal in enumerate(journals):
                live = inspect(db,log,journal,daily,clock=lambda:now)
                self.assertEqual(result["fit_limits"],[
                    {k:fit[k] for k in ("training_sha256","trained_through_ms","vote_limits")}
                    for fit in live["fit_scores"]])
                grid = check["grids"][offset]
                self.assertEqual(grid["offset_bars"],offset)
                self.assertEqual(grid["windows"],live["matured"])
                self.assertEqual(grid["agents"],live["agents"])
                self.assertEqual(len(live["agents"]["ATLAS"]["omission_ranges"]),grid["windows"]-1)
                self.assertEqual(grid["class_counts"],live["class_counts"])

    def test_delayed_prices_pair_with_signal_training_and_never_select_a_grid(self):
        history = [{"open":100.} for _ in range(70)]
        history[55]["open"] = 200.  # i+1 is already in the past.
        history[62]["open"] = 101.
        history[63]["open"] = 98.
        # These exits double as the entry opens on two later windows.
        history[68]["open"] = history[62]["open"]
        history[69]["open"] = history[63]["open"]
        references = {"old":(1.,0.,0.),"new":(0.,0.,1.)}
        votes = {}
        for i in range(54,62):
            votes[i] = None, {"training_sha256":"old" if i==54 else "new",
                              "votes":[{"agent":"ATLAS","decision":"SHORT",
                                        "probabilities":{"SHORT":1.,"LONG":0.,"WAIT":0.}}]}
        q = timing_sensitivity(history,votes,references)
        a,b = q["grids"][:2]
        self.assertEqual(a["class_counts"],{"LONG":1,"SHORT":0,"WAIT":1})
        self.assertEqual(a["agents"]["ATLAS"]["frequency_brier"],0.)
        self.assertEqual(a["agents"]["ATLAS"]["brier"],2.)
        self.assertEqual(b["class_counts"]["SHORT"],1)
        self.assertEqual(b["agents"]["ATLAS"]["frequency_minus_model"],2.)
        self.assertEqual(q["sensitivity"]["ATLAS"],
                         {"complete_grids":7,"positive_grids":1,"min_improvement":-2.,"max_improvement":2.})
        self.assertIsNone(q["sensitivity"]["ORBIT"]["positive_grids"])
        votes[54][1]["votes"][0]["probabilities"] = None
        partial = timing_sensitivity(history,votes,references)
        self.assertEqual(partial["grids"][0]["agents"]["ATLAS"]["scored"],1)
        self.assertEqual(partial["sensitivity"]["ATLAS"]["complete_grids"],6)
        self.assertIsNone(partial["sensitivity"]["ATLAS"]["max_improvement"])
        empty = timing_sensitivity(history[:62],{},references)
        self.assertEqual(empty["sensitivity"]["ATLAS"]["complete_grids"],0)
