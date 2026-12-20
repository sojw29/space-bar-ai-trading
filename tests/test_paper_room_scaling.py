from statistics import fmean, pstdev
import unittest
from unittest.mock import patch

from agents import paper_room_advisors as frozen
from agents.paper_room_daily import DAY_BARS
from agents.paper_room_delayed import historical
from agents.paper_room_scaling import _fit_pair, _standardized, evaluate

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


class ScalingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = history(frozen.TRAIN_BARS+DAY_BARS+16)
        cls.rows[101]["volume"] = 0.
        cls.training = cls.rows[:frozen.TRAIN_BARS]
        cls.panels, cls.fit = _fit_pair(cls.training)

    def test_training_statistics_and_folded_predictions_match_direct_transformation(self):
        original, scaled = self.panels["original"],self.panels["scaled"]
        self.assertEqual(original,frozen.train(self.training))
        self.assertNotEqual(original.training_sha256,scaled.training_sha256)
        self.assertEqual(self.fit["samples"],{"ATLAS":1955,"ORBIT":1954,"ECHO":1955})
        for model in scaled.models:
            extract = frozen.FEATURES[model.name]
            xs = [extract(self.training[i-54:i+1]) for i in range(54,2009)]
            columns = list(zip(*(x for x in xs if x is not None),strict=True))
            means = [fmean(c) for c in columns]
            scales = [pstdev(c) for c in columns]
            info = self.fit["transforms"][model.name]
            for i in range(3):
                self.assertAlmostEqual(info["means"][i],means[i],delta=1e-12)
                self.assertAlmostEqual(info["scales"][i],scales[i],delta=1e-12)
            def transform(window):
                x = extract(window)
                if x is not None:
                    return tuple((v-m)/s if s>=1e-8 else 0. for v,m,s in zip(x,means,scales))
            windows = [self.rows[i-54:i+1] for i in (2016,2040,2303)]
            with patch.dict(frozen.FEATURES,{model.name:transform}):
                direct = frozen._fit(model.name,self.training)
                forecasts = [direct.predict(window) for window in windows]
            for window, expected in zip(windows,forecasts):
                actual = model.predict(window)
                self.assertEqual(actual["decision"],expected["decision"])
                for side,p in expected["probabilities"].items():
                    self.assertAlmostEqual(actual["probabilities"][side],p,delta=1e-12)

    def test_empty_constant_and_nearly_constant_inputs(self):
        model, info = _standardized("ATLAS",[],1)
        self.assertFalse(model.weights)
        self.assertIsNone(info)
        data = [((2.,1.+1e-10*(i%2),i%2),i%2) for i in range(500)]
        model, info = _standardized("ATLAS",data,1)
        self.assertEqual(info["scales"],[0.,0.,.5])
        self.assertTrue(model.weights)
        for line in model.weights:
            self.assertEqual(line[1:3],(0.,0.))
        self.assertFalse(_standardized("ATLAS",data[:-1],1)[0].weights)

    def test_daily_control_is_original_replay_and_first_fit_has_no_future_inputs(self):
        with patch("socket.socket",side_effect=AssertionError("network access")):
            result = evaluate(self.rows)
        self.assertEqual(result["arms"]["original"],historical(self.rows))
        self.assertEqual(result["fits"][0],self.fit)
        self.assertEqual(result["fits"][1]["cutoff_ms"],self.rows[2303]["timestamp_ms"])
        self.assertNotEqual(result["fits"][1]["transforms"],self.fit["transforms"])
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["validated_edge"])
        self.assertFalse(result["strategy_approved"])
        self.assertEqual(result["screen"],"BLOCKED")
        self.assertIn("DELAYED_EXECUTION_BLOCKED",result["failures"])
        self.assertEqual(len(result["comparisons"]),7)
        for i,grid in enumerate(result["comparisons"]):
            for name,scores in grid["agents"].items():
                a,b = [arm["timing_sensitivity"]["grids"][i]["agents"][name]
                       for arm in result["arms"].values()]
                self.assertEqual(scores["original_minus_scaled"],a["brier"]-b["brier"])
                # The scorer subtracts the two loss sums before division.
                self.assertAlmostEqual(scores["frequency_minus_scaled"],
                                       b["frequency_brier"]-b["brier"],delta=1e-14)

    def test_missing_evidence_and_unfinished_outcomes_block_the_comparison(self):
        rows = history(frozen.TRAIN_BARS+10)
        for row in rows:
            row["volume"] = 0.
        result = evaluate(rows)
        self.assertIsNone(result["fits"][0]["transforms"]["ORBIT"])
        self.assertIn("INCOMPLETE_PAIRING",result["failures"])
        for grid in result["comparisons"]:
            self.assertIsNone(grid["agents"]["ORBIT"]["original_minus_scaled"])
        with self.assertRaisesRegex(ValueError,"INVALID_TRAINING_LENGTH"):
            _fit_pair(rows)
        with self.assertRaisesRegex(ValueError,"NONCONTIGUOUS"):
            evaluate(self.training+history(1))
