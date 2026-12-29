"""Review only after an intact first round, including genuine abstentions and failures."""
from copy import deepcopy
import json
from subprocess import TimeoutExpired
import unittest
from unittest.mock import patch

from agents.analysis_team import Agent, calculate, first_round, frame, identity
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


def _round(bars=None, compute=calculate, **changes):
    data = report(candles() if bars is None else bars)
    data.update(changes)
    return first_round(frame(data), compute)


def _by_name(opinions):
    return {row["agent"]: row for row in opinions}


def _rehash(row):
    row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})


class TeamReviewTests(unittest.TestCase):
    def checked(self, opinions, expected):
        original = deepcopy(opinions)
        result = review(opinions)
        self.assertEqual(opinions, original)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        self.assertEqual(result["decision"], expected)
        self.assertEqual(tuple(result["votes"]), tuple(ROLES))
        self.assertTrue(result["invalid_if"])
        self.assertRegex(result["reason"], "[가-힣]")
        self.assertTrue(result["paper_only"])
        self.assertTrue(result["entry_blocked"])
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["used_for_book"])
        return result

    def test_asks_and_answers_reference_the_original_evidence_after_all_submissions(self):
        opinions = _round()
        rows = _by_name(opinions)
        result = self.checked(opinions, "MORE_ANALYSIS")
        self.assertEqual(review(list(reversed(opinions))), result)
        self.assertFalse(result["shield_veto"])
        self.assertEqual(result["votes"]["CHART"], "LONG")
        self.assertEqual(result["votes"]["STRATEGY"], "WAIT")
        self.assertTrue({"ATLAS", "CHART", "DEVIL", "QUANT", "STRATEGY"} <= set(result["families"]["PRICE"]))
        self.assertNotIn("WHALE", sum(result["families"].values(), []))
        self.assertEqual(result["missing"]["WHALE"], rows["WHALE"]["missing"])
        turns = result["exchanges"]
        self.assertEqual([(t["speaker"], t["target"]) for t in turns[::2]],
                         [("DEVIL", "CHART"), ("ATLAS", "FLOW"), ("ATLAS", "SHIELD")])
        for question, reply in zip(turns[::2], turns[1::2], strict=True):
            target = rows[question["target"]]
            self.assertEqual(question["reference"], target["opinion_id"])
            self.assertEqual(reply["reference"], target["opinion_id"])
            self.assertEqual(reply["speaker"], question["target"])
            self.assertEqual(reply["target"], question["speaker"])
            self.assertIn(target["evidence"][0], question["text"])
            self.assertIn(target["invalid_if"][0], reply["text"])
        self.assertIn(rows["DEVIL"]["evidence"][-1], turns[0]["text"])
        self.assertIn(rows["CHART"]["counter"][0], turns[0]["text"])
        neutral = self.checked(_round(flat()), "WAIT")
        self.assertNotEqual(neutral["exchanges"][0]["text"], turns[0]["text"])

    def test_duplicate_missing_or_malformed_last_row_cannot_open_discussion(self):
        opinions = _round()
        with patch.object(Agent, "question", side_effect=AssertionError("premature discussion")):
            for invalid in ([], opinions[:-1], opinions + [opinions[0]], opinions[:-1] + [opinions[0]]):
                with self.assertRaises(ValueError):
                    review(invalid)
            bad = deepcopy(opinions)
            bad[-1]["summary"] = "수정된 문구"
            with self.assertRaisesRegex(ValueError, "OPINION_CHANGED"):
                review(bad)
            for key, value in (
                ("agent_id", "organization:ATLAS"), ("agent", "COMMANDER"), ("source", "CSV"),
                ("asof_ms", opinions[0]["asof_ms"]+1), ("close_ms", opinions[0]["close_ms"]+INTERVAL_MS),
                ("symbol", "ETHUSDT"), ("frame_id", "a"*64), ("market_status", "DELAYED"),
                ("verifiable", 1), ("evidence", []), ("input_ids", {"bars": "f"*64}),
            ):
                bad = deepcopy(opinions)
                bad[-1][key] = value
                _rehash(bad[-1])
                with self.subTest(field=key), self.assertRaises(ValueError):
                    review(bad)

    def test_different_or_omitted_input_hashes_cannot_be_merged(self):
        for change in (lambda ids: ids.update(bars="e"*64), lambda ids: ids.pop("risk"),
                       lambda ids: ids.update(ledger="bad")):
            opinions = _round()
            row = _by_name(opinions)["SHIELD"]
            change(row["input_ids"])
            _rehash(row)
            with self.assertRaisesRegex(ValueError, "INCONSISTENT_EVIDENCE"):
                review(opinions)

    def test_historical_or_missing_or_expired_risk_evidence_blocks_review(self):
        for changes in (dict(status="HISTORY"), dict(status="DELAYED"), dict(observations={})):
            result = self.checked(_round(**changes), "INSUFFICIENT")
            self.assertTrue(result["shield_veto"])
            self.assertIn("SHIELD", result["missing"])
            self.assertNotIn("SHIELD", [t["speaker"] for t in result["exchanges"]])
        stale = _round()
        for row in stale:
            row["asof_ms"] = row["close_ms"] + INTERVAL_MS
            _rehash(row)
        self.checked(stale, "INSUFFICIENT")

    def test_real_paper_limits_and_latched_stops_override_an_upward_signal(self):
        bars = candles()
        bars[-1]["volume"] = 0.
        volatile = candles()
        volatile[-1].update(high=140., close=140.)
        for sample in (bars, volatile, candles(56)):
            opinions = _round(sample)
            result = self.checked(opinions, "RISK_LIMIT")
            self.assertTrue(result["shield_veto"])
            self.assertEqual(result["votes"]["CHART"], "LONG")
            self.assertIn(_by_name(opinions)["SHIELD"]["summary"], result["reason"])
        crash = candles(57)
        crash[55].update(low=30., close=30.)
        result = self.checked(_round(crash), "HALTED")
        self.assertIn("낙폭", result["reason"])

    def test_invalid_control_flag_or_control_disagreement_stops_the_round(self):
        for name, updates in (("SHIELD", dict(veto=0)), ("SHIELD", dict(veto=True)),
                              ("SHIELD", dict(veto=False, reasons=["POSITION_OPEN"])),
                              ("EXECUTOR", dict(entry_blocked=True))):
            opinions = _round()
            row = _by_name(opinions)[name]
            row["metrics"].update(updates)
            _rehash(row)
            with self.subTest(name=name, updates=updates):
                self.checked(opinions, "HALTED")

    def test_worker_failure_is_not_an_implied_approval_or_a_made_up_rebuttal(self):
        for failed, expected in (("SHIELD", "HALTED"), ("EXECUTOR", "HALTED"),
                                 ("CHART", "INSUFFICIENT"), ("DEVIL", "INSUFFICIENT"),
                                 ("PULSE", "MORE_ANALYSIS")):
            def compute(obs):
                if obs["agent"] == failed:
                    raise TimeoutExpired("local", 5)
                return calculate(obs)
            result = self.checked(_round(compute=compute), expected)
            self.assertEqual(result["votes"][failed], "WAIT")
            self.assertEqual(result["missing"][failed], ["TIMEOUT"])
            self.assertFalse(any(failed in (q["speaker"], q["target"]) for q in result["exchanges"]))

    def test_conflicting_directional_ballots_are_preserved_even_under_a_veto(self):
        # Inject a counterfactual disagreement into the reviewer only. The
        # production DEVIL role does not issue a directional recommendation.
        def dissent(obs):
            result = calculate(obs)
            if obs["agent"] == "DEVIL":
                result["direction"] = "SHORT"
            return result
        for count, expected in ((55, "MORE_ANALYSIS"), (56, "RISK_LIMIT")):
            result = self.checked(_round(candles(count), dissent), expected)
            self.assertEqual(result["conflicts"], {"LONG": ["CHART"], "SHORT": ["DEVIL"]})
