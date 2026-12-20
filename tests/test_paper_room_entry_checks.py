from copy import deepcopy
from dataclasses import replace
from itertools import product
from unittest import TestCase
from unittest.mock import patch

from agents.paper_room import _Book, meeting, replay
from agents.paper_room_checks import verify_risk
from agents.paper_room_delayed import compare
from agents.paper_room_minutes import verify_rule_meeting

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_advisors import forced_panel
    from .test_paper_room_delayed import sample
else:
    from test_paper_room import candles
    from test_paper_room_advisors import forced_panel
    from test_paper_room_delayed import sample


class EntryChecks(TestCase):
    def test_missing_entry_with_balanced_cash_fails_both_schedules(self):
        rows = candles(64)
        args = sample(rows,decision="WAIT")
        base = compare(*args)["scenarios"]["base"]
        self.assertEqual(base["rules"]["candidates"],1)
        self.assertEqual(base["reviewed"]["model_vetoes"],1)
        original = _Book.close_bar

        def suppress(book,*inputs):
            step = original(book,*inputs)
            if step["reason"] == "CONFIRMED_LONG":
                book.pending = None
                step.update(reason="NO_CONSENSUS",next_intent=None)
            return step

        with patch.object(_Book,"close_bar",suppress):
            trace = replay(rows,trace=True)
            self.assertFalse(trace["executions"])
            with self.assertRaisesRegex(ValueError,"MISSING_PAPER_ENTRY"):
                verify_risk(trace["timeline"],rows,summaries=trace["summaries"])
            with self.assertRaisesRegex(ValueError,"MISSING_PAPER_ENTRY"):
                compare(*args)

    def test_original_candidate_must_be_valid_even_without_a_receipt_or_vote(self):
        rows = candles(62)
        rows[54]["volume"], rows[56]["volume"] = 1000., 2000.
        original = _Book.close_bar
        for options in ({"gaps":[56]}, {"missing":[56]}, {"decision":"WAIT"}):
            args = sample(rows,**options)
            valid = compare(*args)["scenarios"]["base"]["reviewed"]
            self.assertIsNone(valid["last_execution"])
            for change in ({"quantity":1.}, {"reason":"HOLD"}, {"volume":0.}, {"decided_at_ms":0}):
                def change_queue(book,*inputs):
                    step = original(book,*inputs)
                    if step["reason"] == "CONFIRMED_LONG":
                        book.pending = replace(book.pending,**change)
                        step["next_intent"].update(change)
                    return step

                with self.subTest(options=options,change=change), patch.object(_Book,"close_bar",change_queue):
                    with self.assertRaisesRegex(ValueError,"INVALID_PAPER_INTENT|UNSAFE_PAPER_ENTRY"):
                        compare(*args)

    def test_flat_reason_checks_exit_cooldown_and_rejected_entry(self):
        rows = candles(68)
        rows[-1]["volume"] = 2000.
        steps = replay(rows,trace=True)["timeline"]
        self.assertEqual(steps[-1]["meeting"]["verdict"],"LONG")
        self.assertEqual(steps[-1]["reason"],"COOLDOWN")
        verify_risk(steps,rows)
        steps[-1]["reason"] = "NO_CONSENSUS"
        with self.assertRaisesRegex(ValueError,"INVALID_FLAT_DECISION"):
            verify_risk(steps,rows)
        rows[55]["volume"] = 2000.
        with patch.dict("agents.paper_room.POLICY",max_participation=1e-9):
            steps = replay(rows[:56],trace=True)["timeline"]
            self.assertEqual(steps[-1]["execution"]["status"],"CAPACITY_REJECTED")
            self.assertEqual(steps[-1]["reason"],"CONFIRMED_LONG")
            verify_risk(steps,rows[:56])
            steps[-1].update(reason="COOLDOWN",next_intent=None)
            with self.assertRaisesRegex(ValueError,"MISSING_PAPER_ENTRY"):
                verify_risk(steps,rows[:56])

    def test_recount_four_directional_votes_under_both_veto_states(self):
        analysis = replay(candles())["latest"]["meeting"]["analysis"]
        for positions in product(("LONG","SHORT","WAIT"),repeat=4):
            for risk in (False,True):
                for agent,choice in zip(analysis["agents"][:4],positions,strict=True):
                    agent["decision"] = choice
                longs, shorts = positions.count("LONG"), positions.count("SHORT")
                proposal = "WAIT"
                if not risk:
                    if longs >= 3 and not shorts:
                        proposal = "LONG"
                    elif shorts >= 3 and not longs:
                        proposal = "SHORT"
                analysis["commander"].update(long_votes=longs,short_votes=shorts,
                                              decision=proposal,risk_veto=risk)
                with patch("agents.paper_room.analyze",return_value=analysis):
                    record = meeting([])
                verify_rule_meeting(record)
                record["verdict"] = "LONG" if record["verdict"] != "LONG" else "WAIT"
                with self.assertRaisesRegex(ValueError,"INVALID_RULE_REVIEW"):
                    verify_rule_meeting(record)

    def test_false_consensus_and_price_only_entries_fail_even_with_valid_fills(self):
        rows = candles(58)
        steps = replay(rows,trace=True)["timeline"]
        for fault in ("duplicate","count","veto","volume","opposition","abstention"):
            altered = deepcopy(steps)
            analysis = altered[0]["meeting"]["analysis"]
            votes, commander = analysis["agents"], analysis["commander"]
            if fault == "duplicate":
                votes[-1]["agent"] = "QUANT"
            elif fault == "count":
                commander["long_votes"] -= 1
            elif fault == "veto":
                commander["risk_veto"] = True
            elif fault == "volume":
                votes[1]["decision"] = "WAIT"
                commander["long_votes"] -= 1
            elif fault == "opposition":
                votes[0]["decision"] = "SHORT"
                commander.update(long_votes=3,short_votes=1)
            else:
                votes[4]["decision"] = "LONG"
                commander["long_votes"] += 1
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                verify_risk(altered,rows)

    def test_embedded_review_must_be_explicit_and_consistent(self):
        rows = candles(58)
        for choices in ((0,0,0),(0,1,0),(2,2,2)):
            steps = replay(rows,trace=True,panel=forced_panel(*choices))["timeline"]
            checked = verify_risk(steps,rows,reviewed=True)
            self.assertEqual(checked["buys"],int(choices==(0,0,0)))
            with self.assertRaisesRegex(ValueError,"UNEXPECTED_RULE_PANEL"):
                verify_risk(steps,rows)
            first = steps[0]["meeting"]
            first["local_panel"]["peer_reviews"][0]["agent"] = "ECHO"
            with self.assertRaisesRegex(ValueError,"INVALID_DISCUSSION"):
                verify_risk(steps,rows,reviewed=True)
            del first["local_panel"]
            with self.assertRaisesRegex(ValueError,"MISSING_RULE_PANEL"):
                verify_risk(steps,rows,reviewed=True)
