"""Local V26 prediction selection over scored six-candle BTC windows."""
from copy import deepcopy
from unittest import TestCase

from agents.analysis_audit import recorded
from agents.analysis_submission_patterns import summarize
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_audit_history import _committee, _grade
    from .test_paper_room_review_memory import candles, report
else:
    from test_paper_room_audit_history import _committee, _grade
    from test_paper_room_review_memory import candles, report


class SubmissionPatternsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Five independently calculated submissions, including a same-bar pair.
        bars, events = candles(76), []
        for n in (55, 61, 62, 62, 67):
            _committee(events, report(bars[:n]))
        _grade(events, report(bars))
        cls.scores = recorded(events)

    def test_touching_windows_survive_while_one_candle_overlap_and_duplicate_do_not(self):
        scores = deepcopy(self.scores)
        before = deepcopy(scores)
        result = summarize(scores, "UP", "ATLAS")
        samples = result.pop("samples")
        self.assertEqual(result, dict(same=5, other=0, neutral=0, duplicates=1, overlaps=1))
        self.assertEqual([s["seq"] for s in samples], [10, 4, 2])
        self.assertTrue(all(s["hit"] is True for s in samples))
        self.assertEqual([s["start_ms"] for s in samples[:-1]], [s["end_ms"] for s in samples[1:]])
        self.assertEqual(samples[0], dict(seq=10, audit_seq=11, start_ms=scores[-1]["start_ms"],
                                        end_ms=scores[-1]["end_ms"], direction="LONG",
                                        change_pct=scores[-1]["change_pct"], hit=True))
        self.assertEqual(scores, before)

    def test_neutral_skipped_before_overlap_and_wrong_group_or_regime_never_used(self):
        # ORBIT had supporting volume only in the first window.
        others = [dict(self.scores[0], kind=k) for k in ("RESEARCH", "REVISE", "REVIEW")]
        result = summarize([*others, *self.scores], "UP", "ORBIT")
        self.assertEqual([s["seq"] for s in result.pop("samples")], [2])
        self.assertEqual(result, dict(same=5, other=0, neutral=4, duplicates=0, overlaps=0))
        for role in ("QUANT", "APEX"):
            self.assertEqual(summarize(self.scores, "UP", role),
                             dict(same=5, other=0, neutral=5, duplicates=0, overlaps=0, samples=[]))
        self.assertEqual(summarize(self.scores, "DOWN", "ATLAS"),
                         dict(same=0, other=5, neutral=0, duplicates=0, overlaps=0, samples=[]))
        self.assertEqual(summarize([], "RANGE", "PULSE"),
                         dict(same=0, other=0, neutral=0, duplicates=0, overlaps=0, samples=[]))

    def test_newer_publication_beats_later_grading_and_same_timestamp_uses_sequence(self):
        first, second = deepcopy(self.scores[2:4])
        self.assertEqual(first["published_ms"], second["published_ms"])
        first.update(recorded_ms=second["recorded_ms"]+I, audit_seq=12)
        for pair in ([second, first], [first, second]):
            for role in ("ATLAS", "PULSE"):
                selected = summarize(pair, "UP", role)
                self.assertEqual(selected["duplicates"], 1)
                self.assertEqual([(s["seq"], s["audit_seq"]) for s in selected["samples"]], [(8, 11)])
        second["published_ms"] += 1
        self.assertEqual(summarize([second, first], "UP", "ATLAS")["samples"][0]["seq"], 8)

    def test_a_recent_hit_excludes_older_overlapping_miss_and_flat_is_a_miss(self):
        # The final prices are set before grading. Forecasts are recomputed
        # from the original signal windows and use no future values.
        bars, events = candles(70), []
        for index, price in ((61, bars[56]["open"]-.01), (68, bars[63]["open"])):
            bars[index].update(open=price, high=price, low=price, close=price)
        for n in (55, 56, 62):
            _committee(events, report(bars[:n]))
        _grade(events, report(bars))
        scores = recorded(events)
        self.assertFalse(scores[0]["rows"][0]["hit"])
        result = summarize(scores, "UP", "ATLAS")
        self.assertEqual(result["overlaps"], 1)
        self.assertEqual([(s["seq"], s["hit"]) for s in result["samples"]], [(6, False), (4, True)])
        flat = result["samples"][0]
        self.assertEqual((flat["seq"], flat["change_pct"], flat["hit"]), (6, 0, False))
        # Even a change within the archive's price tolerance cannot turn a
        # flat window into a directional hit.
        scores[2]["change_pct"] = 1e-14
        scores[2]["rows"][0]["hit"] = True
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            summarize(scores, "UP", "ATLAS")

    def test_falling_price_rewards_a_short_and_marks_errors_and_abstentions_neutral(self):
        bars, events = candles(64), []
        for bar in bars:
            bar.update(open=200-bar["open"], close=200-bar["close"],
                       high=200-bar["low"], low=200-bar["high"])
        _committee(events, report(bars[:55]))
        _grade(events, report(bars))
        scores = recorded(events)
        sample, = summarize(scores, "DOWN", "ATLAS")["samples"]
        self.assertEqual((sample["direction"], sample["hit"]), ("SHORT", True))
        self.assertLess(sample["change_pct"], 0)
        for status in ("ERROR", "INSUFFICIENT"):
            inputs = deepcopy(scores)
            inputs[0]["rows"][1].update(status=status, direction="WAIT", hit=None)
            self.assertEqual(summarize(inputs, "DOWN", "ORBIT")["neutral"], 1)

    def test_reject_invalid_member_side_price_or_grade_even_in_excluded_window(self):
        for bad in ("ALL", "MEMORY", "UNKNOWN", "atlas", None):
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                summarize(self.scores, "UP", bad)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            summarize([], "BULL", "ATLAS")
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            summarize([self.scores[0], self.scores[0]], "UP", "ATLAS")
        for change in (lambda r: r.update(status="ELIGIBLE"), lambda r: r.update(source="CSV"),
                       lambda r: r.update(change_pct=float("nan")), lambda r: r.update(close=r["open"]),
                       lambda r: r.update(end_ms=r["end_ms"]+I), lambda r: r.update(seq=True),
                       lambda r: r["rows"][0].update(agent="APEX"), lambda r: r["rows"].pop(),
                       lambda r: r["rows"][0].update(status="INSUFFICIENT"),
                       lambda r: r["rows"][0].update(direction="SHORT"),
                       lambda r: r["rows"][0].update(hit=1)):
            scores = deepcopy(self.scores)
            change(scores[2])
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                summarize(scores, "UP", "ATLAS")
