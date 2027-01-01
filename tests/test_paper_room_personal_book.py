"""Local BTC paper accounting. Synthetic closed candles, no account or network."""
import json
import unittest

from agents.analysis_paper_book import Book
from agents.analysis_risk_policy import state
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY


START = 1_700_006_400_000  # UTC midnight
DEFAULT = state([])


def candle(index, price=100., volume=1000.):
    return dict(timestamp_ms=START + index * INTERVAL_MS, open=price, high=price,
                low=price, close=price, volume=volume)


def settings(*, halted=False, **limits):
    events = [dict(kind="RISK_SET", seq=1, created_ms=START,
                   data=dict(limits=dict(DEFAULT["limits"], **limits)))]
    if halted:
        events.append(dict(kind="RISK_STOP", seq=2, created_ms=START, data={}))
    return state(events)


class PersonalBookTests(unittest.TestCase):
    def setUp(self):
        self.book = Book()
        self.book.mark(candle(0), DEFAULT)

    def open(self, seq=1, side="BUY", quantity=4., policy=DEFAULT, **changes):
        args = dict(seq=seq, side=side, quantity=quantity, policy=policy,
                    created_ms=self.book.snapshot()["close_ms"] + 1000)
        self.assertIsNone(self.book.open_order(**dict(args, **changes)))

    def advance(self, index, price=100., volume=1000., policy=DEFAULT):
        self.book.advance(candle(index, price, volume), policy)
        return self.book.snapshot()

    def test_creation_time_excludes_in_progress_bar_even_on_an_exact_boundary(self):
        for stamp in (START + INTERVAL_MS, START + 2*INTERVAL_MS - 1):
            self.book = Book()
            self.book.mark(candle(0), DEFAULT)
            self.open(created_ms=stamp)
            pending = self.book.snapshot()["pending"]
            self.assertEqual(pending["first_close_ms"], START + 3*INTERVAL_MS)
            self.assertEqual(pending["expires_ms"], START + 5*INTERVAL_MS)
            skipped = self.advance(1, 50.)
            self.assertEqual(skipped["pending"], pending)
            self.assertEqual(skipped["cash"], INITIAL_EQUITY)
            self.assertEqual(skipped["quantity"], 0.)
            result = self.advance(2, 101.)
            self.assertIsNone(result["pending"])
            fill, = result["history"]
            self.assertEqual((fill["at_ms"], fill["status"]), (pending["first_close_ms"], "FILLED"))
            self.assertAlmostEqual(fill["price"], 101 * 1.0004)
            self.assertAlmostEqual(fill["fee"], 4 * fill["price"] * .00055)

    def test_partial_entry_and_partial_exit_conserve_cash_and_all_costs(self):
        self.open()
        self.advance(1)
        partial = self.advance(2, volume=100.)
        self.assertEqual(partial["pending"]["remaining"], 3)
        self.assertEqual(partial["pending"]["status"], "PARTIAL")
        bought = self.advance(3, price=102., volume=300.)
        gross_buy = 100 + 3*102
        prior = gross_buy * 1.0004
        self.assertAlmostEqual(bought["average_entry"], prior / 4)
        self.assertAlmostEqual(bought["cash"], INITIAL_EQUITY - prior * 1.00055)
        self.assertAlmostEqual(bought["equity"], bought["cash"] + 4*102)
        self.assertAlmostEqual(bought["unrealized"], 4*102 - prior * 1.00055)
        self.assertEqual(bought["realized"], 0)
        self.open(7, "SELL", 4.)
        self.advance(4, price=102.)
        reduced = self.advance(5, price=120., volume=200.)
        self.assertEqual(reduced["quantity"], 2)
        self.assertAlmostEqual(reduced["realized"], 2*120*.9996*.99945 - prior*1.00055/2)
        self.assertAlmostEqual(reduced["unrealized"], 2*120 - prior*1.00055/2)
        flat = self.advance(6, price=110., volume=200.)
        gross_sell = 2*120 + 2*110
        total = gross_buy + gross_sell
        self.assertAlmostEqual(flat["spread"], total*.0001)
        self.assertAlmostEqual(flat["slippage"], total*.0003)
        self.assertAlmostEqual(flat["fees"], (prior + gross_sell*.9996) * .00055)
        net = gross_sell - gross_buy - flat["fees"] - flat["spread"] - flat["slippage"]
        self.assertAlmostEqual(flat["realized"], net)
        self.assertEqual((flat["average_entry"], flat["quantity"], flat["unrealized"]), (0., 0., 0.))
        self.assertAlmostEqual(flat["cash"], INITIAL_EQUITY + net)
        self.assertEqual(flat["cash"], flat["equity"])
        self.assertEqual([(e["seq"], e["status"]) for e in flat["history"]],
                         [(7, "FILLED"), (7, "PARTIAL"), (1, "FILLED"), (1, "PARTIAL")])

    def test_buy_and_sell_limits_use_impacted_prices(self):
        self.open(limit=100.)
        self.advance(1)
        self.assertEqual(self.advance(2)["pending"]["remaining"], 4)
        bought = self.advance(3, 99.96)
        self.assertLessEqual(bought["history"][0]["price"], 100.)
        self.open(2, "SELL", 4., limit=100.)
        self.advance(4)
        self.assertEqual(self.advance(5)["quantity"], 4)
        sold = self.advance(6, 100.1)
        self.assertGreaterEqual(sold["history"][0]["price"], 100.)
        self.assertEqual(sold["quantity"], 0.)

    def test_zero_volume_and_unmatched_limit_consume_ttl_but_only_actual_fills_cost(self):
        self.open(limit=99.)
        self.advance(1)
        self.advance(2, price=95., volume=0.)
        self.advance(3, price=105.)
        last = self.advance(4, price=98., volume=100.)
        self.assertIsNone(last["pending"])
        self.assertEqual(last["quantity"], 1.)
        expiry, partial = last["history"][:2]
        self.assertEqual((expiry["status"], partial["status"]), ("EXPIRED", "PARTIAL"))
        self.assertEqual(expiry["at_ms"], START + 5*INTERVAL_MS)
        self.assertEqual((expiry["quantity"], expiry["price"], expiry["fee"]), (0., 0., 0.))
        self.assertEqual(last["fees"], partial["fee"])
        with self.assertRaises(ValueError):
            self.advance(5)

    def test_duplicate_reversed_or_skipped_exposed_bar_rejected_even_without_fill(self):
        self.book.mark(candle(5), DEFAULT)  # Flat and idle may skip.
        for i in (5, 4):
            with self.assertRaises(ValueError):
                self.book.mark(candle(i), DEFAULT)
        self.open()
        with self.assertRaises(ValueError):
            self.book.mark(candle(6), DEFAULT)
        self.advance(6)
        wait = self.advance(7, volume=0.)
        for idx in (7, 6, 9):
            with self.assertRaises(ValueError):
                self.advance(idx)
            self.assertEqual(self.book.snapshot(), wait)
        self.advance(8)
        with self.assertRaises(ValueError):
            self.book.mark(candle(10), DEFAULT)
        self.book.mark(candle(9), DEFAULT)
        with self.assertRaises(ValueError):
            self.book.mark(candle(9), DEFAULT)

    def test_no_short_pyramiding_reused_sequence_oversize_or_partial_sell(self):
        with self.assertRaises(ValueError):
            self.open(side="SELL")
        with self.assertRaises(ValueError):
            self.open(quantity=11.)
        self.open()
        with self.assertRaises(ValueError):
            self.open(2)
        self.advance(1)
        self.advance(2)
        with self.assertRaises(ValueError):
            self.open(2)
        for qty in (3., 5.):
            with self.assertRaises(ValueError):
                self.open(2, "SELL", qty)
        with self.assertRaises(ValueError):
            self.open(1, "SELL", 4.)
        self.open(2, "SELL", 4.)

    def test_manual_cancel_preserves_filled_lots_and_is_terminal(self):
        self.open()
        self.advance(1)
        first = self.advance(2, volume=100.)
        stamp = first["close_ms"] + 2000
        self.book.cancel("USER", at_ms=stamp)
        cancelled = self.book.snapshot()
        self.assertIsNone(cancelled["pending"])
        self.assertEqual(cancelled["quantity"], first["quantity"])
        self.assertEqual(cancelled["cash"], first["cash"])
        self.assertEqual(cancelled["history"][0],
                         dict(seq=1, side="BUY", status="CANCELLED", reason="USER", at_ms=stamp,
                              quantity=0., price=0., fee=0.))
        with self.assertRaises(ValueError):
            self.book.cancel("USER")
        with self.assertRaises(ValueError):
            self.advance(3)

    def test_buy_stop_and_policy_replacement_cannot_be_undone_by_later_replay(self):
        for policy in (settings(halted=True), settings(exposure_bps=1500)):
            self.book = Book()
            self.book.mark(candle(0), DEFAULT)
            self.open()
            self.advance(1)
            stop = self.advance(2, policy=policy)
            self.assertEqual(stop["history"][0]["status"], "CANCELLED")
            self.assertIsNone(stop["pending"])
            self.book.mark(candle(3), DEFAULT)
            self.assertEqual(self.book.snapshot()["quantity"], 0.)
        with self.assertRaises(ValueError):
            self.open(2, policy=settings(halted=True))

    def test_personal_volume_and_cumulative_cost_caps_apply_across_partial_fills(self):
        rules = settings(participation_bps=50)
        self.open(quantity=10., policy=rules)
        self.advance(1, policy=rules)
        first = self.advance(2, policy=rules)
        self.assertEqual(first["quantity"], 5.)
        # Each piece fits separately. Together they exceed the 20% cost cap.
        rejected = self.advance(3, price=300., policy=rules)
        self.assertIsNone(rejected["pending"])
        self.assertEqual(rejected["history"][0]["status"], "REJECTED")
        self.assertEqual(rejected["history"][0]["reason"], "EXPOSURE_REJECTED")
        for field in ("fees", "slippage", "spread", "cash", "quantity"):
            self.assertEqual(first[field], rejected[field])

    def test_approval_includes_entry_costs_in_exposure_and_loss_checks(self):
        # 10 BTC at 100 meets the 10% nominal cap but breaches it with costs.
        with self.assertRaisesRegex(ValueError, "EXPOSURE_REJECTED"):
            self.open(quantity=10., policy=settings(exposure_bps=1000))
        self.open(quantity=10., policy=settings(exposure_bps=1001))
        self.book.cancel("USER")
        self.open(2, quantity=1.)
        self.advance(1)
        self.advance(2)
        self.open(3, "SELL", 1.)
        self.advance(3)
        flat = self.advance(4)
        self.assertGreater(flat["equity"], 9999.)
        with self.assertRaisesRegex(ValueError, "DAILY_STOP"):
            self.open(4, quantity=flat["equity"]*.1/100, policy=settings(daily_bps=1))
        self.assertEqual(self.book.snapshot(), flat)

    def test_partial_rechecks_appreciated_holdings_against_current_equity(self):
        rules = settings(exposure_bps=1010)
        self.open(quantity=10., policy=rules)
        self.advance(1, policy=rules)
        partial = self.advance(2, volume=900., policy=rules)
        self.assertEqual(partial["quantity"], 9.)
        # Cost basis would fit, but 10 BTC marked at 101.2 exceeds 10.10%.
        after = self.advance(3, price=101.2, volume=100., policy=rules)
        self.assertEqual(after["history"][0]["reason"], "EXPOSURE_REJECTED")
        self.assertEqual(after["history"][0]["status"], "REJECTED")
        self.assertEqual(after["quantity"], 9.)
        self.assertEqual(after["cash"], partial["cash"])
        self.assertLess(after["quantity"]*after["price"], after["equity"]*.101)

    def test_partial_costs_may_not_push_equity_through_either_loss_floor(self):
        for key, reason in (("daily_bps", "DAILY_STOP"), ("drawdown_bps", "DRAWDOWN_HALT")):
            with self.subTest(limit=key):
                rules = settings(**{key: 1})
                self.book = Book()
                self.book.mark(candle(0), rules)
                self.open(quantity=10., policy=rules)
                self.advance(1, policy=rules)
                partial = self.advance(2, volume=500., policy=rules)
                after = self.advance(3, price=99.9, volume=500., policy=rules)
                self.assertEqual(after["history"][0]["reason"], reason)
                self.assertEqual(after["history"][0]["status"], "REJECTED")
                self.assertGreater(after["equity"], 9999.)
                self.assertFalse(after["daily_stopped"] or after["drawdown_halted"])
                for field in ("quantity", "cash", "fees", "slippage", "spread"):
                    self.assertEqual(after[field], partial[field])

    def test_relative_order_tolerance_does_not_hide_a_bookable_sell_remainder(self):
        self.open(quantity=10.)
        self.advance(1)
        self.advance(2)
        self.open(2, "SELL", 10.)
        self.advance(3)
        partial = self.advance(4, volume=(10.-5e-12)/.01)
        self.assertEqual(partial["history"][0]["status"], "PARTIAL")
        self.assertGreater(partial["quantity"], 1e-12)
        self.assertEqual(partial["pending"]["remaining"], partial["quantity"])
        flat = self.advance(5)
        self.assertIsNone(flat["pending"])
        self.assertEqual(flat["quantity"], 0.)
        self.assertEqual(flat["history"][0]["status"], "FILLED")
        self.assertAlmostEqual(flat["equity"], INITIAL_EQUITY + flat["realized"])

    def test_daily_loss_cancels_remainder_and_resets_at_next_utc_open_only(self):
        self.open(quantity=10.)
        self.advance(1)
        self.advance(2, volume=500.)
        stopped = self.advance(3, price=55.)
        self.assertTrue(stopped["daily_stopped"])
        self.assertFalse(stopped["drawdown_halted"])
        self.assertEqual(stopped["history"][0]["reason"], "DAILY_STOP")
        self.assertEqual(stopped["quantity"], 5.)
        self.open(2, "SELL", 5.)
        self.advance(4)
        flat = self.advance(5)
        self.assertTrue(flat["daily_stopped"])
        with self.assertRaises(ValueError):
            self.open(3)
        self.book.mark(candle(86_400_000 // INTERVAL_MS), DEFAULT)
        after = self.book.snapshot()
        self.assertFalse(after["daily_stopped"])
        self.assertEqual(after["day_open"], flat["equity"])
        self.open(3)

    def test_protective_sell_ignores_entry_halt_and_tighter_entry_capacity(self):
        self.open(quantity=10.)
        self.advance(1)
        self.advance(2)
        self.book.mark(candle(3, 40.), DEFAULT)
        self.assertTrue(self.book.snapshot()["drawdown_halted"])
        halted = settings(halted=True, exposure_bps=1, participation_bps=1)
        self.open(2, "SELL", 10., policy=halted)
        self.advance(4, 40., policy=halted)
        sold = self.advance(5, 40., policy=halted)
        self.assertEqual(sold["quantity"], 0.)
        self.assertEqual(sold["history"][0]["status"], "FILLED")
        self.book.mark(candle(288), DEFAULT)
        self.assertTrue(self.book.snapshot()["drawdown_halted"])
        with self.assertRaises(ValueError):
            self.open(3)

    def test_numbers_clocks_and_policies_fail_closed_without_advancing_a_candle(self):
        before = self.book.snapshot()
        for change in (dict(quantity=True), dict(quantity=float("nan")), dict(limit=float("inf")),
                       dict(limit=0.), dict(limit=10**400), dict(quantity=-1.), dict(seq=False), dict(side="SHORT"),
                       dict(created_ms=START), dict(created_ms=START+2*INTERVAL_MS),
                       dict(policy=dict(DEFAULT, limits=dict(DEFAULT["limits"], exposure_bps=2001))),
                       dict(policy={}),
                       dict(policy=dict(DEFAULT, halted=1))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.open(**change)
        self.assertEqual(self.book.snapshot(), before)
        self.open()
        self.advance(1)
        waiting = self.book.snapshot()
        for change in (dict(volume=float("nan")), dict(high=90.), dict(close=True),
                       dict(close=0.), dict(timestamp_ms=1), dict(volume=-1.), dict(extra=True)):
            with self.assertRaises(ValueError):
                self.book.advance(dict(candle(2), **change), DEFAULT)
            self.assertEqual(self.book.snapshot(), waiting)
        self.assertEqual(self.advance(2)["quantity"], 4.)

    def test_repeatable_reconstruction_snapshot_is_detached_and_history_is_bounded(self):
        def reconstruct():
            book = Book()
            book.mark(candle(0), DEFAULT)
            for i in range(32):
                created = book.snapshot()["close_ms"] + 1000
                book.open_order(seq=i+1, side="SELL" if i%2 else "BUY", quantity=1.,
                                created_ms=created, policy=DEFAULT)
                book.advance(candle(i*2+1), DEFAULT)
                book.advance(candle(i*2+2), DEFAULT)
            return book

        restored = reconstruct()
        saved = restored.snapshot()
        self.assertEqual(len(saved["history"]), 30)
        self.assertEqual([e["seq"] for e in saved["history"]], list(range(32, 2, -1)))
        detached = reconstruct().snapshot()
        self.assertEqual(saved, detached)
        self.assertEqual(saved, json.loads(json.dumps(saved, allow_nan=False)))
        saved["history"][0]["price"] = 1
        self.assertEqual(restored.snapshot(), detached)
