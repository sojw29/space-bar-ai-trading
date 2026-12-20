"""Independent checks of the pooled journal's conditional mean bounds."""
from math import log, sqrt
from unittest import TestCase

from agents.paper_room_advisors import CLASSES, FEATURES
from agents.paper_room_uncertainty import gain_uncertainty


LONG, SHORT = (1.,0.,0.), (0.,1.,0.)


def sample(i,forecast=LONG,target="LONG",fit="a"):
    votes = [{"agent":name,"probabilities":dict(zip(CLASSES,forecast))} for name in FEATURES]
    # Next issue precedes resolution. Two issues later it is known.
    return i*7,i*7+8,{"votes":votes,"training_sha256":fit},target


class UncertaintyTests(TestCase):
    def test_unknown_outcomes_are_not_imputed_or_selectively_omitted(self):
        row = sample(0)
        for samples,expected,refs,status in [
            ([],0,{},"AWAITING_OUTCOME"),
            ([row],2,{"a":SHORT},"MISSING_WINDOWS"),
            ([row],1,None,"NO_REFERENCE"),
        ]:
            report = gain_uncertainty(samples,expected,refs)
            self.assertEqual(report["status"],status)
            self.assertIsNone(report["bounds"])
        row[2]["votes"][2]["probabilities"] = None
        report = gain_uncertainty([row,sample(1)],2,{"a":SHORT})
        self.assertEqual(report["status"],"INCOMPLETE_PROBABILITIES")
        self.assertIsNone(report["bounds"])

    def test_stream_order_is_strict_and_does_not_reset_with_a_new_fit(self):
        a,b,c = sample(0),sample(1),sample(2,fit="b")
        refs = {"a":SHORT,"b":LONG}
        self.assertEqual(gain_uncertainty([a,b,c],3,refs)["status"],"AVAILABLE")
        for bad in [(a[1],*c[1:]),(a[1]-1,*c[1:]),(c[1],*c[1:])]:
            report = gain_uncertainty([a,b,bad],3,refs)
            self.assertEqual(report["status"],"UNORDERED_OUTCOMES")
            self.assertIsNone(report["bounds"])

    def test_possible_targets_bound_one_observation_with_same_fit_baseline(self):
        ref,p = (.6,.1,.3),(.1,.2,.7)
        def loss(probs,outcome):
            return sum((x-int(k==outcome))**2 for x,k in zip(probs,CLASSES))
        values = {k:loss(ref,k)-loss(p,k) for k in CLASSES}
        for k in CLASSES:
            report = gain_uncertainty([sample(0,p,k)],1,{"a":ref})
            self.assertEqual(report["family_coverage"],.95)
            self.assertEqual((report["comparisons"],report["streams"]),(12,2))
            self.assertFalse(report["used_for_screen"] or report["used_for_book"])
            for band in report["bounds"].values():
                self.assertAlmostEqual(band["lower"],min(values.values()))
                self.assertAlmostEqual(band["observed"],values[k])
                self.assertAlmostEqual(band["upper"],max(values.values()))

    def test_equal_predictions_are_exact_even_if_the_observed_class_changes(self):
        rows = [sample(i,target=CLASSES[i%3]) for i in range(17)]
        result = gain_uncertainty(rows,len(rows),{"a":LONG})
        for band in result["bounds"].values():
            self.assertEqual(band,dict(lower=0.,observed=0.,upper=0.))

    def test_uneven_streams_use_observation_weights_and_two_sided_mixture(self):
        rows = [sample(i,target="LONG" if i%4<2 else "SHORT") for i in range(201)]
        # Every possible gain is +2, -2 or 0. The stream sums are 2 and 0.
        # Solve exp(S^2/(8*(1+n))) / sqrt(1+n) = 240 for each radius.
        radius = sum(sqrt(8*(1+n)*log(240*sqrt(1+n))) for n in (101,100))
        result = gain_uncertainty(rows,len(rows),{"a":SHORT})
        for band in result["bounds"].values():
            self.assertAlmostEqual(band["observed"],2/201)
            self.assertAlmostEqual(band["lower"],(2-radius)/201)
            self.assertAlmostEqual(band["upper"],(2+radius)/201)

    def test_first_nonconstant_forecast_sets_scale_once_per_stream(self):
        # Even stream starts with one zero-width range. All odd-stream
        # entries are identical to their reference and add no uncertainty.
        rows = [sample(0,SHORT),sample(1,SHORT),sample(2,(.5,.5,0.))]
        rows.extend(sample(i,SHORT if i%2 else LONG) for i in range(3,203))
        report = gain_uncertainty(rows,len(rows),{"a":SHORT})
        # First uncertain gain is 1.5 in [-.5,1.5], then 100 gains of 2.
        radius = sqrt(2*402*log(240*sqrt(402)))
        band = report["bounds"]["ECHO"]
        self.assertAlmostEqual(band["lower"],(201.5-radius)/203)
        self.assertAlmostEqual(band["upper"],201.5/203)
        self.assertGreater(band["lower"],0)
