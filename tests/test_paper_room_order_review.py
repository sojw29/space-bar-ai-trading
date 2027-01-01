"""Offline owner-order attribution through real approvals, partial fills and expirations."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_risk_policy import state
from agents.analysis_team import canonical
from agents.analysis_trade_review import order_review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_review_memory import _append
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room_review_memory import _append
    from test_paper_room_trade_review import _Tape


_ORDER = {"seq", "side", "quantity", "remaining", "created_ms", "limit", "status",
          "first_close_ms", "expires_ms"}
_LINK = {"submission", "signal_ms", "exit_reason", "settled_seq", "grade", "audit_seq",
         "start_ms", "end_ms", "change_pct", "history"}


def _sync(t, count):
    t.at(count)
    return t.command("paper_sync")


class OrderReviewTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def items(self):
        t = self.t
        before = canonical(t.events)
        result = order_review(t.events, t.now)
        self.assertEqual(before, canonical(t.events))
        rows = result["items"]
        self.assertEqual(result, dict(source="BYBIT", symbol="BTCUSDT", asof_ms=t.now, items=rows))
        self.assertEqual([r["seq"] for r in rows], sorted({r["seq"] for r in rows}, reverse=True))
        book = t.personal.view(t.events, t.now)
        for row in rows:
            self.assertEqual(set(row), _ORDER | _LINK)
            created = t.events[row["seq"]-1]["created_ms"]
            signal = t.events[row["submission"]-1]
            self.assertEqual(signal["kind"], "SUBMIT")
            self.assertEqual(row["signal_ms"], signal["data"]["close_ms"])
            self.assertEqual(row["created_ms"], created)
            self.assertEqual(row["first_close_ms"], (created//I+2)*I)
            self.assertEqual(row["expires_ms"], (created//I+4)*I)
            self.assertGreaterEqual(row["remaining"], 0)
            self.assertAlmostEqual(row["quantity"]-row["remaining"], sum(h["quantity"] for h in row["history"]))
            if row["side"] == "BUY":
                self.assertIsNone(row["exit_reason"])
            else:
                self.assertIsNotNone(row["exit_reason"])
            if book["pending"] and row["seq"] == book["pending"]["seq"]:
                self.assertEqual({k: row[k] for k in _ORDER}, book["pending"])
            if len(book["history"]) < 30:
                self.assertEqual(row["history"], [h for h in reversed(book["history"]) if h["seq"] == row["seq"]])
        return rows

    def invalid(self, events, now):
        with self.assertRaisesRegex(ValueError, "^ORDER_REVIEW_INVALID$"):
            order_review(events, now)

    def test_no_execution_user_cancel_is_still_linked_to_exact_audited_submission(self):
        t = self.t
        self.assertEqual(self.items(), [])
        t.submit()
        self.assertEqual(self.items(), [])
        t.buy()
        pending, = self.items()
        self.assertEqual((pending["status"], pending["history"], pending["grade"]), ("OPEN", [], "PENDING"))
        t.command("paper_cancel")
        t.submit()  # Same close, now with a different submission and a used quote.
        seq = t.audit()
        row, = self.items()
        self.assertEqual((row["submission"], row["seq"], row["status"]), (2, 3, "CANCELLED"))
        self.assertEqual((row["grade"], row["audit_seq"]), ("SCORED", seq))
        self.assertEqual((row["start_ms"], row["end_ms"]), (t.bars[56]["timestamp_ms"], t.bars[62]["timestamp_ms"]))
        self.assertAlmostEqual(row["change_pct"], 100*(t.bars[61]["close"]/t.bars[56]["open"]-1))
        self.assertEqual(row["history"][0]["reason"], "USER_CANCEL")
        self.assertEqual(row["remaining"], row["quantity"])
        self.assertIsNone(row["settled_seq"])
        self.assertEqual(t.items(), [])

    def test_limit_expires_untouched_or_fills_at_impacted_price(self):
        t = self.t
        t.command("paper_buy", submission=t.submit(), mode="LIMIT")
        _sync(t, 59)
        order, = self.items()
        self.assertEqual(order["status"], "EXPIRED")
        self.assertEqual(order["remaining"], order["quantity"])
        self.assertEqual(order["limit"], t.bars[54]["close"])
        self.assertEqual(order["history"][0]["reason"], "TTL")
        self.assertEqual(order["history"][0]["at_ms"], order["expires_ms"])
        self.assertIsNone(order["settled_seq"])
        self.t = t = _Tape()
        t.command("paper_buy", submission=t.submit(), mode="LIMIT")
        t.bars[56].update(open=106., low=105.9, high=106.1, close=106.)
        _sync(t, 57)
        order, = self.items()
        fill, = order["history"]
        self.assertEqual((order["status"], order["remaining"], fill["reason"]), ("FILLED", 0, "LIMIT"))
        self.assertAlmostEqual(fill["price"], 106*1.0004)
        self.assertAlmostEqual(fill["fee"], order["quantity"]*fill["price"]*.00055)
        self.assertLessEqual(fill["price"], order["limit"])
        self.assertIsNone(order["settled_seq"])

    def test_partial_buy_cancel_preserves_position_and_remaining_until_full_exit(self):
        t = self.t
        t.buy()
        t.bars[56]["volume"] = 25.
        _sync(t, 57)
        partial, = self.items()
        self.assertEqual(partial["status"], "PARTIAL")
        self.assertAlmostEqual(partial["remaining"], partial["quantity"]-.25)
        t.command("paper_cancel")
        stopped, = self.items()
        self.assertEqual([h["status"] for h in stopped["history"]], ["PARTIAL", "CANCELLED"])
        self.assertEqual(stopped["remaining"], partial["remaining"])
        self.assertEqual(t.personal.book.snapshot()["quantity"], .25)
        self.assertIsNone(stopped["settled_seq"])
        t.command("paper_sell")
        sold, buy = self.items()
        self.assertEqual((sold["quantity"], sold["exit_reason"], sold["status"]), (.25, "USER_EXIT", "OPEN"))
        self.assertEqual(buy, stopped)
        settled = _sync(t, 59)
        sold, buy = self.items()
        self.assertEqual((sold["status"], buy["status"]), ("FILLED", "CANCELLED"))
        self.assertEqual((sold["settled_seq"], buy["settled_seq"]), (settled, settled))
        self.assertEqual(buy["remaining"], partial["remaining"])

    def test_partial_fills_and_ttl_share_the_last_bar_without_duplicate_quantity(self):
        t = self.t
        t.buy()
        for bar in t.bars[56:59]:
            bar["volume"] = 25.
        _sync(t, 59)
        row, = self.items()
        self.assertEqual([h["status"] for h in row["history"]], ["PARTIAL"]*3+["EXPIRED"])
        self.assertEqual([h["at_ms"] for h in row["history"][-2:]], [row["expires_ms"]]*2)
        self.assertEqual(row["status"], "EXPIRED")
        self.assertAlmostEqual(row["remaining"], row["quantity"]-.75)
        self.assertEqual(t.personal.book.snapshot()["quantity"], .75)
        self.assertIsNone(row["settled_seq"])
        self.assertEqual(t.items(), [])

    def test_stop_reissue_is_a_new_sell_for_remaining_quantity_in_one_cycle(self):
        t = self.t
        t.buy()
        _sync(t, 57)
        t.bars[57].update(open=105., close=105., low=104., high=106.)
        initial = _sync(t, 58)
        for bar in t.bars[59:62]:
            bar["volume"] = 25.
        reissued = _sync(t, 62)
        replacement, prior, buy = self.items()
        self.assertEqual([replacement["seq"], prior["seq"], buy["seq"]], [reissued, initial, 2])
        self.assertEqual((replacement["status"], prior["status"], buy["status"]), ("OPEN", "EXPIRED", "FILLED"))
        self.assertEqual((replacement["exit_reason"], prior["exit_reason"]), ("STOP", "STOP"))
        self.assertAlmostEqual(replacement["quantity"], buy["quantity"]-.75)
        self.assertAlmostEqual(prior["remaining"], replacement["quantity"])
        self.assertTrue(all(r["settled_seq"] is None for r in (replacement, prior, buy)))
        self.assertGreater(replacement["first_close_ms"], prior["expires_ms"])
        settled = _sync(t, 64)
        rows = self.items()
        self.assertEqual([r["side"] for r in rows], ["SELL", "SELL", "BUY"])
        self.assertEqual([r["status"] for r in rows], ["FILLED", "EXPIRED", "FILLED"])
        self.assertEqual({r["submission"] for r in rows}, {1})
        self.assertEqual({r["settled_seq"] for r in rows}, {settled})
        self.assertEqual({r["grade"] for r in rows}, {"READY"})
        self.assertAlmostEqual(sum(h["fee"] for row in rows for h in row["history"]), t.items()[0]["fees"])

    def test_admin_stop_before_and_after_eligible_bar_does_not_rewrite_execution(self):
        t = self.t
        t.buy()
        t.append("RISK_STOP", {})
        order, = self.items()
        self.assertEqual(order["status"], "CANCELLED")
        self.assertEqual(order["history"][0]["reason"], "ADMIN_STOP")
        self.assertEqual(order["remaining"], order["quantity"])
        self.t = t = _Tape()
        t.buy()
        t.bars[56]["volume"] = 25.
        t.at(57)
        stopped = t.now
        t.append("RISK_STOP", {})
        unsettled, = self.items()
        self.assertEqual((unsettled["status"], unsettled["history"]), ("SETTLE_FIRST", []))
        _sync(t, 59)
        settled, = self.items()
        fill, cancel = settled["history"]
        self.assertEqual((fill["quantity"], fill["status"], cancel["reason"]), (.25, "PARTIAL", "ADMIN_STOP"))
        self.assertEqual((cancel["at_ms"], settled["status"]), (stopped, "CANCELLED"))
        self.assertLess(fill["at_ms"], stopped)
        self.assertAlmostEqual(settled["remaining"], settled["quantity"]-.25)

    def test_repriced_exposure_rejection_and_control_veto_are_distinct(self):
        t = self.t
        # The quote fits 10.01% of the book. The next eligible fill does not.
        limits = dict(state([])["limits"], exposure_bps=1001)
        t.append("RISK_SET", dict(limits=limits))
        t.buy()
        _sync(t, 57)
        rejected, = self.items()
        self.assertEqual((rejected["status"], rejected["history"][0]["reason"]),
                         ("REJECTED", "EXPOSURE_REJECTED"))
        self.assertEqual(rejected["remaining"], rejected["quantity"])
        self.assertIsNone(rejected["settled_seq"])
        self.t = t = _Tape()
        t.buy()
        del t.market["observations"]
        staged = list(t.events)
        _append(staged, t.market, "research")
        t.append("RESEARCH", staged[-1]["data"])
        blocked, = self.items()
        self.assertEqual((blocked["status"], blocked["history"][0]["reason"]), ("CANCELLED", "SHIELD_VETO"))
        self.assertEqual(blocked["remaining"], blocked["quantity"])
        self.assertIsNone(blocked["settled_seq"])

    def test_all_orders_survive_thirty_event_display_limit_and_keep_separate_settlements(self):
        t = self.t
        for index in range(16):
            if index:
                t.bars = [dict(b, timestamp_ms=b["timestamp_ms"]+65*I) for b in t.bars]
                t.at(55)
            t.buy()
            t.exit()
        self.assertEqual(len(t.personal.book.snapshot()["history"]), 30)
        rows = self.items()
        self.assertEqual(len(rows), 32)
        self.assertEqual([r["settled_seq"] for r in rows], [i for i in range(80, 0, -5) for _ in range(2)])
        self.assertEqual([r["seq"] for r in rows[-2:]], [4, 2])
        self.assertTrue(all(len(r["history"]) == 1 for r in rows))
        self.assertAlmostEqual(sum(r["history"][0]["fee"] for r in rows), t.personal.book.snapshot()["fees"])

    def test_unpinned_cancel_and_chronology_or_provenance_tampering(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        del t.events[0]["data"]["audit_bars"]
        row, = self.items()
        self.assertEqual(row["grade"], "UNPINNED")
        for key in ("start_ms", "end_ms", "change_pct", "audit_seq"):
            self.assertIsNone(row[key])
        self.invalid(t.events, t.now-1)
        self.invalid(t.events, float(t.now))
        self.invalid(t.events[1:], t.now)
        self.invalid(t.events+[t.events[-1]], t.now)
        for index, field, bad in ((2, "order", 1), (2, "deadline_ms", t.now+I),
                                  (1, "submission", True), (1, "evidence_id", "0"*64),
                                  (1, "quantity", .01), (0, "source", "CSV")):
            with self.subTest(field=field):
                events = deepcopy(t.events)
                events[index]["data"][field] = bad
                self.invalid(events, t.now)

    def test_forged_settlement_and_direction_receipts_never_become_history(self):
        t = self.t
        t.buy()
        t.exit()
        t.audit()
        for index, field, bad in ((2, "settlement_id", "0"*64), (4, "outcome", None), (3, "symbol", "ETHUSDT")):
            with self.subTest(field=field):
                events = deepcopy(t.events)
                events[index]["data"][field] = bad
                self.invalid(events, t.now)
        t.events[-1]["data"]["records"][0]["digest"] = "0"*64
        self.invalid(t.events, t.now)
