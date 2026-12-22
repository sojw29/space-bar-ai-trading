"""Check the workspace's historical metrics independently of its pooled score."""
import json
import unittest
from unittest.mock import patch

from agents.analysis_accounts import snapshot, snapshot_id
from agents.analysis_app import Research
from agents.analysis_evaluation import evaluate
from agents.paper_room_advisors import CLASSES, TRAIN_BARS, label, train

if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_observer import NOW
else:
    from test_paper_room_advisors import history
    from test_paper_room_observer import NOW


class ForecastEvaluationTests(unittest.TestCase):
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
                         brier=None,frequency_brier=None,positive_grids=None))
        self.assertEqual(result["agents"]["ATLAS"]["scored"],7)
        self.assertEqual(result["windows"],7)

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
