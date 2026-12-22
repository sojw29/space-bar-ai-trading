from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import POLICY, _Book, replay
from agents.paper_room_checks import verify_risk
from agents.paper_room_delayed import compare

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_delayed import case, sample
else:
    from test_paper_room import candles
    from test_paper_room_delayed import case, sample


class ExitGuardTests(TestCase):
    def test_thresholds_and_limit_follow_actual_fill_through_delayed_exit(self):
        rows = candles(70)
        for stress, multiplier in (("base",1),("double_cost",2)):
            for size in (55,56,57,67,68,69,70):
                run = case(rows[:size],cost=stress)
                p = run["protection"]
                if size < 57 or size == 70:
                    self.assertIsNone(p)
                    continue
                entry = rows[56]["open"]*(1+multiplier*.0004)
                self.assertEqual(p["entry_ms"],rows[56]["timestamp_ms"])
                self.assertEqual(p["entry_price"],entry)
                self.assertAlmostEqual(p["stop_close"],entry*.994)
                self.assertAlmostEqual(p["take_close"],entry*1.018)
                self.assertEqual(p["limit_bars"],12)
                self.assertEqual(p["held_bars"],size-56)
                self.assertEqual(p["limit_close_ms"],rows[68]["timestamp_ms"])
                if size >= 68:
                    self.assertEqual(run["pending"]["reason"],"TIME_LIMIT")
                    self.assertEqual(run["pending"]["open_ms"],p["limit_close_ms"]+INTERVAL_MS)
        self.assertIsNone(case(rows[:57],decision="WAIT")["protection"])

    def test_guard_catches_suppressed_exits_even_if_mark_and_cash_balance(self):
        original = _Book.close_bar
        for reason in ("STOP","TAKE","VOLATILITY_VETO","OPPOSING_CONSENSUS","DAILY_STOP",
                       "DRAWDOWN_HALT","TIME_LIMIT"):
            rows = candles(70)
            if reason != "TIME_LIMIT":
                price = {"STOP":103.,"TAKE":111.,"DAILY_STOP":80.,"DRAWDOWN_HALT":10.,
                         "VOLATILITY_VETO":90.,"OPPOSING_CONSENSUS":103.}[reason]
                rows[56].update(close=price,low=min(price,rows[56]["low"]),high=max(price,rows[56]["high"]))
            if reason == "OPPOSING_CONSENSUS":
                # Open near the new low so the short vote, not a price stop,
                # is responsible for the exit.
                rows[56].update(open=103.1,volume=2500.)
            args = sample(rows)
            self.assertEqual(compare(*args)["scenarios"]["base"]["rules"]["last_execution"]["reason"],reason)

            def suppress(book,*inputs):
                step = original(book,*inputs)
                if step["reason"] == reason and book.pending:
                    step.update(reason="HOLD",next_intent=None)
                    book.pending = None
                return step

            with self.subTest(reason=reason), patch.object(_Book,"close_bar",suppress):
                with self.assertRaisesRegex(ValueError,"MISSING_PROTECTIVE_EXIT"):
                    compare(*args)

    def test_delayed_book_rejects_reason_or_slot_tampering(self):
        args = sample(candles(70))
        original = _Book.close_bar
        for fault, code in (("label","INVALID_PAPER_EXIT"),("queue","DELAYED_INTENT_MISMATCH"),
                            ("fill","DELAYED_EXECUTION_MISMATCH"),("guard","PAPER_GUARD_MISMATCH")):
            def change(book,*inputs):
                step = original(book,*inputs)
                if step["reason"] == "TIME_LIMIT":
                    if fault == "label":
                        step["reason"] = step["next_intent"]["reason"] = "STOP"
                        book.pending = replace(book.pending, reason="STOP")
                    elif fault == "queue":
                        book.pending = None
                    elif fault == "guard":
                        step["guard"] = "DAILY_STOP"
                if fault == "fill" and step["execution"]:
                    step["execution"]["intent"]["decided_at_ms"] -= INTERVAL_MS
                return step
            with self.subTest(fault=fault),patch.object(_Book,"close_bar",change):
                with self.assertRaisesRegex(ValueError,code):
                    compare(*args)

    def test_rejected_stop_preserves_its_reason_after_price_recovers(self):
        rows = candles(61)
        rows[56].update(low=103.,close=103.,volume=0.)
        retry = case(rows[:59])
        self.assertEqual(retry["last_execution"]["status"],"CAPACITY_REJECTED")
        self.assertEqual(retry["protection"]["held_bars"],3)
        self.assertEqual(retry["pending"]["reason"],"STOP")
        self.assertEqual(case(rows)["last_execution"]["reason"],"STOP")
        self.assertIsNone(case(rows)["protection"])

    def test_same_reason_check_applies_to_immediate_book(self):
        rows = candles(68)
        steps = replay(rows,trace=True)["timeline"]
        exit_step = next(s for s in steps if s["reason"] == "TIME_LIMIT")
        exit_step["reason"] = exit_step["next_intent"]["reason"] = "TAKE"
        with self.assertRaisesRegex(ValueError,"INVALID_PAPER_EXIT"):
            verify_risk(steps,rows)

    def test_display_levels_follow_bar_open_day_and_preserve_latched_stops(self):
        midnight = 1_700_006_400_000
        for low, halted in ((70., False), (10., True)):
            rows = candles(59)
            for i,bar in enumerate(rows):
                bar["timestamp_ms"] = midnight+(i-58)*INTERVAL_MS
            rows[56].update(low=low,close=low,volume=0.)
            steps = replay(rows,trace=True)["timeline"]
            previous = verify_risk(steps[:-1],rows[:-1],with_levels=True)["levels"]
            self.assertEqual(previous["day_start_ms"],midnight-86400000)
            self.assertGreater(previous["day_pnl"],0)
            self.assertTrue(previous["daily_stopped"])
            self.assertEqual(previous["current_drawdown_pct"],0)
            self.assertEqual(previous["drawdown_halted"],halted)
            current = verify_risk(steps,rows,with_levels=True)["levels"]
            self.assertEqual(current["day_start_ms"],midnight)
            self.assertEqual(current["day_open"],steps[-2]["equity"])
            self.assertEqual(current["day_pnl"],steps[-1]["equity"]-steps[-2]["equity"])
            self.assertAlmostEqual(current["daily_floor"],steps[-2]["equity"]*.98)
            self.assertAlmostEqual(current["drawdown_floor"],steps[-2]["equity"]*.95)
            self.assertFalse(current["daily_stopped"])
            self.assertEqual(current["drawdown_halted"],halted)
            self.assertIsNone(current["protection"])

    def test_daily_guard_resets_but_rejected_exit_survives_midnight(self):
        rows = candles(61)
        midnight = (rows[-1]["timestamp_ms"]//86400000+1)*86400000
        for i,bar in enumerate(rows):
            bar["timestamp_ms"] = midnight+(i-58)*INTERVAL_MS
        rows[56].update(low=80.,close=80.,volume=0.)
        self.assertEqual(case(rows[:57])["guard"],"DAILY_STOP")
        after = case(rows[:59])
        self.assertIsNone(after["guard"])
        self.assertEqual(after["pending"]["reason"],"DAILY_STOP")
        self.assertEqual(after["protection"]["limit_bars"],POLICY["max_holding_bars"])
        self.assertIsNone(case(rows)["protection"])
