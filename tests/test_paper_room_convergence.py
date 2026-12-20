from dataclasses import replace
from math import fsum, log
import unittest
from unittest.mock import patch

from agents import paper_room_advisors as frozen
from agents import paper_room_convergence as study
from agents.paper_room_daily import DAY_BARS
from agents.paper_room_delayed import historical

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


class ConvergenceTests(unittest.TestCase):
    def test_every_gradient_component_matches_loss_by_finite_differences(self):
        samples = [((1.,i%3-.5,i/20.,1.-i%2),i%3) for i in range(40)]
        w = [(i-4)/13 for i in range(12)]
        def loss(v):
            weights = [v[i:i+4] for i in range(0,12,4)]
            total = -fsum(log(frozen._probabilities(weights,x)[target]) for x,target in samples)
            return total/len(samples)+.5*frozen.SHRINKAGE*fsum(z*z for row in weights for z in row[1:])
        value,gradient = study._loss_gradient(w,samples)
        self.assertAlmostEqual(value,loss(w),delta=1e-13)
        for i,actual in enumerate(gradient):
            plus,minus = w.copy(),w.copy()
            plus[i] += 1e-5
            minus[i] -= 1e-5
            self.assertAlmostEqual(actual,(loss(plus)-loss(minus))/2e-5,delta=1e-9)
        with self.assertRaisesRegex(ValueError,"NONFINITE_OBJECTIVE"):
            study._loss_gradient([float("nan")]*12,samples)

    def test_constant_inputs_recover_frequencies_and_ignore_common_intercept_shift(self):
        samples = [((1.,2.,0.,-1.),i%10 if i%10<2 else 2) for i in range(500)]
        for shift in (0.,1000.):
            control = frozen.Advisor("ATLAS",((shift,0.,0.,0.),)*3,500,1)
            fit,info = study._refine(control,samples)
            self.assertEqual(info["status"],"CONVERGED")
            self.assertLess(info["final_loss"],info["initial_loss"])
            self.assertLessEqual(info["final_gradient_max"],1e-7)
            for p,q in zip(frozen._probabilities(fit.weights,samples[0][0]),(.1,.1,.8),strict=True):
                self.assertAlmostEqual(p,q,delta=1e-7)
            self.assertLess(max(abs(v) for row in fit.weights for v in row[1:]),1e-5)

    def test_no_partial_weights_on_missing_class_or_iteration_failure(self):
        control = frozen.Advisor("ATLAS",((0.,)*4,)*3,500,1)
        samples = [((1.,i%2,0.,1.),i%2) for i in range(500)]
        fit,info = study._refine(control,samples)
        self.assertFalse(fit.weights)
        self.assertEqual(info["status"],"ABSENT_CLASS")
        self.assertEqual(study._refine(replace(control,weights=()),samples)[1]["status"],"NO_CONTROL_FIT")
        with self.assertRaisesRegex(ValueError,"UNPAIRED_TRAINING"):
            study._refine(control,samples[:-1])
        samples[-1] = (samples[-1][0],2)
        with patch.object(study,"MAX_STEPS",0):
            fit,info = study._refine(control,samples)
            self.assertFalse(fit.weights)
            self.assertEqual(info["status"],"NOT_CONVERGED")

    def test_rare_classes_and_exhausted_line_search(self):
        x = (1.,0.,0.,0.)
        samples = [(x,0),(x,1)]+[(x,2)]*1953
        control = frozen.Advisor("ECHO",((0.,)*4,)*3,len(samples),1)
        fit,info = study._refine(control,samples)
        self.assertEqual(info["status"],"CONVERGED")
        for p,n in zip(frozen._probabilities(fit.weights,x),(1,1,1953),strict=True):
            self.assertAlmostEqual(p,n/len(samples),delta=1e-7)
        # A constant objective with an inconsistent gradient must fail closed.
        with patch.object(study,"_loss_gradient",return_value=(1.,[1.]*12)) as loss:
            fit,info = study._refine(control,samples)
        self.assertEqual(loss.call_count,1+24)
        self.assertFalse(fit.weights)
        self.assertEqual(info["status"],"NOT_CONVERGED")

    def test_exact_control_rollover_and_exclusion_of_future_rows(self):
        rows = history(frozen.TRAIN_BARS+DAY_BARS+16)
        rows[103]["volume"] = 0.
        with patch("socket.socket",side_effect=AssertionError("network access")):
            result = study.evaluate(rows)
        self.assertEqual(result["arms"]["original"],historical(rows))
        self.assertEqual(len(result["fits"]),2)
        self.assertEqual(result["fits"][1]["cutoff_ms"],rows[2303]["timestamp_ms"])
        self.assertEqual(result["fits"][0]["traders"]["ORBIT"]["samples"],1954)
        rows[-1]["volume"] = 934.
        rows[2016]["volume"] = 0.
        pair,first = study._fit_pair(rows[:2016])
        self.assertEqual(first,result["fits"][0])
        self.assertEqual(pair["original"],frozen.train(rows[:2016]))
        self.assertNotEqual(pair["original"].training_sha256,pair["refined"].training_sha256)
        for fit in result["fits"]:
            for item in fit["traders"].values():
                self.assertEqual(item["status"],"CONVERGED")
                self.assertLessEqual(item["final_loss"],item["initial_loss"])
        self.assertEqual(len(result["comparisons"]),7)
        for j,grid in enumerate(result["comparisons"]):
            for name,comparison in grid["agents"].items():
                a,b = [arm["timing_sensitivity"]["grids"][j]["agents"][name]
                       for arm in result["arms"].values()]
                self.assertEqual(comparison["original_minus_refined"],a["brier"]-b["brier"])
                self.assertAlmostEqual(comparison["frequency_minus_refined"],
                                       b["frequency_brier"]-b["brier"],delta=1e-14)
        self.assertEqual(result["screen"],"BLOCKED")
        self.assertIn("DELAYED_EXECUTION_BLOCKED",result["failures"])
        for key in ("orders_enabled","live_trading_approved","validated_edge","independent_oos_verified",
                    "observed_forecasts","strategy_approved"):
            self.assertFalse(result[key])

    def test_unscored_or_incomplete_fit_blocks_screen(self):
        rows = history(frozen.TRAIN_BARS+1)
        for row in rows:
            row["volume"] = 0.
        result = study.evaluate(rows)
        self.assertEqual(result["fits"][0]["traders"]["ORBIT"]["status"],"NO_CONTROL_FIT")
        self.assertIn("INCOMPLETE_OPTIMIZATION",result["failures"])
        self.assertIn("INCOMPLETE_PAIRING",result["failures"])
        self.assertEqual(result["screen"],"BLOCKED")
        with self.assertRaisesRegex(ValueError,"INVALID_TRAINING_LENGTH"):
            study._fit_pair(rows)
        with self.assertRaisesRegex(ValueError,"NONCONTIGUOUS"):
            study.evaluate(rows[:-1]+rows[:1])
