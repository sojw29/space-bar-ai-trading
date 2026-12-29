"""A later chart amendment must not invalidate an already settled owner ledger."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_audit as audit
from agents.analysis_audit import prepare, prepare_queue, recorded, verify_pending
from agents.analysis_paper_session import Personal
from agents.analysis_team import canonical
from agents.analysis_trade_review import order_review, review

if __package__:
    from .test_paper_room_trade_review import _Tape
    from .test_paper_room import candles
    from .test_paper_room_audit_score import fixture
else:
    from test_paper_room_trade_review import _Tape
    from test_paper_room import candles
    from test_paper_room_audit_score import fixture


class OrderWindowTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))

    def assert_conflict(self, tape, receipt):
        before = canonical(tape.events)
        for builder in (prepare, prepare_queue):
            with self.subTest(stage=builder.__name__), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                builder(tape.events, tape.market, tape.now)
        with self.subTest(stage="commit"), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            verify_pending(tape.events, receipt, tape.now)
        self.assertEqual(canonical(tape.events), before)
        self.assertFalse(recorded(tape.events))

    def test_amended_fill_bar_refused_before_storing_either_audit(self):
        t = _Tape()
        t.buy()
        t.exit()
        t.at(62)
        original = deepcopy(prepare(t.events, t.market, t.now))
        t.bars[56]["volume"] += 1.
        t.at(62)
        # Without the subsequent private fill receipts the revised chart
        # still produces the same price-only grade. The owner has both.
        revised = prepare(t.events[:2], t.market, t.now)
        self.assertEqual(original["records"][0]["digest"], revised["records"][0]["digest"])
        self.assertNotEqual(original, revised)
        self.assert_conflict(t, revised)
        self.assertEqual(len(order_review(t.events, t.now)["items"]), 2)
        self.assertEqual(t.items()[0]["grade"], "READY")
        t.bars[56]["volume"] -= 1.
        t.at(63)
        recovered, missing, remaining = prepare_queue(t.events, t.market, t.now)
        self.assertEqual((missing, remaining), (0, 0))
        self.assertEqual(recovered["records"], original["records"])
        verify_pending(t.events, recovered, t.now)
        t.append("AUDIT", recovered)
        self.assertEqual(t.items()[0]["grade"], "SCORED")
        self.assertEqual([r["grade"] for r in order_review(t.events, t.now)["items"]], ["SCORED"]*2)

    def test_publication_bar_and_last_completed_bar_are_both_bound(self):
        # First bar proves continuity, next six measure the direction. Even
        # a changed high, which leaves the directional return intact, matters.
        for amended in (55, 61):
            with self.subTest(index=amended):
                t = _Tape()
                t.buy()
                t.at(63)
                t.command("paper_sync")
                t.bars[amended]["high"] += .01
                t.at(64)
                revised = prepare(t.events[:2], t.market, t.now)
                self.assert_conflict(t, revised)

    def test_bar_after_window_is_not_part_of_this_grade(self):
        t = _Tape()
        t.buy()
        t.at(63)
        t.command("paper_sync")
        t.bars[62]["volume"] += 1.
        t.at(64)
        manual = prepare(t.events, t.market, t.now)
        self.assertEqual(prepare_queue(t.events, t.market, t.now), (manual, 0, 0))
        self.assertEqual(manual["records"][0]["bars"], t.bars[55:62])
        verify_pending(t.events, manual, t.now)
        t.append("AUDIT", manual)
        self.assertEqual(order_review(t.events, t.now)["items"][0]["grade"], "SCORED")

    def test_order_ownership_is_by_submission_not_the_most_recent_signal_or_close(self):
        t = _Tape()
        t.buy()
        other = t.submit()
        t.exit()
        t.bars[56]["volume"] += 1.
        t.at(62)
        revised = prepare(t.events[:3], t.market, t.now)
        own, independent = revised["records"]
        self.assertEqual((own["seq"], independent["seq"]), (1, other))
        self.assert_conflict(t, dict(revised, records=[own]))
        # The other ballot never owned the buy. It must still not pin the
        # disputed price via a forged subset of a scheduled receipt.
        self.assert_conflict(t, dict(revised, records=[independent]))
        t.bars[56]["volume"] -= 1
        t.at(62)
        clean = prepare(t.events, t.market, t.now)
        verify_pending(t.events, dict(clean, records=clean["records"][1:]), t.now)
        t.append("AUDIT", dict(clean, records=clean["records"][1:]))
        self.assertEqual(t.items()[0]["grade"], "READY")
        self.assertEqual(recorded(t.events)[0]["seq"], other)

    def test_shared_fill_cannot_pin_the_wrong_volume_through_another_submission(self):
        t = _Tape()
        t.bars = candles(124)
        t.buy()
        other = t.submit()
        t.exit()
        # The later submission has 55 separate inputs and its own 7-bar window.
        t.at(117)
        newer = fixture(t.bars[62:117])[1]
        independent = t.append("SUBMIT", newer["data"])
        t.bars[56]["volume"] += 1
        t.at(124)
        before, equity = canonical(t.events), Personal(t.events).book.snapshot()
        first = prepare(t.events, t.market, t.now)
        self.assertEqual([r["seq"] for r in first["records"]], [independent])
        self.assertEqual(prepare_queue(t.events, t.market, t.now), (first, 0, 0))
        self.assertEqual(audit.plan(t.events, t.market, t.now).counts(),
                         dict(scored=1, conflicts=2, missing=0, remaining=0))
        self.assertEqual(canonical(t.events), before)
        verify_pending(t.events, first, t.now)
        t.append("AUDIT", first)
        with self.assertRaisesRegex(audit.AuditConflict, "^AUDIT_MISMATCH$") as failure:
            prepare(t.events, t.market, t.now)
        self.assertEqual(failure.exception.counts, dict(scored=0, conflicts=2, missing=0, remaining=0))
        self.assertEqual(t.items()[0]["grade"], "READY")
        t.bars[56]["volume"] -= 1
        t.at(124)
        recovery = prepare(t.events, t.market, t.now)
        self.assertEqual([r["seq"] for r in recovery["records"]], [1, other])
        verify_pending(t.events, recovery, t.now)
        t.append("AUDIT", recovery)
        self.assertEqual(t.items()[0]["grade"], "SCORED")
        self.assertEqual([row["seq"] for row in recorded(t.events)], [independent, 1, other])
        self.assertEqual(Personal(t.events).book.snapshot(), equity)
        with self.assertRaisesRegex(ValueError, "^AUDIT_NOT_DUE$"):
            prepare(t.events, t.market, t.now)

    def test_bad_order_link_remains_a_hard_failure_even_for_a_valid_chart(self):
        t = _Tape()
        t.buy()
        t.exit()
        t.at(62)
        for change in (dict(submission=True), dict(submission=3), dict(close_ms=t.close)):
            damaged = deepcopy(t.events)
            damaged[1]["data"].update(change)
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$") as failure:
                prepare(damaged, t.market, t.now)
            self.assertNotIsInstance(failure.exception, audit.AuditConflict)

    def test_audit_first_then_amendment_keeps_protective_exit_available(self):
        t = _Tape()
        t.buy()
        t.bars[57].update(open=105., close=105., low=104., high=106.)
        t.audit()
        self.assertEqual(order_review(t.events, t.now)["items"][0]["grade"], "SCORED")
        t.bars[56]["volume"] += 1.
        t.at(63)
        t.command("paper_sync")
        self.assertEqual(t.personal.book.snapshot()["pending"]["side"], "SELL")
        self.assertEqual(t.personal.exit_reason, "STOP")
        t.at(65)
        t.command("paper_sync")
        book = Personal(t.events)
        self.assertEqual(book.book.snapshot()["quantity"], 0)
        self.assertEqual(book.closed[0]["reason"], "STOP")
        self.assertEqual(len(recorded(t.events)), 1)
        # Both immutable receipts survive. Do not publish a combined claim
        # based on two conflicting versions of the same market interval.
        with self.assertRaisesRegex(ValueError, "^TRADE_REVIEW_INVALID$"):
            review(t.events, t.now)
        with self.assertRaisesRegex(ValueError, "^ORDER_REVIEW_INVALID$"):
            order_review(t.events, t.now)
