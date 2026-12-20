from copy import deepcopy
import unittest
from unittest.mock import patch

from agents import paper_room_advisors as frozen
from agents.paper_room_alignment import _compare_scores, _fit_pair, evaluate
from agents.paper_room_daily import DAY_BARS

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


class AlignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = history(frozen.TRAIN_BARS)
        cls.rows[101]["volume"] = 0.
        cls.panels, cls.fit = _fit_pair(cls.rows)

    def test_same_feature_rows_and_equivalent_optimizer_for_both_targets(self):
        def target(i, delay):
            move = self.rows[i+7+delay]["open"]/self.rows[i+1+delay]["open"] - 1
            return "LONG" if move > .0019 else "SHORT" if move < -.0019 else "WAIT"

        self.assertEqual(self.fit["windows"],1954)
        self.assertEqual(self.fit["changed_labels"],sum(target(i,0)!=target(i,1) for i in range(54,2008)))
        self.assertEqual(self.fit["samples"],{"ATLAS":1954,"ORBIT":1953,"ECHO":1954})
        self.assertNotEqual(self.panels["immediate"].training_sha256,self.panels["aligned"].training_sha256)
        for key,delay in (("immediate",0),("aligned",1)):
            for actual in self.panels[key].models:
                # The frozen optimizer sees exactly 1,954 candidate signals.
                # The test oracle derives both labels directly from the full set of opens.
                with patch.object(frozen,"label",lambda bars,i:target(i,delay)):
                    expected = frozen._fit(actual.name,self.rows[:-1])
                self.assertEqual(actual.observations,expected.observations)
                self.assertEqual(actual.trained_through_ms,self.rows[-1]["timestamp_ms"])
                for left,right in zip(actual.weights,expected.weights,strict=True):
                    for a,b in zip(left,right,strict=True):
                        self.assertAlmostEqual(a,b,delta=1e-12)

    def test_last_open_only_affects_the_aligned_target(self):
        rows = deepcopy(self.rows)
        self.assertEqual(frozen.label(rows,2008),"SHORT")
        rows[-1].update(open=rows[2009]["open"],high=rows[2009]["open"])
        self.assertEqual(frozen.label(rows,2008),"WAIT")
        panels,_ = _fit_pair(rows)
        self.assertEqual(panels["immediate"].models,self.panels["immediate"].models)
        for before,after in zip(panels["aligned"].models,self.panels["aligned"].models,strict=True):
            self.assertNotEqual(before.weights,after.weights)

    def test_daily_rollover_and_shared_rules_under_both_costs(self):
        rows = history(frozen.TRAIN_BARS+DAY_BARS+16)
        with patch("socket.socket",side_effect=AssertionError("network access")):
            result = evaluate(rows)
        self.assertEqual([fit["cutoff_ms"] for fit in result["fits"]],
                         [rows[i]["timestamp_ms"] for i in (2015,2303)])
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["strategy_approved"])
        self.assertFalse(result["independent_oos_verified"])
        self.assertEqual(result["screen"],"BLOCKED")
        self.assertIn("DELAYED_EXECUTION_BLOCKED",result["failures"])
        self.assertEqual(len(result["comparisons"]),7)
        self.assertEqual(sum(g["windows"] for g in result["comparisons"]),DAY_BARS+8)
        a,b = (result["arms"][key] for key in ("immediate","aligned"))
        for cost in ("base","double_cost"):
            self.assertEqual(a["delayed"]["scenarios"][cost]["rules"],b["delayed"]["scenarios"][cost]["rules"])
        for j,row in enumerate(result["comparisons"]):
            for name,delta in row["agents"].items():
                old,new = (arm["timing_sensitivity"]["grids"][j]["agents"][name] for arm in (a,b))
                self.assertEqual(delta["immediate_minus_aligned"],old["brier"]-new["brier"])
                self.assertEqual(delta["frequency_minus_aligned"],new["frequency_minus_model"])

    def test_no_pair_for_missing_predictions_or_unfinished_windows(self):
        rows = history(frozen.TRAIN_BARS+10)
        for row in rows:
            row["volume"] = 0.
        result = evaluate(rows)
        self.assertIn("INCOMPLETE_PAIRING",result["failures"])
        for row in result["comparisons"]:
            self.assertIsNone(row["agents"]["ORBIT"]["immediate_minus_aligned"])
        grid = result["arms"]["aligned"]["timing_sensitivity"]
        changed = deepcopy(grid)
        changed["grids"][0]["agents"]["ATLAS"]["frequency_brier"] += .1
        with self.assertRaisesRegex(ValueError,"UNPAIRED_REFERENCE"):
            _compare_scores(grid,changed)
        changed["grids"][1]["windows"] += 1
        with self.assertRaisesRegex(ValueError,"UNPAIRED_WINDOWS"):
            _compare_scores({"grids":grid["grids"][1:]},{"grids":changed["grids"][1:]})

    def test_reject_incomplete_or_gapped_training(self):
        with self.assertRaisesRegex(ValueError,"INVALID_HISTORY_LENGTH"):
            evaluate(self.rows)
        with self.assertRaisesRegex(ValueError,"INVALID_TRAINING_LENGTH"):
            _fit_pair(self.rows[:-1])
        with self.assertRaisesRegex(ValueError,"NONCONTIGUOUS"):
            evaluate(self.rows + history(1))
