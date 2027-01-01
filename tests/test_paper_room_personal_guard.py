"""Closed-bar personal paper preflight. All prices and balances are local test fixtures."""
import json
from copy import deepcopy
from datetime import datetime, timedelta
from math import inf, nextafter, sqrt
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_app import market_view
from agents.analysis_paper_book import Book
from agents.analysis_paper_guard import check_bar, check_entry, check_feed, observer_readiness
from agents.analysis_risk_policy import state
from agents.analysis_team import calculate, first_round, frame, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import replay

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


def stricter(**changes):
    defaults = state([])
    limits = dict(defaults["limits"], **changes)
    return dict(defaults, limits=limits, version=1, effective_ms=candles()[0]["timestamp_ms"])


class PersonalGuardTests(TestCase):
    def setUp(self):
        self.bars = candles()
        self.data = report(self.bars)
        self.policy = state([])
        self.book = Book().snapshot()
        self.view = self.data["observations"]["bybit"]

    def denied(self, reason, *, data=None, policy=None, book=None):
        result = check_entry(self.data if data is None else data, self.policy if policy is None else policy,
                             self.book if book is None else book)
        self.assertEqual(result["reason"], reason, result["evidence"]["reasons"])
        self.assertFalse(result["eligible"])
        self.assertEqual((result["quantity"], result["estimate"]), (0., 0.))
        self.assertTrue(result["evidence"]["reasons"])
        json.dumps(result, allow_nan=False)
        return result["evidence"]["reasons"]

    def test_v26_long_estimate_has_exact_costs_and_no_side_effects(self):
        self.data["market"]["meeting"] = replay(self.bars)["latest"]["meeting"]
        self.data["market"]["quantity"] = self.data["quantity"] = 1e7
        before = deepcopy((self.data, self.policy, self.book))
        with patch("socket.socket", side_effect=AssertionError("no network")), \
                patch.object(Book, "open_order", side_effect=AssertionError("no orders")):
            result = check_entry(self.data, self.policy, self.book)
        self.assertEqual(before, (self.data, self.policy, self.book))
        self.assertTrue(result["eligible"])
        self.assertEqual(result["reason"], "READY")
        self.assertEqual(result["evidence"]["verdict"], "LONG")
        self.assertEqual(result["evidence"]["reasons"], [])
        self.assertAlmostEqual(result["price"] * result["quantity"], 1000.)
        self.assertAlmostEqual(result["estimate"], (1000 + .1 + .3) * (1 + .00055))
        for key in ("price", "quantity", "estimate"):
            self.assertIs(type(result[key]), float)
        self.assertEqual(self.book, Book().snapshot())

    def test_real_market_projection_stable_across_polls_and_sensitive_to_inputs(self):
        bars = candles(200)
        bars[-1]["volume"] = 2000.
        data = report(bars)
        data["market"] = market_view(bars)
        view = data["observations"]["bybit"]
        before = check_entry(data, self.policy, self.book)
        self.assertTrue(before["eligible"])
        data["asof"] = view["checked"] = (datetime.fromisoformat(data["asof"]) + timedelta(seconds=35)).isoformat()
        data["news"] = [{"title": "untrusted"}]
        self.assertEqual(check_entry(data, self.policy, self.book), before)
        proof = before["evidence"]
        bars[0]["volume"] += 1
        revised = check_entry(data, self.policy, self.book)["evidence"]
        for key in ("market_id", "bars_id", "shield_id", "executor_id"):
            self.assertNotEqual(proof[key], revised[key])
        bars[0]["volume"] -= 1
        view["ledger"]["rejected"] += 1
        ledger = check_entry(data, self.policy, self.book)["evidence"]
        self.assertNotEqual(proof["ledger_id"], ledger["ledger_id"])
        owner = check_entry(data, stricter(), self.book)["evidence"]
        self.assertNotEqual(owner["policy_id"], ledger["policy_id"])
        self.assertNotEqual(owner["risk_id"], ledger["risk_id"])
        self.assertNotIn("asof", proof)

    def test_recompute_review_not_votes_or_report_verdict(self):
        self.bars[-1]["volume"] = 1000.
        data = report(self.bars)
        data["verdict"] = "LONG"
        self.denied("NO_LONG", data=data)
        data["market"]["meeting"] = replay(candles())["latest"]["meeting"]
        self.denied("CALCULATION_FAILED", data=data)

    def test_current_observer_label_does_not_grant_entry_or_use_personal_limits(self):
        data = report(candles(56))
        original = deepcopy(data)
        close = data["market"]["close_ms"]
        self.assertEqual(observer_readiness(data),
                         dict(state="POSITION_OPEN", close_ms=close, gap_bars=0))
        self.assertEqual(data, original)
        self.assertIsNone(check_feed(data, self.policy))  # A pending buy has a separate gate.
        self.assertIn("POSITION_OPEN", self.denied("SHIELD_VETO", data=data))
        self.assertEqual(observer_readiness(self.data),
                         dict(state="MATCHED", close_ms=close-INTERVAL_MS, gap_bars=0))
        book = data["observations"]["bybit"]["ledger"]
        for key, reason in (("daily_stopped", "DAILY_STOP"), ("drawdown_halted", "DRAWDOWN_HALT")):
            book["levels"][key] = True
            self.assertEqual(observer_readiness(data)["state"], reason)
            book["levels"][key] = False
        book["levels"]["day_pnl"] += 1
        self.assertEqual(observer_readiness(data)["state"], "INVALID_RISK")
        book["costs"]["total"] += 1
        self.assertEqual(observer_readiness(data)["state"], "INVALID_LEDGER")

    def test_observer_freshness_uses_bar_closes_not_verification_time(self):
        close = self.view["close_ms"]
        def describe(**changes):
            return observer_readiness(dict(self.data, observations={"bybit":dict(self.view, **changes)}))
        for count in (1, 4, 26):
            stamp = close-count*INTERVAL_MS
            for source in ("DELAYED", "FAILED"):
                status = describe(status=source, close_ms=stamp)
                self.assertEqual(status, dict(state=source, close_ms=stamp, gap_bars=count))
        for changes, reason in (
                (dict(close_ms=close+INTERVAL_MS), "UNVERIFIED"),
                (dict(close_ms=close-1), "UNVERIFIED"),
                (dict(close_ms=float(close)), "UNVERIFIED"),
                (dict(close_ms=close-INTERVAL_MS), "UNVERIFIED"),
                (dict(status="DELAYED"), "UNVERIFIED"),
                (dict(orders_enabled=True), "UNVERIFIED"),
                (dict(paper_only=False), "UNVERIFIED"),
                (dict(checked="2023-01-01T00:00:00"), "UNVERIFIED"),
                (dict(checked="2099-01-01T00:00:00+00:00"), "UNVERIFIED"),
                (dict(chart_check={}), "NO_COMPARISON"),
                (dict(chart_check=dict(status="DIFFERENT")), "PRICE_CONFLICT"),
                (dict(chart_check=dict(status="MATCHED", differences=1)), "UNVERIFIED"),
                (dict(ledger=dict(self.view["ledger"],close=1)), "PRICE_CONFLICT"),
                (dict(ledger={}), "UNVERIFIED")):
            with self.subTest(changes=list(changes), reason=reason):
                self.assertEqual(describe(**changes)["state"], reason)

    def test_observer_diagnostic_excludes_private_and_untrusted_input(self):
        self.assertEqual(observer_readiness(dict(self.data, observations={"okx":self.view})), {"state":"MISSING"})
        for change, reason in ((dict(source="CSV",status="HISTORY"),"HISTORY"),
                               (dict(source="BYBIT",status="HISTORY"),"STALE_MARKET"),
                               (dict(status="DELAYED"),"STALE_MARKET"),
                               (dict(live_trading_approved=True),"UNVERIFIED"),
                               (dict(symbol="ETHUSDT"),"UNVERIFIED"),
                               (dict(observations=None),"UNVERIFIED")):
            self.assertEqual(observer_readiness(dict(self.data, **change)), dict(state=reason))
        for status in ("PENDING", "UNVERIFIED", "PRIVATE_CODE"):
            data = dict(self.data, observations={"bybit":{"status":status, "owner":"NEVER_SHOW"}})
            self.assertEqual(observer_readiness(data), dict(state="PENDING" if status=="PENDING" else "UNVERIFIED"))
        data = dict(self.data, owner="NEVER_SHOW", risk={"halted":True}, desk=dict(observer={"state":"MATCHED"}))
        data["observations"] = {"bybit":dict(self.view, chart_check={"status":"DIFFERENT"})}
        self.assertEqual(observer_readiness(data)["state"], "PRICE_CONFLICT")
        self.assertIsNotNone(check_feed(data,self.policy))
        self.assertNotIn("NEVER_SHOW", json.dumps(observer_readiness(data)))

    def test_contradictory_match_never_clears_new_or_pending_entry(self):
        for change in (dict(differences=1), dict(differences=False), dict(differences=0.0),
                       dict(differences=0, fields=["close"]), dict(fields=[]),
                       dict(first_close_ms=self.view["close_ms"]), dict(first_close_ms=None)):
            with self.subTest(change=change):
                self.view["chart_check"] = dict(status="MATCHED", **change)
                before = deepcopy(self.data)
                self.assertEqual(observer_readiness(self.data), {"state": "UNVERIFIED"})
                self.assertEqual(check_feed(self.data, self.policy), "MISSING_LEDGER")
                self.denied("MISSING_LEDGER")
                self.assertEqual(self.data, before)
        for check in (dict(status="MATCHED"), dict(status="MATCHED", differences=0)):
            self.view["chart_check"] = check
            self.assertEqual(observer_readiness(self.data)["state"], "MATCHED")
            self.assertIsNone(check_feed(self.data, self.policy))
            self.assertTrue(check_entry(self.data, self.policy, self.book)["eligible"])

    def test_scope_clock_and_current_observer_required(self):
        for change in (dict(source="CSV", status="HISTORY"), dict(status="DELAYED")):
            data = dict(self.data, **change)
            self.denied("STALE_MARKET", data=data)
            self.assertEqual(check_feed(data, self.policy), "STALE_MARKET")
        for change in (dict(paper_only=False), dict(orders_enabled=True),
                       dict(live_trading_approved=True), dict(symbol="ETHUSDT")):
            data = dict(self.data, **change)
            self.denied("INVALID_BARS", data=data)
            self.assertIsNotNone(check_feed(data, self.policy))
        for change in (dict(close_ms=self.view["close_ms"] - INTERVAL_MS),
                       dict(status="DELAYED"), dict(chart_check=dict(status="MISMATCH")),
                       dict(ledger=dict(self.view["ledger"], close=123.)), dict(orders_enabled=True),
                       dict(checked="2099-01-01T00:00:00+00:00")):
            data = dict(self.data, observations={"bybit": dict(self.view, **change)})
            self.denied("MISSING_LEDGER", data=data)
            self.assertEqual(check_feed(data, self.policy), "MISSING_LEDGER")

    def test_observer_integrity_and_daily_and_drawdown_latches_apply_to_pending(self):
        data = report(candles(56))
        self.assertIn("POSITION_OPEN", self.denied("SHIELD_VETO", data=data))
        self.assertIsNone(check_feed(data, self.policy))
        self.assertIsNone(check_feed(data, stricter(participation_bps=1, exposure_bps=1)))
        ledger = data["observations"]["bybit"]["ledger"]
        for key, reason in (("daily_stopped", "DAILY_STOP"), ("drawdown_halted", "DRAWDOWN_HALT")):
            ledger["levels"][key] = True
            self.assertEqual(check_feed(data, self.policy), reason)
            self.assertIn(reason, self.denied("SHIELD_VETO", data=data))
            ledger["levels"][key] = False
        ledger["levels"]["day_pnl"] += 1
        self.assertEqual(check_feed(data, self.policy), "INVALID_RISK")
        ledger["costs"]["total"] += 1
        self.assertEqual(check_feed(data, self.policy), "INVALID_LEDGER")
        self.assertIn("INVALID_LEDGER", self.denied("SHIELD_VETO", data=data))

    def test_both_independent_checks_and_integrity_required(self):
        vetoes = (("EXPOSURE_REJECTED", stricter(exposure_bps=1000)),
                  ("CAPACITY_REJECTED", stricter(participation_bps=1)),
                  ("VOLATILITY_VETO", stricter(volatility_bps=1)))
        for reason, policy in vetoes:
            self.assertIn(reason, self.denied("SHIELD_VETO", policy=policy))
        rows = first_round(frame(self.data), calculate, ("SHIELD", "EXECUTOR"))
        for index in (0, 1):
            altered = deepcopy(rows)
            altered[index]["metrics"]["close"] += 1
            with patch("agents.analysis_paper_guard.first_round", return_value=altered):
                self.denied("CALCULATION_FAILED")
        with patch("agents.analysis_paper_guard.calculate", side_effect=ArithmeticError("private")):
            self.assertEqual(self.denied("SHIELD_VETO"), ["CALCULATION_FAILED"])

    def test_halt_and_invalid_configuration_fail_closed(self):
        halted = dict(stricter(), halted=True)
        self.denied("ADMIN_STOP", policy=halted)
        self.assertEqual(check_feed(self.data, halted), "ADMIN_STOP")
        future = dict(stricter(), effective_ms=self.view["close_ms"] + 11000)
        self.denied("INVALID_POLICY", policy=future)
        for policy in (dict(self.policy, version=False), {}, stricter(daily_bps=201),
                       stricter(exposure_bps=True), dict(self.policy, effective_ms=1)):
            self.denied("INVALID_POLICY", policy=policy)
            self.assertEqual(check_bar(self.bars, policy), "INVALID_POLICY")
            self.assertEqual(check_feed(self.data, policy), "INVALID_POLICY")

    def test_personal_mark_sizing_and_capacity_do_not_use_observer_equity(self):
        snapshot = Book()
        snapshot.mark(self.bars[-2], self.policy)
        personal = snapshot.snapshot()
        personal.update(cash=11000., equity=11000., peak=11000., realized=1000.)
        result = check_entry(self.data, self.policy, personal)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["evidence"]["book_id"], identity(personal))
        self.assertNotEqual(result["evidence"]["book_id"], identity(self.book))
        self.assertAlmostEqual(result["quantity"] * result["price"], 1100.)
        self.assertAlmostEqual(result["estimate"], 1100 * 1.0004 * 1.00055)
        # 50 bps of 2,000 BTC fits the observer, but not this larger account.
        policy = stricter(participation_bps=50)
        self.assertTrue(check_entry(self.data, policy, self.book)["eligible"])
        self.denied("CAPACITY_REJECTED", policy=policy, book=personal)
        self.denied("POSITION_OPEN", book=dict(personal, quantity=.1))
        self.denied("ORDER_PENDING", book=dict(personal, pending={"side": "SELL"}))
        for update in (dict(price=999.), dict(cash=10999.), dict(average_entry=.01), dict(quantity=-1.),
                       dict(peak=10000.), dict(day_open=0), dict(close_ms=self.view["close_ms"]+INTERVAL_MS),
                       dict(realized=0.), dict(fees=-1.), dict(daily_stopped=0)):
            self.denied("INVALID_LEDGER", book=dict(personal, **update))
        self.denied("CALCULATION_FAILED", book=dict(personal, equity=float("nan")))

    def test_personal_inclusive_stops_and_idle_utc_rollover(self):
        current = self.bars[-1]
        marked = dict(self.book, price=current["close"], close_ms=self.view["close_ms"])
        losing = dict(marked, equity=9900., cash=9900., realized=-100.)
        self.denied("DAILY_STOP", policy=stricter(daily_bps=100), book=losing)
        self.denied("DRAWDOWN_HALT", policy=stricter(drawdown_bps=100), book=losing)
        self.denied("DAILY_STOP", book=dict(marked, daily_stopped=True))
        # A prior close at UTC midnight is the final bar of the preceding day.
        midnight = current["timestamp_ms"] // 86_400_000 * 86_400_000
        mark = next(bar for bar in self.bars if bar["timestamp_ms"] + INTERVAL_MS == midnight)
        prior = dict(losing, daily_stopped=True, close_ms=midnight, price=mark["close"])
        self.assertTrue(check_entry(self.data, stricter(daily_bps=100), prior)["eligible"])
        self.denied("DRAWDOWN_HALT", book=dict(prior, drawdown_halted=True))

    def test_guard_matches_book_at_projected_inclusive_loss_floors(self):
        quote = check_entry(self.data, self.policy, self.book)
        quantity = quote["quantity"]
        projected = 10000. - quote["estimate"] + quantity * quote["price"]
        self.assertAlmostEqual(projected, 9999.04978)
        for key, reason, bps in (("daily_bps", "DAILY_STOP", 1), ("daily_bps", "DAILY_STOP", 200),
                                 ("drawdown_bps", "DRAWDOWN_HALT", 1), ("drawdown_bps", "DRAWDOWN_HALT", 500)):
            policy = stricter(**{key: bps})
            level = projected / (1 - bps/10000)
            for value in (nextafter(level, -inf), level, nextafter(level, inf)):
                with self.subTest(key=key, bps=bps, value=value):
                    book = Book()
                    book.mark(self.bars[-1], policy)
                    book.peak = value
                    if key == "daily_bps":
                        book.day_open = value
                    request = dict(seq=1, side="BUY", quantity=quantity, policy=policy,
                                   created_ms=book.close_ms+20000)
                    if value < level:
                        self.assertTrue(check_entry(self.data, policy, book.snapshot())["eligible"])
                        book.open_order(**request)
                        self.assertIsNotNone(book.snapshot()["pending"])
                    else:
                        self.denied(reason, policy=policy, book=book.snapshot())
                        with self.assertRaisesRegex(ValueError, reason):
                            book.open_order(**request)
                        self.assertIsNone(book.snapshot()["pending"])

    def test_bar_validates_full_sequence_and_rechecks_unrounded_apex(self):
        end = self.view["close_ms"]
        for shift in (-1, 0, 1):
            policy = dict(stricter(), effective_ms=end + shift)
            self.assertEqual(check_bar(self.bars, policy), None if shift < 0 else "INVALID_POLICY")
        self.assertIsNone(check_bar(candles(201), self.policy))
        damaged = candles(201)
        damaged[0]["timestamp_ms"] -= INTERVAL_MS
        self.assertEqual(check_bar(damaged, self.policy), "INVALID_BARS")
        self.assertEqual(check_bar(self.bars[:-1], self.policy), "INVALID_BARS")
        prior = flat()
        for bps in (100, 200):
            policy = self.policy if bps == 200 else stricter(volatility_bps=bps)
            for delta, reason in ((-1e-10, None), (1e-10, "VOLATILITY_VETO")):
                last = 100 * (1 + sqrt(20)*bps/10000 + delta)
                prior[-1].update(high=last, close=last)
                self.assertEqual(check_bar(prior, policy), reason)
        prior[-1]["close"] = float("nan")
        self.assertEqual(check_bar(prior, self.policy), "INVALID_BARS")
        with patch("agents.analysis_paper_guard.run", side_effect=ArithmeticError):
            self.assertEqual(check_bar(self.bars, self.policy), "CALCULATION_FAILED")
