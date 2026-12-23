"""Check the workspace's historical metrics independently of its pooled score."""
from collections import Counter
import json
import unittest
from unittest.mock import patch

from agents.analysis_accounts import snapshot, snapshot_id
from agents.analysis_app import Research
from agents.analysis_evaluation import _ballot, _record_review, _review_summary, _vote_outcomes, evaluate
from agents.paper_room import replay
from agents.paper_room_advisors import CLASSES, TRAIN_BARS, label, train
from agents.paper_room_delayed import historical
from agents.paper_room_vote_bounds import joint_vote_limits

if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_observer import NOW
else:
    from test_paper_room_advisors import history
    from test_paper_room_observer import NOW


class ForecastEvaluationTests(unittest.TestCase):
    def test_review_counts_match_verified_replay_by_decision_time(self):
        rows = history(TRAIN_BARS+288+24)
        result = evaluate(rows,now=NOW)
        meetings = []
        steps = replay(rows[TRAIN_BARS-54:],trace=True)["timeline"]
        for i,step in enumerate(steps,TRAIN_BARS):
            if (i-TRAIN_BARS)%288==0:
                panel = train(rows[i-TRAIN_BARS:i])
            rule = step["meeting"]
            votes = panel.discuss(rows[i-54:i+1],rule["verdict"],rule["analysis"]["commander"]["risk_veto"])
            meetings.append((step["bar_open_ms"],rule,votes))
        self.assertNotIn("peer_reviews",json.dumps(result))
        for scope in [result,*result["periods"]]:
            tally = scope["meeting_review"]
            expected = Counter()
            for i,(stamp,rule,discussion) in enumerate(meetings,TRAIN_BARS):
                if not scope["first_close_ms"] <= stamp+300000 <= scope["last_close_ms"]:
                    continue
                side = rule["verdict"]
                if side=="WAIT":
                    expected[rule["review"]] += 1
                    continue
                reason = discussion["reason"]
                if reason=="NO_CONFIRMATION":
                    reason = "ONE_SUPPORT" if any(v["decision"]==side for v in discussion["votes"]) else "ZERO_SUPPORT"
                expected[side,reason,label(rows,i+1)] += 1
                period = result["periods"][(i-TRAIN_BARS)//288]
                expected[side,"excluded"] += side in period["excluded_consensus"]
            self.assertEqual(tally["stops"],{k:expected[k] for k in tally["stops"]})
            n = sum(tally["stops"].values())
            for side,item in tally["proposals"].items():
                self.assertEqual(item["excluded"],expected[side,"excluded"])
                for reason,row in item["reviews"].items():
                    self.assertEqual(row,{k:expected[side,reason,k] for k in CLASSES})
                    n += sum(row.values())
            self.assertEqual(n,scope["windows"])

    def test_review_preserves_veto_precedence_and_separates_bound_from_reason(self):
        counts = Counter()
        agents = ("ATLAS","ORBIT","ECHO","PULSE","QUANT","APEX")
        def record(votes,reason,excluded=False):
            rule = dict(verdict="LONG",review="CONSENSUS",analysis=dict(
                commander=dict(risk_veto=False,decision="LONG",long_votes=3,short_votes=0),
                agents=[dict(agent=name,decision="LONG" if i<3 else "WAIT") for i,name in enumerate(agents)]))
            discussion = dict(reason=reason,decision="LONG" if reason=="CONFIRMED" else "WAIT",
                              votes=[dict(decision=v) for v in votes])
            _record_review(counts,rule,discussion,["LONG"] if excluded else [],"SHORT")
        record(["WAIT"]*3,"NO_CONFIRMATION",True)
        record(["LONG","WAIT","WAIT"],"NO_CONFIRMATION",True)
        record(["LONG","LONG","WAIT"],"CONFIRMED")
        record(["LONG","LONG","SHORT"],"DISAGREEMENT")
        record(["LONG","SHORT","WAIT"],"INCOMPLETE_EVIDENCE",True)
        item = _review_summary(counts,{"SHORT":5})["proposals"]["LONG"]
        self.assertEqual(item["excluded"],3)
        self.assertEqual([row["SHORT"] for row in item["reviews"].values()],[1]*5)
        with self.assertRaisesRegex(ValueError,"FORECAST_PROPOSAL_OUTCOME_MISMATCH"):
            _review_summary(counts,{"LONG":5})
        with self.assertRaisesRegex(ValueError,"FORECAST_SUPPORT_BOUND_MISMATCH"):
            record(["LONG","LONG","WAIT"],"CONFIRMED",True)

    def test_meeting_evidence_cannot_be_shifted_or_relabelled(self):
        rows = history(TRAIN_BARS+15)
        steps = replay(rows[TRAIN_BARS-54:],trace=True)["timeline"]
        steps[0]["meeting"],steps[1]["meeting"] = steps[1]["meeting"],steps[0]["meeting"]
        with patch("agents.analysis_evaluation.replay",return_value=dict(timeline=steps)):
            with self.assertRaisesRegex(ValueError,"INVALID_RULE_SCOPE"):
                evaluate(rows,now=NOW)
            steps[0]["meeting"] = dict(steps[1]["meeting"],review="UNKNOWN")
            with self.assertRaisesRegex(ValueError,"INVALID_RULE_REVIEW"):
                evaluate(rows,now=NOW)

    def test_pooled_losses_match_direct_scoring_despite_uneven_grids(self):
        rows = history(TRAIN_BARS+24)
        with patch("socket.socket",side_effect=AssertionError("network")):
            result = evaluate(rows,now=NOW)
        self.assertEqual([g["windows"] for g in result["offsets"]],[3,3,2,2,2,2,2])
        self.assertEqual(sum(result["outcomes"].values()),16)
        self.assertEqual(result["last_close_ms"],rows[-8]["timestamp_ms"])
        self.assertEqual(result["first_close_ms"],rows[TRAIN_BARS+1]["timestamp_ms"])
        self.assertEqual(result["pending"],8)
        self.assertTrue(result["historical_only"])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"] or result["validated_edge"])
        self.assertNotIn("weights",json.dumps(result,allow_nan=False))
        seed = rows[:TRAIN_BARS]
        classes = [label(seed,i+1) for i in range(54,len(seed)-8)]
        reference = {k:classes.count(k)/len(classes) for k in CLASSES}
        for model in train(seed).models:
            hits = directional = loss = benchmark = 0
            for i in range(TRAIN_BARS,len(rows)-8):
                vote = model.predict(rows[i-54:i+1])
                target = label(rows,i+1)
                directional += vote["decision"]!="WAIT"
                hits += 1
                loss += sum((vote["probabilities"][k]-int(target==k))**2 for k in CLASSES)
                benchmark += sum((reference[k]-int(target==k))**2 for k in CLASSES)
            score = result["agents"][model.name]
            self.assertEqual(score["scored"],hits)
            self.assertEqual(score["directional"],directional)
            self.assertAlmostEqual(score["brier"],loss/hits)
            self.assertAlmostEqual(score["frequency_brier"],benchmark/hits)

    def test_missing_probabilities_are_not_neutral_votes_or_zero_error(self):
        rows = history(TRAIN_BARS+15)
        for r in rows[TRAIN_BARS:]:
            r["volume"] = 0.
        result = evaluate(rows,now=NOW)
        self.assertEqual(result["agents"]["ORBIT"],dict(scored=0,directional=0,
                         brier=None,frequency_brier=None,positive_grids=None,class_errors=None,
                         vote_outcomes=None))
        self.assertEqual(result["agents"]["ATLAS"]["scored"],7)
        self.assertEqual(result["windows"],7)
        score = result["periods"][0]["agents"]["ORBIT"]
        self.assertEqual(score["reasons"],{"MISSING_FEATURE":7})
        self.assertIsNone(score["vote_outcomes"])
        self.assertIsNone(score["class_errors"])
        for direction in score["directions"].values():
            self.assertIsNone(direction["peak_probability"])
            self.assertIsNone(direction["peak_lead"])
            self.assertIsNotNone(direction["bound"])
            self.assertEqual(direction["votes"],0)
        self.assertIsNone(score["brier"])
        self.assertIsNone(score["frequency_brier"])

    def test_scores_and_reasons_use_issuance_fit_and_mature_outcomes(self):
        rows = history(TRAIN_BARS+288+13)
        rows[TRAIN_BARS+290]["volume"] = 0.
        result = evaluate(rows,now=NOW)
        first, second = result["periods"]
        self.assertEqual([first["windows"],second["windows"]],[288,5])
        self.assertEqual(first["last_close_ms"],rows[TRAIN_BARS+288]["timestamp_ms"])
        self.assertEqual(second["last_close_ms"],result["last_close_ms"])
        self.assertEqual(second["agents"]["ORBIT"]["scored"],4)
        for j, period in enumerate(result["periods"]):
            start = TRAIN_BARS+288*j
            seed = rows[start-TRAIN_BARS:start]
            model_set = train(seed)
            self.assertEqual(period["trained_through_ms"],seed[-1]["timestamp_ms"])
            self.assertEqual(period["first_close_ms"],rows[start+1]["timestamp_ms"])
            limits = joint_vote_limits(model_set)
            self.assertEqual(period["excluded_consensus"],limits["excluded_consensus"])
            labels = Counter(label(seed,k+1) for k in range(54,len(seed)-8))
            ref = {k:labels[k]/sum(labels.values()) for k in CLASSES}
            indices = range(start,start+period["windows"])
            outcomes = Counter(label(rows,i+1) for i in indices)
            self.assertEqual(period["outcomes"],{k:outcomes[k] for k in CLASSES})
            for model in model_set.models:
                votes = [model.predict(rows[i-54:i+1]) for i in indices]
                agent = period["agents"][model.name]
                self.assertEqual(agent["reasons"],Counter(v["reason"] for v in votes))
                table = agent["vote_outcomes"]
                expected = Counter()
                for index,vote in zip(indices,votes):
                    probabilities = vote["probabilities"]
                    if probabilities is None:
                        continue
                    kind = vote["decision"]
                    if kind=="WAIT":
                        winner = max(CLASSES,key=probabilities.get)
                        kind = "NEUTRAL_CLASS" if winner=="WAIT" else "WEAK_"+winner
                    expected[kind,label(rows,index+1)] += 1
                for kind,row in table["rows"].items():
                    self.assertEqual(row,{k:expected[kind,k] for k in CLASSES})
                self.assertEqual(sum(table["shortfalls"].values()),agent["reasons"].get("WEAK_MARGIN",0))
                scores = [(v["probabilities"],label(rows,i+1)) for i,v in zip(indices,votes)
                          if v["probabilities"] is not None]
                self.assertEqual(agent["scored"],len(scores))
                for k in CLASSES:
                    detail = agent["class_errors"][k]
                    self.assertAlmostEqual(detail["mean_reference"],ref[k])
                    self.assertAlmostEqual(detail["mean_probability"],sum(p[k] for p,_ in scores)/len(scores))
                    self.assertAlmostEqual(detail["observed_frequency"],sum(t==k for _,t in scores)/len(scores))
                    self.assertAlmostEqual(detail["brier"],sum((p[k]-(t==k))**2 for p,t in scores)/len(scores))
                    self.assertAlmostEqual(detail["frequency_brier"],sum((ref[k]-(t==k))**2 for _,t in scores)/len(scores))
                for side in ("LONG","SHORT"):
                    direction = agent["directions"][side]
                    self.assertEqual(direction["bound"],limits["bounds"][model.name][side])
                    self.assertEqual(direction["votes"],sum(v["decision"]==side for v in votes))
                    self.assertEqual(direction["peak_probability"],max(p[side] for p,_ in scores))
                    leads = [min(p[side]-p[k] for k in CLASSES if k!=side) for p,_ in scores]
                    self.assertEqual(direction["peak_lead"],max(leads))
                self.assertEqual(agent["directional"],sum(v["decision"]!="WAIT" for v in votes))
                self.assertAlmostEqual(agent["brier"],sum((p[k]-int(k==t))**2
                                       for p,t in scores for k in CLASSES)/len(scores))
                self.assertAlmostEqual(agent["frequency_brier"],sum((ref[k]-int(k==t))**2
                                       for _,t in scores for k in CLASSES)/len(scores))

        for name, agent in result["agents"].items():
            table = agent["vote_outcomes"]
            parts = [p["agents"][name]["vote_outcomes"] for p in result["periods"]]
            for kind,row in table["rows"].items():
                for side,number in row.items():
                    self.assertEqual(number,sum(t["rows"][kind][side] for t in parts))
            for key,value in table["shortfalls"].items():
                self.assertEqual(value,sum(t["shortfalls"][key] for t in parts))
            for side, detail in agent["class_errors"].items():
                for field, value in detail.items():
                    expected = sum(p["agents"][name]["class_errors"][side][field] *
                                   p["agents"][name]["scored"] for p in (first,second))/agent["scored"]
                    self.assertAlmostEqual(value, expected)
            for field in ("brier","frequency_brier"):
                self.assertAlmostEqual(sum(row[field] for row in agent["class_errors"].values()),agent[field])

    def test_weak_votes_distinguish_unrounded_thresholds_and_stable_tie_order(self):
        cases = [
            (.48,.27,.25,"WEAK_LONG","probability_only"),
            (.46,.50,.04,"WEAK_SHORT","lead_only"),
            (.44,.44,.12,"WEAK_LONG","both"),
            (.40,.20,.40,"WEAK_LONG","both"),
        ]
        for up,down,flat,kind,reason in cases:
            vote = dict(reason="WEAK_MARGIN",decision="WAIT",
                        probabilities=dict(WAIT=flat,SHORT=down,LONG=up))
            self.assertEqual(_ballot(vote),(kind,reason))
        vote["probabilities"] = dict(LONG=.55,SHORT=.35,WAIT=.10)
        with self.assertRaisesRegex(ValueError,"FORECAST_ABSTENTION_MISMATCH"):
            _ballot(vote)

    def test_equal_ballot_totals_cannot_hide_wrong_outcomes_or_missing_shortfalls(self):
        agent = dict(scored=1,directional=0,class_errors={
            side:dict(observed_frequency=float(side=="LONG")) for side in CLASSES})
        counts = Counter({("WEAK_LONG","SHORT"):1,"both":1})
        with self.assertRaisesRegex(ValueError,"FORECAST_BALLOT_OUTCOME_MISMATCH"):
            _vote_outcomes(agent,counts)
        with self.assertRaisesRegex(ValueError,"FORECAST_BALLOT_MISMATCH"):
            _vote_outcomes(agent,Counter({("WEAK_SHORT","LONG"):1}))

    def test_score_equivalence_alone_cannot_hide_conflicting_class_means(self):
        rows = history(TRAIN_BARS+15)
        run = historical(rows)
        profile = run["timing_sensitivity"]["grids"][3]["agents"]["ORBIT"]["forecast_profile"]
        for field in ("mean_reference","mean_probabilities","observed_frequencies"):
            with self.subTest(field=field), patch("agents.analysis_evaluation.historical",return_value=run), \
                    patch.dict(profile[field], LONG=.125, SHORT=.875, WAIT=0.):
                with self.assertRaisesRegex(ValueError,"FORECAST_CLASS_MEAN_MISMATCH"):
                    evaluate(rows,now=NOW)

    def test_pending_only_fit_has_no_score_and_cannot_shift_the_cutoff(self):
        rows = history(TRAIN_BARS+288+7)
        result = evaluate(rows,now=NOW)
        self.assertEqual(result["daily_fits"],2)
        only, = result["periods"]
        self.assertEqual(only["windows"],287)
        self.assertEqual(only["last_close_ms"],rows[-8]["timestamp_ms"])

    def test_one_class_fit_is_not_a_neutral_prediction(self):
        rows = history(TRAIN_BARS+15)
        for bar in rows:
            bar.update(open=100.,low=99.,high=101.,close=100.)
        agents = evaluate(rows,now=NOW)["periods"][0]["agents"]
        for agent in agents.values():
            self.assertEqual(agent["reasons"],{"INSUFFICIENT_TRAINING":7})
            self.assertIsNone(agent["vote_outcomes"])
            self.assertIsNone(agent["class_errors"])
            self.assertEqual(agent["scored"],0)
            for d in agent["directions"].values():
                self.assertEqual(d,dict(bound=None,peak_probability=None,peak_lead=None,votes=0))

    def test_impossible_probability_or_lead_blocks_historical_diagnostics(self):
        rows = history(TRAIN_BARS+15)
        panel = train(rows[:TRAIN_BARS])
        vote = panel.models[0].predict(rows[TRAIN_BARS-54:TRAIN_BARS+1])
        side = max(vote["probabilities"],key=vote["probabilities"].get)
        self.assertIn(side, ("LONG","SHORT"))
        for key in ("probability_bp","lead_bp"):
            with self.subTest(key=key):
                limits = joint_vote_limits(panel)
                limits["bounds"]["ATLAS"][side][key] = 0
                with patch("agents.analysis_evaluation.joint_vote_limits",return_value=limits):
                    with self.assertRaisesRegex(ValueError,"FORECAST_BOUND_MISMATCH"):
                        evaluate(rows,now=NOW)

    def test_conflicting_original_replay_cannot_be_displayed(self):
        rows = history(TRAIN_BARS+15)
        report = historical(rows)
        with patch("agents.analysis_evaluation.historical",return_value=report):
            grid = report["timing_sensitivity"]["grids"][0]
            grid["class_counts"]["WAIT"] += 1
            with self.assertRaisesRegex(ValueError,"FORECAST_OUTCOME_MISMATCH"):
                evaluate(rows,now=NOW)
            grid["class_counts"]["WAIT"] -= 1
            grid["agents"]["ECHO"]["brier"] += .01
            with self.assertRaisesRegex(ValueError,"FORECAST_SCORE_MISMATCH"):
                evaluate(rows,now=NOW)
            report["fit_limits"][0]["trained_through_ms"] += 300000
            with self.assertRaisesRegex(ValueError,"INVALID_FIT_WINDOW"):
                evaluate(rows,now=NOW)

    def test_input_checks_and_snapshot_binding(self):
        with self.assertRaisesRegex(ValueError,"INVALID_HISTORY_LENGTH"):
            evaluate(history(TRAIN_BARS+14),now=NOW)
        rows = history(TRAIN_BARS+15)
        changed = [dict(row) for row in rows]
        changed[0]["volume"] += 1
        with self.assertRaisesRegex(ValueError,"EVALUATION_HISTORY_CONFLICT"):
            Research(rows[:TRAIN_BARS],evaluation=changed,clock=lambda:NOW)
        app = Research(rows[:TRAIN_BARS],evaluation=rows,clock=lambda:NOW)
        report = app.report()
        self.assertEqual(snapshot(report)["evaluation_digest"],app.evaluation["input_sha256"])
        self.assertNotEqual(snapshot_id(snapshot(report)),
                            snapshot_id(snapshot(dict(report,evaluation=None))))
        self.assertEqual(app.trials[0]["checks"]["checked_bars"],TRAIN_BARS-54)
        self.assertEqual(report["market"]["model_check"]["status"],"NOT_REQUESTED")
