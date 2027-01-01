"""Local V26 quotes and real paper engine replay, without a server or network."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from math import fsum
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_audit import audit_history, conflicts_with_history, plan, prepare, readiness, verify_pending
from agents.analysis_desk_evidence import run
from agents.analysis_paper_session import Personal, _check, attach_check
from agents.analysis_risk_policy import change, state
from agents.analysis_team import canonical
from agents.analysis_team_answers import answer
from agents.analysis_team_dialogue import prepare as brief, summary
from agents.analysis_team_instructions import route
from agents.analysis_team_session import research
from agents.analysis_trade_review import _screening, order_review, outcomes, paper_windows, review, submission_cycle
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room import INITIAL_EQUITY

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_audit_history import _committee, _grade
    from .test_paper_room_review_memory import _append
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_audit_score import fixture
    from test_paper_room_audit_history import _committee, _grade
    from test_paper_room_review_memory import _append
    from test_paper_room_team_controls import report


class _Tape:
    def __init__(self):
        self.events = []
        self.personal = Personal([])
        self.bars = candles(65)
        self.at(55)

    def at(self, n):
        self.market = report(self.bars[:n])
        self.close = self.market["market"]["close_ms"]
        self.now = self.close+10_000

    def append(self, kind, data):
        # Persist each snapshot independently, as separate JSON rows would.
        event = dict(kind=kind, data=deepcopy(data), seq=len(self.events)+1, created_ms=self.now)
        self.personal.apply(event)
        self.events.append(event)
        return event["seq"]

    def submit(self):
        quote = _check(self.market, state(self.events), self.personal.book.snapshot())
        return self.append("SUBMIT", dict(agent="ALL", source="BYBIT", symbol="BTCUSDT", status="CURRENT",
                           close_ms=self.close, asof=self.market["asof"], rows=run(self.market["market"], "ALL"),
                           audit_bars=deepcopy(self.bars[:55]), paper_check=quote))

    def command(self, name, **args):
        data = self.personal.prepare(dict(action=name, **args), self.events, self.market, self.now)
        return self.append(name.upper(), data)

    def buy(self):
        return self.command("paper_buy", submission=self.submit(), mode="MARKET")

    def exit(self):
        self.at(57)
        self.command("paper_sync")
        self.command("paper_sell")
        self.at(59)
        self.command("paper_sync")

    def audit(self):
        self.at(62)
        return self.append("AUDIT", prepare(self.events, self.market, self.now))

    def items(self):
        return review(self.events, self.now)["items"]


class TradeReviewTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def invalid(self, events, now=None):
        with self.assertRaisesRegex(ValueError, "^TRADE_REVIEW_INVALID$"):
            review(events, self.t.now if now is None else now)
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(events, self.t.now if now is None else now)

    def test_replay_all_costs_and_independent_price_window(self):
        t = self.t
        entry = t.bars[56]["close"]
        t.bars[58].update(low=entry, close=entry+.10)
        t.buy()
        t.exit()
        before = canonical(t.events)
        result = review(t.events, t.now)
        self.assertEqual(result, dict(source="BYBIT", symbol="BTCUSDT", asof_ms=t.now, items=t.items()))
        self.assertEqual(before, canonical(t.events))
        item, = result["items"]
        self.assertEqual(item, dict(t.events[-1]["data"]["outcome"], sync_seq=5, created_ms=t.now,
                                    grade="PENDING", audit_seq=None, start_ms=t.bars[56]["timestamp_ms"],
                                    end_ms=t.bars[62]["timestamp_ms"], change_pct=None))
        self.assertEqual(len(item), 17)
        quantity = 1000 / t.bars[54]["close"]
        self.assertAlmostEqual(item["gross"], .10*quantity)
        self.assertAlmostEqual(item["net"], quantity*((entry+.10)*.9996*.99945 - entry*1.0004*1.00055))
        self.assertAlmostEqual(item["net"], item["gross"]-item["fees"]-item["spread"]-item["slippage"])
        self.assertLess(item["net"], 0)
        self.assertEqual(review(t.events, item["end_ms"]-1)["items"][0]["grade"], "PENDING")
        self.assertEqual(review(t.events, item["end_ms"])["items"], [dict(item, grade="READY")])
        seq = t.audit()
        move = 100*(t.bars[61]["close"]/t.bars[56]["open"]-1)
        self.assertGreater(move, 0)
        self.assertEqual(t.items(), [dict(item, grade="SCORED", audit_seq=seq, change_pct=move)])

    def test_only_buy_submission_not_other_same_close_opinions(self):
        t = self.t
        t.submit()
        t.buy()
        t.submit()
        t.exit()
        t.audit()
        self.assertEqual([r["seq"] for r in t.events[-1]["data"]["records"]], [1, 2, 4])
        self.assertEqual([i["submission"] for i in t.items()], [2])
        # Even a self-consistent relabelling of the outcome and buy must
        # not reassign a trade to an earlier, identical ballot.
        t.events[2]["data"]["submission"] = t.events[-2]["data"]["outcome"]["submission"] = 1
        self.invalid(t.events)

    def test_consistent_order_and_quote_still_require_original_personal_allocation(self):
        t = self.t
        t.buy()
        t.exit()
        # A second entry sizes from the actual post-settlement equity, not
        # the starting balance. Cancellation leaves no fill to reveal a drift.
        t.bars = [dict(b, timestamp_ms=b["timestamp_ms"]+65*I) for b in t.bars]
        t.at(55)
        t.command("paper_buy", submission=t.submit(), mode="LIMIT")
        t.command("paper_cancel")
        original = outcomes(t.events, t.now)
        buy = original["orders"][0]
        self.assertEqual(buy["status"], "CANCELLED")
        self.assertNotEqual(buy["quantity"], original["orders"][-1]["quantity"])
        self.assertEqual(buy["quantity"], t.personal.book.snapshot()["equity"]*.1 / buy["limit"])
        for resize in (False, True):
            with self.subTest(resize=resize):
                events = deepcopy(t.events)
                quote = events[-3]["data"]["paper_check"]
                quote["estimate"] /= 2
                if resize:
                    quote["quantity"] /= 2
                    events[-2]["data"]["quantity"] = quote["quantity"]
                with self.assertRaisesRegex(ValueError, "^ORDER_REVIEW_INVALID$"):
                    order_review(events, t.now)
                self.invalid(events)
        self.assertEqual(outcomes(t.events, t.now), original)

    def test_old_unpinned_submission_keeps_its_actual_outcome_only(self):
        t = self.t
        t.buy()
        t.exit()
        del t.events[0]["data"]["audit_bars"]
        t.at(65)
        item, = t.items()
        self.assertEqual(item["grade"], "UNPINNED")
        for key in ("audit_seq", "start_ms", "end_ms", "change_pct"):
            self.assertIsNone(item[key])
        self.assertEqual(item["net"], t.personal.book.snapshot()["realized"])
        result = outcomes(t.events, t.now)
        self.assertEqual((result["items"][0]["state"], result["settlements"]), ("CLOSED", [item]))
        self.assertEqual(result["audit"]["items"][0]["status"], "UNPINNED")
        self.assertNotIn("audit_bars", t.events[0]["data"])
        t.events[0]["data"]["rows"]["ATLAS"]["result"] = "changed"
        self.invalid(t.events)

    def test_empty_cancel_and_partial_exit_are_not_closed_cycles(self):
        t = self.t
        self.assertEqual(t.items(), [])
        t.buy()
        t.command("paper_cancel")
        self.assertEqual(t.items(), [])
        t = _Tape()
        t.bars[58]["volume"] = 100.
        t.buy()
        t.exit()
        self.assertGreater(t.personal.book.snapshot()["quantity"], 0)
        self.assertEqual(t.items(), [])
        t.at(60)
        t.command("paper_sync")
        result, = t.items()
        self.assertEqual(result["closed_ms"], t.close)
        self.assertEqual(result["net"], t.personal.book.snapshot()["realized"])

    def test_more_than_thirty_trades_no_display_cap_and_no_lost_costs(self):
        t = self.t
        for count in range(31):
            if count:
                t.bars = [dict(bar, timestamp_ms=bar["timestamp_ms"]+65*I) for bar in t.bars]
                t.at(55)
            t.buy()
            t.exit()
        self.assertEqual(len(t.personal.closed), 30)
        items = t.items()
        self.assertEqual([r["sync_seq"] for r in items], list(range(155, 0, -5)))
        self.assertEqual([r["submission"] for r in items], list(range(151, 0, -5)))
        snapshot = t.personal.book.snapshot()
        self.assertAlmostEqual(sum(r["net"] for r in items), snapshot["cash"]-INITIAL_EQUITY)
        for key in ("fees", "spread", "slippage"):
            self.assertAlmostEqual(sum(r[key] for r in items), snapshot[key])
        self.assertEqual([r["grade"] for r in items], ["PENDING"]+["READY"]*30)
        result = outcomes(t.events, t.now)
        self.assertEqual(result["settlements"], items)
        self.assertEqual(len(result["orders"]), 62)
        self.assertEqual([i["seq"] for i in result["items"]], list(range(151, 0, -5)))
        self.assertEqual({i["state"] for i in result["items"]}, {"CLOSED"})

    def test_delayed_sync_must_reconcile_even_after_the_position_goes_flat(self):
        t = self.t
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        t.at(63)
        t.command("paper_sync")
        original = outcomes(t.events, t.now)
        self.assertEqual(original["settlements"][0]["closed_ms"], t.close-4*I)
        self.assertEqual(paper_windows(t.events, t.now)[1]["bars"], t.bars[55:62])
        for case in ("gap", "bridge_only", "excess_indirect", "boolean"):
            with self.subTest(case=case):
                events = deepcopy(t.events)
                sync = events[-1]["data"]
                if case == "gap":
                    # The sale and the final flat mark still reconcile. Neither
                    # the balance nor its digest proves this candle was present.
                    del sync["bars"][-2]
                    self.assertEqual(Personal(events).book.snapshot(), t.personal.book.snapshot())
                elif case == "bridge_only":
                    sync.update(bridged=len(sync["bars"]), indirect=0)
                elif case == "excess_indirect":
                    sync.update(bridged=1, indirect=2)
                else:
                    sync.update(bridged=1, indirect=False)
                self.invalid(events)
                with self.assertRaisesRegex(ValueError, "^ORDER_REVIEW_INVALID$"):
                    order_review(events, t.now)
                with self.assertRaisesRegex(ValueError, "^TRADE_REVIEW_INVALID$"):
                    paper_windows(events, t.now)
        # Optional recovery metadata does not change attribution. It only
        # precludes using that sync as direct price evidence.
        for metadata in (dict(bridged=1), dict(bridged=2, indirect=1)):
            events = deepcopy(t.events)
            events[-1]["data"].update(metadata)
            self.assertEqual(outcomes(events, t.now), original)
            self.assertEqual(paper_windows(events, t.now), {})

    def test_damaged_evidence_clocks_costs_and_sequences_fail_closed(self):
        t = self.t
        t.buy()
        t.exit()
        t.audit()
        self.invalid(t.events, t.now-1)
        self.invalid(t.events, float(t.now))
        self.invalid(t.events+[t.events[-1]])
        self.invalid(t.events[1:])
        for index, key, bad in ((0, "source", "CSV"), (0, "symbol", "ETHUSDT"),
                                (1, "evidence_id", "a"*64), (2, "source", "OKX"),
                                (3, "symbol", "ETHUSDT"), (4, "settlement_id", "b"*64),
                                (4, "asof_ms", t.now), (4, "close_ms", t.now-I)):
            with self.subTest(index=index, field=key):
                events = deepcopy(t.events)
                events[index]["data"][key] = bad
                self.invalid(events)
        for key in ("submission", "fees", "spread", "slippage", "net", "gross", "closed_ms"):
            events = deepcopy(t.events)
            events[4]["data"]["outcome"][key] += 1
            self.invalid(events)
        events = deepcopy(t.events)
        events[1]["data"]["policy"]["limits"]["daily_bps"] -= 1
        self.invalid(events)
        events = deepcopy(t.events)
        events[-1]["data"]["records"][0]["digest"] = "0"*64
        self.invalid(events)
        # A changed volume can leave the price score unchanged. Contradictory
        # OHLCV for the same time in the receipt and fills still invalidates it.
        events = deepcopy(t.events)
        events[-1]["data"]["records"][0]["bars"][0]["volume"] += 1
        self.invalid(events)


class OutcomeTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))

    def document(self, t):
        before = canonical(t.events)
        doc = outcomes(t.events, t.now)
        self.assertEqual(canonical(t.events), before)
        self.assertEqual(doc, dict(format="SPACE_BAR_OUTCOMES_V1", asof_ms=t.now,
                                   audit=audit_history(t.events, t.now)["audit"],
                                   orders=order_review(t.events, t.now)["items"],
                                   settlements=t.items(), items=doc["items"]))
        for private in ("PRIVATE_", "request_id", "digest", "audit_bars", "paper_check",
                        "opinions", "settlement_id", "event_seq"):
            self.assertNotIn(private, canonical(doc))
        book = t.personal.book.snapshot()
        self.assertAlmostEqual(sum(i["fees"] for i in doc["items"]), book["fees"])
        self.assertAlmostEqual(sum(i["held"] for i in doc["items"]), book["quantity"])
        return doc

    def test_no_order_screening_uses_submission_not_later_risk_or_price_result(self):
        screens = []
        for bps in (1900, 1):
            t = _Tape()
            limits = dict(state([])["limits"], exposure_bps=bps)
            t.append("RISK_SET", change(dict(action="risk_set", limits=limits), t.events, None, None))
            seq = t.submit()
            first = outcomes(t.events, t.now)["items"][0]
            self.assertEqual((first["seq"], first["state"]), (seq, "NO_ORDER"))
            screens.append(first["screening"])
            # A later emergency stop in this very slot cannot rewrite a quote.
            t.append("RISK_STOP", {})
            t.submit()
            t.audit()
            doc = self.document(t)
            later, original = doc["items"]
            self.assertEqual(original, first)
            self.assertEqual(later["screening"], dict(reason="ADMIN_STOP", reasons=["ADMIN_STOP"]))
            self.assertTrue(all(r["status"] == "SCORED" for r in doc["audit"]["items"]))
            self.assertFalse(doc["orders"] or doc["settlements"])
        self.assertEqual(screens, [dict(reason="READY", reasons=[]),
                                   dict(reason="SHIELD_VETO", reasons=["EXPOSURE_REJECTED"])])

    def test_optional_screening_is_redacted_and_never_assumed(self):
        t = _Tape()
        t.submit()
        data = t.events[0]["data"]
        quote = data["paper_check"]
        def screen():
            return outcomes(t.events, t.now)["items"][0].get("screening")

        self.assertEqual(screen(), dict(reason="READY", reasons=[]))
        for key in ("paper_check", "audit_bars"):
            saved = data.pop(key)
            self.assertIsNone(screen())
            data[key] = saved
        t.events[0]["created_ms"] += I
        self.assertNotIn("screening", outcomes(t.events, t.now+I)["items"][0])
        t.events[0]["created_ms"] -= I
        for patch in (dict(eligible=1), dict(eligible=False), dict(reason="PRIVATE_"),
                      dict(reasons=["PRIVATE_"]), dict(policy_version=1), dict(policy_version=False),
                      dict(quantity=True), dict(price=quote["price"]+1), dict(estimate=-1),
                      dict(quantity=quote["quantity"]/2), dict(estimate=quote["estimate"]/2),
                      dict(evidence_id="PRIVATE_"), dict(extra="PRIVATE_")):
            data["paper_check"] = dict(quote, **patch)
            self.assertIsNone(screen(), patch)
        data["paper_check"] = dict(eligible=False, reason="PAPER_STALE", policy_version=0)
        self.assertEqual(screen(), dict(reason="PAPER_STALE", reasons=[]))
        veto = dict(quote, eligible=False, quantity=0., estimate=0., reason="SHIELD_VETO")
        for reasons in ([], ["PRIVATE_"], ["DAILY_STOP"]*2, ["READY"], "DAILY_STOP", [False]):
            data["paper_check"] = dict(veto, reasons=reasons)
            self.assertIsNone(screen(), reasons)

    def test_unsubstantiated_private_denials_cannot_change_no_order_attribution(self):
        t = _Tape()
        t.submit()
        t.audit()
        data = t.events[0]["data"]
        quote = data["paper_check"]
        original = self.document(t)
        self.assertEqual(original["items"][0].pop("screening"), dict(reason="READY", reasons=[]))
        self.assertEqual(original["audit"]["scored"], 1)
        self.assertFalse(original["orders"])
        for reason in ("POSITION_OPEN", "CAPACITY_REJECTED", "EXPOSURE_REJECTED",
                       "DAILY_STOP", "DRAWDOWN_HALT", "INVALID_LEDGER", "ORDER_PENDING"):
            with self.subTest(reason=reason):
                data["paper_check"] = dict(quote, eligible=False, quantity=0., estimate=0.,
                                           reason=reason, reasons=[reason])
                # A contradiction removes only this optional explanation.
                self.assertEqual(self.document(t), original)
        t.at(63)
        _append(t.events, t.market, "research")
        request = dict(agent="MEMORY", task="ASK", question="7인 제출 #1의 주문 거부 이유는?",
                       round_seq=len(t.events), reply_seq=0)
        text = brief(request, t.events)["replies"][0]["answer"]
        self.assertIn("근거를 확인할 수 없습니다", text)
        self.assertNotIn("대기 주문 존재", text)

    def test_direct_rejections_use_the_same_owner_check_and_exact_reason(self):
        # Isolate the private check at publication. An observer can pass
        # despite different private funds, quantities or owner loss floors.
        gain = dict(cash=11000., equity=11000., peak=11000., realized=1000.)
        loss = dict(cash=9900., equity=9900., realized=-100.)
        for reason, changes, fields in (
            ("ORDER_PENDING", {}, dict(pending={"side": "BUY"})),
            ("POSITION_OPEN", {}, dict(quantity=.25)),
            ("INVALID_LEDGER", {}, dict(price=1.)),
            ("CAPACITY_REJECTED", dict(participation_bps=50), gain),
            ("DAILY_STOP", dict(daily_bps=100), loss),
            ("DRAWDOWN_HALT", dict(drawdown_bps=100), loss),
            ("EXPOSURE_REJECTED", dict(exposure_bps=1000), {}),
        ):
            with self.subTest(reason=reason):
                t = _Tape()
                if changes:
                    limits = dict(state([])["limits"], **changes)
                    t.append("RISK_SET", change(dict(action="risk_set", limits=limits), t.events, None, None))
                snapshot = dict(t.personal.book.snapshot(), close_ms=t.close, price=t.bars[54]["close"])
                snapshot.update(fields)
                quote = _check(t.market, state(t.events), snapshot)
                seq = t.submit()
                data = t.events[-1]["data"]
                data["paper_check"] = quote
                if reason == "EXPOSURE_REJECTED":
                    # Today the public check reaches this cap first. Keep
                    # its nested reason intact and separately exercise the
                    # compatible direct code against the same private limit.
                    self.assertEqual(quote["reason"], "SHIELD_VETO")
                    self.assertEqual(_screening(t.events, seq, snapshot),
                                     dict(reason="SHIELD_VETO", reasons=[reason]))
                    data["paper_check"] = quote = dict(quote, reason=reason)
                self.assertEqual(quote["reason"], reason)
                self.assertEqual(_screening(t.events, seq, snapshot), dict(reason=reason, reasons=[reason]))
                data["paper_check"] = dict(quote, price=0.)
                self.assertIsNone(_screening(t.events, seq, snapshot))
                other = "DAILY_STOP" if reason != "DAILY_STOP" else "DRAWDOWN_HALT"
                data["paper_check"] = dict(quote, reason=other, reasons=[other])
                self.assertIsNone(_screening(t.events, seq, snapshot))

    def test_observer_invalid_ledger_is_not_a_private_rejection(self):
        t = _Tape()
        t.market["observations"]["bybit"]["ledger"]["costs"]["total"] += 1.
        t.submit()
        self.assertEqual(self.document(t)["items"][0]["screening"],
                         dict(reason="SHIELD_VETO", reasons=["INVALID_LEDGER"]))

    def test_revised_old_mark_can_block_entry_beyond_retained_window(self):
        t = _Tape()
        t.buy()
        t.exit()
        snapshot = t.personal.book.snapshot()
        self.assertEqual(snapshot["close_ms"], t.bars[58]["timestamp_ms"] + I)
        for n in (113, 114):
            with self.subTest(n=n):
                t.bars = candles(n)
                t.bars[58]["close"] += .01
                t.bars[-1]["volume"] = 4000.
                t.at(n)
                data = fixture(t.bars)[1]["data"]
                attach_check(data, t.market, t.events, t.now)
                self.assertEqual(data["paper_check"]["reason"], "INVALID_LEDGER")
                conflict = conflicts_with_history(t.events, data["audit_bars"])
                if n == 113:
                    # Last mark is the first saved bar. Preflight is reproducible
                    # but publication must already reject the disputed history.
                    self.assertTrue(conflict)
                    prefix = t.events + [dict(data=data)]
                    self.assertEqual(_screening(prefix, len(prefix), snapshot),
                                     dict(reason="INVALID_LEDGER", reasons=["INVALID_LEDGER"]))
                else:
                    # The live check also saw one older bar, which is no longer
                    # in the 55 saved bars. Never infer a denial or approval.
                    self.assertFalse(conflict)
                    t.append("SUBMIT", data)
                    doc = self.document(t)
                    self.assertEqual(doc["items"][0]["state"], "NO_ORDER")
                    self.assertNotIn("screening", doc["items"][0])
                    self.assertEqual(len(doc["settlements"]), 1)
                    self.assertEqual(t.events[-1]["data"]["paper_check"], data["paper_check"])

    def test_same_close_prior_buy_distinct_from_later_no_order(self):
        t = _Tape()
        t.buy()
        t.submit()
        t.command("paper_cancel")
        later, prior = self.document(t)["items"]
        self.assertEqual((later["state"], prior["state"]), ("NO_ORDER", "UNFILLED"))
        self.assertNotIn("screening", prior)
        self.assertEqual(later["screening"], dict(reason="ORDER_PENDING", reasons=["ORDER_PENDING"]))

    def test_ready_quote_and_exact_same_slot_block_at_publication(self):
        for buy, veto in ((True, False), (False, True), (True, True)):
            with self.subTest(buy=buy, veto=veto):
                t = _Tape()
                t.submit()  # Same timestamp as the later block, but earlier in journal order.
                if buy:
                    bought = t.buy()
                    t.command("paper_cancel")
                if veto:
                    first = len(t.events)+1
                    _append(t.events, dict(t.market, observations={}), "research", "review", "finish")
                    self.assertTrue(t.events[first]["data"]["review"]["shield_veto"])
                    t.personal = Personal(t.events)
                seq = t.submit()  # The current observer is healthy again.
                reason, source = ("USED", bought) if buy else ("SHIELD_VETO", first)
                self.assertEqual(t.events[-1]["data"]["paper_check"]["reason"], "READY")
                self.assertEqual(t.personal.view(t.events, t.now)["proposal"]["reason"], reason)
                with self.assertRaisesRegex(ValueError, "^PAPER_BLOCKED$"):
                    t.command("paper_buy", submission=seq, mode="MARKET")
                rows = self.document(t)["items"]
                self.assertEqual(rows[-1]["screening"], dict(reason="READY", reasons=[]))
                self.assertEqual(rows[0]["screening"], dict(reason="READY", reasons=[],
                                 block=dict(reason=reason, seq=source)))
                self.assertEqual((rows[0]["seq"], rows[0]["state"]), (seq, "NO_ORDER"))
                # Same blocker in the journal, different publication candle.
                t.bars = t.bars[1:]
                t.bars[54]["volume"] = 4000.
                t.at(55)
                t.submit()
                self.assertTrue(t.personal.view(t.events, t.now)["proposal"]["eligible"])
                fresh, *previous = self.document(t)["items"]
                self.assertEqual(fresh["screening"], dict(reason="READY", reasons=[]))
                self.assertEqual(previous, rows)
                t.audit()
                scored = self.document(t)
                self.assertEqual(scored["items"], [fresh, *previous])
                self.assertTrue(all(r["status"] == "SCORED" for r in scored["audit"]["items"]))

    def test_screening_block_requires_valid_quote_and_verified_evidence(self):
        t = _Tape()
        _append(t.events, dict(t.market, observations={}), "research", "review", "finish")
        t.submit()
        quote = t.events[-1]["data"]["paper_check"]
        quote["eligible"] = 1
        self.assertNotIn("screening", outcomes(t.events, t.now)["items"][0])
        quote["eligible"] = True
        t.events[1]["data"]["review"]["shield_veto"] = False
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(t.events, t.now)

    def test_identical_forecasts_can_have_six_different_execution_histories(self):
        changes = set()
        for case, expected in (("none", "NO_ORDER"), ("cancel", "UNFILLED"), ("expiry", "UNFILLED"),
                               ("partial_hold", "HELD"), ("partial_exit", "CLOSED"), ("full_exit", "CLOSED")):
            with self.subTest(case=case):
                t = _Tape()
                t.bars[56]["volume"] = 25.
                entry = t.bars[56]["close"]
                t.bars[58].update(low=entry, close=entry+.10)
                _append(t.events, t.market, "research", "review", "finish")
                other, signal = t.submit(), t.submit()
                buy = settled = None
                sales = []
                if case != "none":
                    buy = t.command("paper_buy", submission=signal, mode="LIMIT" if case == "expiry" else "MARKET")
                    self.assertEqual(outcomes(t.events, t.now)["items"][0]["state"], "PENDING")
                    if case == "cancel":
                        t.command("paper_cancel")
                    elif case == "expiry":
                        t.at(59)
                        t.command("paper_sync")
                    else:
                        full = case == "full_exit"
                        t.at(58 if full else 57)
                        t.command("paper_sync")
                        self.assertEqual(outcomes(t.events, t.now)["items"][0]["state"], "HELD")
                        if not full:
                            t.command("paper_cancel")
                        if case != "partial_hold":
                            sales.append(t.command("paper_sell"))
                            t.at(60 if full else 59)
                            settled = t.command("paper_sync")
                t.audit()
                doc = self.document(t)
                audit = doc["audit"]
                self.assertEqual((audit["scored"], audit["statistics"]["windows"]), (4, 1))
                changes.update(r["change_pct"] for r in audit["items"])
                cmd = next(r for r in audit["statistics"]["agents"] if r["agent"] == "COMMANDER")
                self.assertEqual((cmd["hits"], cmd["duplicates"]), (1, 1))
                row, unused = doc["items"]
                self.assertEqual(unused, dict(seq=other, state="NO_ORDER", buy_seq=None, sell_seqs=[],
                                              settlement_seq=None, bought=0., sold=0., held=0., fees=0.,
                                              screening=dict(reason="READY", reasons=[])))
                qty = 1000/t.bars[54]["close"] if case == "full_exit" else .25 if case.startswith("partial") else 0.
                expected_row = dict(seq=signal, state=expected, buy_seq=buy, sell_seqs=sales,
                                    settlement_seq=settled, bought=qty, sold=qty if settled else 0.,
                                    held=qty if not settled else 0., fees=row["fees"])
                if case == "none":
                    expected_row["screening"] = dict(reason="READY", reasons=[])
                self.assertEqual(row, expected_row)
                self.assertEqual(len(doc["settlements"]), int(bool(settled)))
                if settled:
                    self.assertEqual(doc["settlements"][0]["net"] < 0, case == "partial_exit")
                if not qty:
                    self.assertEqual(row["fees"], 0.)
        self.assertEqual(len(changes), 1)
        self.assertGreater(changes.pop(), 0)

    def test_partial_protective_sales_expire_and_reissue_in_order(self):
        t = _Tape()
        t.bars = candles(70)
        t.at(55)
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.bars[57].update(open=105., close=105., low=104., high=106.)
        sales = []
        for count, sold in ((58, 0.), (62, .75), (66, 1.5)):
            if sold:
                for bar in t.bars[count-3:count]:
                    bar["volume"] = 25.
            t.at(count)
            sales.append(t.command("paper_sync"))
            row, = self.document(t)["items"]
            self.assertEqual((row["state"], row["sell_seqs"], row["sold"]), ("EXITING", sales, sold))
            self.assertIsNone(row["settlement_seq"])
            self.assertAlmostEqual(row["held"], row["bought"]-sold)
        t.at(68)
        last = t.command("paper_sync")
        doc = self.document(t)
        row, = doc["items"]
        self.assertEqual([o["status"] for o in doc["orders"]], ["FILLED", "EXPIRED", "EXPIRED", "FILLED"])
        self.assertEqual((row["state"], row["sell_seqs"], row["settlement_seq"]), ("CLOSED", sales, last))
        self.assertAlmostEqual(row["fees"], doc["settlements"][0]["fees"])
        self.assertEqual(row["held"], 0.)

    def test_overlapping_score_cannot_be_assigned_to_the_buyer_or_override_fills(self):
        t = _Tape()
        other = t.submit()
        t.buy()
        t.audit()
        receipt = t.events[-1]["data"]
        receipt["records"] = receipt["records"][:1]
        self.assertEqual(receipt["records"][0]["seq"], other)
        t.at(63)
        t.command("paper_sync")
        doc = self.document(t)
        buyer, unentered = doc["items"]
        self.assertEqual((buyer["state"], unentered["state"]), ("HELD", "NO_ORDER"))
        self.assertEqual([r["status"] for r in doc["audit"]["items"]], ["READY", "SCORED"])
        self.assertEqual(doc["orders"][0]["grade"], "READY")
        self.assertIsNone(doc["orders"][0]["audit_seq"])
        # Repricing a different ballot's volume leaves its price-only score
        # intact, but it contradicts the immutable order bars in this view.
        receipt["records"][0]["bars"][1]["volume"] += 1.
        self.assertEqual(audit_history(t.events, t.now)["audit"], doc["audit"])
        self.assertEqual(order_review(t.events, t.now)["items"], doc["orders"])
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(t.events, t.now)

    def test_delayed_fill_disagrees_only_with_another_scored_ballots_prior_bars(self):
        t = _Tape()
        t.bars = candles(115)
        t.buy()
        t.at(57)
        other = t.append("SUBMIT", fixture(t.bars[2:57])[1]["data"])
        t.at(111)
        # The chart begins after the buyer's skipped candle. Only the next
        # ballot can be graded. Its last input is also the first fill bar.
        receipt = plan(t.events, report(t.bars[56:111]), t.now).receipt
        self.assertEqual([r["seq"] for r in receipt["records"]], [other])
        verify_pending(t.events, receipt, t.now)
        t.append("AUDIT", receipt)
        self.assertEqual([r["status"] for r in outcomes(t.events, t.now)["audit"]["items"]],
                         ["SCORED", "READY"])
        t.bars[56]["volume"] += 1.
        t.at(112)
        t.command("paper_sync")
        self.assertEqual(t.personal.book.snapshot()["pending"]["side"], "SELL")
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(t.events, t.now)
        t.at(114)
        t.command("paper_sync")
        self.assertEqual(t.personal.book.snapshot()["quantity"], 0.)
        self.assertEqual(len(t.items()), 1)
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(t.events, t.now)

    def test_empty_wait_and_csv_no_order_do_not_invent_trades(self):
        t = _Tape()
        self.assertEqual(self.document(t)["items"], [])
        t.bars[54]["volume"] = 1.
        t.at(55)
        t.submit()
        archived = deepcopy(t.events[0]["data"])
        archived.update(source="CSV", status="HISTORY")
        del archived["audit_bars"], archived["paper_check"]
        t.append("SUBMIT", archived)
        doc = self.document(t)
        self.assertEqual([r["state"] for r in doc["items"]], ["NO_ORDER", "NO_ORDER"])
        self.assertFalse(any("screening" in r for r in doc["items"]))
        self.assertEqual([(r["status"], r["decision"]) for r in doc["audit"]["items"]],
                         [("ARCHIVE", "WAIT"), ("PENDING", "WAIT")])
        self.assertFalse(doc["orders"] or doc["settlements"])
        t.events[0]["data"]["rows"]["COMMANDER"]["decision"] = "LONG"
        with self.assertRaisesRegex(ValueError, "^OUTCOME_INVALID$"):
            outcomes(t.events, t.now)


class SubmissionAnswerTests(TestCase):
    overview = "당시 개인 원장 기준 전체 제출 결과는?"
    realized = "당시 개인 원장 기준 누적 실현 순손익은?"
    by_fill = "당시 개인 원장 기준 이번 달 부분 매도 포함 실현 순손익은?"

    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def ask(self, question, agent="MEMORY"):
        body = dict(action="consult", agent=agent, source="BYBIT", close_ms=self.t.close, question=question)
        return research(body, None, self.t.events)["answer"]

    def test_observer_catchup_preserves_the_first_block_without_inventing_its_cause(self):
        from agents.analysis_paper_guard import observer_readiness

        t = self.t
        delayed = deepcopy(t.market)
        delayed["observations"]["bybit"].update(status="DELAYED", close_ms=t.close-I)
        self.assertEqual(observer_readiness(delayed)["state"], "DELAYED")
        _append(t.events, delayed, "research")
        self.assertEqual(observer_readiness(t.market)["state"], "MATCHED")
        with self.assertRaisesRegex(ValueError, "^RESEARCH_LEDGER_CHANGED$"):
            _append(t.events, t.market, "review")
        _append(t.events, t.market, "research", "review")
        self.assertFalse(t.events[-1]["data"]["review"]["shield_veto"])
        t.personal = Personal(t.events)
        submission = t.submit()
        self.assertEqual(t.events[-1]["data"]["paper_check"]["reason"], "READY")
        before = canonical(t.events)
        q = t.personal.view(t.events, t.now)["proposal"]
        self.assertFalse(q["eligible"])
        self.assertEqual((q["reason"], q["reasons"]), ("SHIELD_VETO", []))
        self.assertEqual(q["slot_veto"], dict(seq=1, agent="SHIELD", reasons=["MISSING_LEDGER", "MISSING_RISK"]))
        with self.assertRaisesRegex(ValueError, "^PAPER_BLOCKED$"):
            t.command("paper_buy", submission=submission, mode="MARKET")
        for name in ("SHIELD", "EXECUTOR"):
            reply = self.ask("신규 모의 진입 거부 이유는?", name)
            for phrase in ("SHIELD 거부 기록 #1", "검증된 모의 원장 누락", "위험 한도 자료 누락",
                           "같은 봉의 신규 모의 진입은 차단", "다음 확정봉", "해당 회차에서 SHIELD는 거부권을 행사하지 않았습니다"):
                self.assertIn(phrase, reply)
            # The journal does not distinguish a delay from a missing feed.
            self.assertNotRegex(reply, "지연|연결 실패|차트 불일치")
        self.assertNotIn("거부 기록 #", self.ask("거부 이유는?", "AUDITOR"))
        self.assertEqual(canonical(t.events), before)
        t.at(57)
        _append(t.events, t.market, "research")
        self.assertNotIn("거부 기록 #", self.ask("거부 이유는?", "SHIELD"))
        saved = self.ask(f"7인 제출 #{submission}의 주문 거부 이유는?")
        self.assertIn("SHIELD 거부 기록 #1", saved)
        self.assertIn("검증된 모의 원장 누락", saved)
        self.assertIn("당시 공개 관측 원장", saved)
        self.assertNotIn("지연", saved)

    def test_later_veto_blocks_an_open_proposal_but_cannot_enter_prior_replies(self):
        t = self.t
        _append(t.events, t.market, "research")
        t.personal = Personal(t.events)
        number = t.submit()
        initial = t.personal.view(t.events, t.now)["proposal"]
        self.assertTrue(initial["eligible"])
        self.assertNotIn("slot_veto", initial)
        request = dict(round_seq=1, reply_seq=0, agent="SHIELD", task="ASK", question="진입 거부 이유는?")
        old = brief(request, t.events)
        _append(t.events, dict(t.market, observations={}), "research")
        self.assertEqual(t.events[-1]["created_ms"], t.events[0]["created_ms"])
        proposal = Personal(t.events).view(t.events, t.now)["proposal"]
        self.assertEqual(proposal["seq"], number)
        self.assertEqual(proposal["slot_veto"]["seq"], 3)
        self.assertFalse(proposal["eligible"])
        self.assertEqual(brief(request, t.events), old)
        _append(t.events, t.market, "research")
        selected = dict(request, round_seq=4)
        reply = brief(selected, t.events)
        self.assertIn("SHIELD 거부 기록 #3", reply["replies"][0]["answer"])
        t.at(57)
        _append(t.events, t.market, "research")
        self.assertEqual(brief(selected, t.events), reply)
        self.assertIn("진입 제한 기록은 없습니다", self.ask(f"7인 제출 #{number} 주문 사전 심사"))

    def test_worker_veto_names_executor_and_omits_unverified_evidence_without_unblocking(self):
        from agents.analysis_team import calculate, first_round, unavailable

        def timeout(obs):
            return unavailable("TIMEOUT", error=True) if obs["agent"] == "EXECUTOR" else calculate(obs)

        t = self.t
        body = dict(action="research", agent="ALL", source="BYBIT", close_ms=t.close)
        with patch("agents.analysis_team_session.first_round", side_effect=lambda f: first_round(f, timeout)):
            t.append("RESEARCH", research(body, t.market, t.events))
        _append(t.events, t.market, "research")
        t.personal = Personal(t.events)
        t.submit()
        q = t.personal.view(t.events, t.now)["proposal"]
        self.assertEqual(q["slot_veto"], dict(seq=1, agent="EXECUTOR", reasons=["TIMEOUT"]))
        reply = self.ask("모의 진입 조건", "SHIELD")
        self.assertIn("EXECUTOR 거부 기록 #1 · 분석 시간 초과", reply)
        self.assertNotRegex(reply, "SHIELD 거부 기록|모의 원장 누락|TIMEOUT")
        altered = deepcopy(t.events)
        failed, = (r for r in altered[0]["data"]["opinions"] if r["agent"] == "EXECUTOR")
        failed["missing"] = ["PRIVATE_STACK"]
        still = Personal(altered).view(altered, t.now)["proposal"]
        self.assertEqual(still["reason"], "SHIELD_VETO")
        self.assertFalse(still["eligible"])
        self.assertNotIn("slot_veto", still)

    def test_archive_at_selected_round_excludes_equal_cutoff_and_future_settlement(self):
        t = self.t
        t.buy()
        t.exit()
        # The sync was recorded exactly at the selected cutoff.
        t.events[-1]["data"]["asof_ms"] = t.close
        t.events[-1]["created_ms"] = t.close
        _append(t.events, t.market, "research")
        q = "당시 보관함 기준 7인 제출 #1의 청산 손익은?"
        old = self.ask(q)
        self.assertIn("매도 진행 중", old)
        self.assertNotRegex(old, "청산 기록|실현 순손익")
        payload = dict(agent="MEMORY", task="ASK", question=q, round_seq=6, reply_seq=0)
        with patch("agents.analysis_team_answers._paper_lookup", return_value=(None, False)):
            previous = brief(payload, t.events)
        self.assertIn("번호 하나만", previous["replies"][0]["answer"])
        t.append("BRIEF", previous)
        t.at(65)
        _append(t.events, t.market, "research")
        self.assertIn("전량 청산 기록 #5", self.ask(q))
        self.assertEqual(brief(payload, t.events)["replies"][0]["answer"], old)
        self.assertEqual(summary(t.events)["items"][-1]["replies"], previous["replies"])

    def test_legacy_empty_memory_allows_explicit_ledger_only_at_the_bound_round(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        legacy = []
        _append(legacy, t.market, "research")
        t.events.append(dict(legacy[0], seq=6))
        frozen = t.events[-1]["data"]
        self.assertNotIn("memory", frozen["frame"]["inputs"])
        before = canonical(t.events)
        self.assertNotIn("USDT", self.ask("이번 달 청산 손익은?"))
        net = t.personal.book.snapshot()["realized"]
        for query, fragment in ((self.realized, "전량 청산 1건"), (self.by_fill, "매도 체결 1건"),
                                ("당시 개인 원장 기준 이번 달 청산", "전량 청산 1건"),
                                (self.overview, "청산 완료 1건")):
            response = self.ask(query)
            self.assertIn(fragment, response)
            self.assertIn("당시 개인 원장 기준", response)
            if query != self.overview:
                self.assertIn(f"{net:+.9g} USDT", response)
            earlier = brief(dict(agent="MEMORY", task="ASK", question=query, round_seq=6, reply_seq=0), t.events)
            self.assertEqual(earlier["replies"][0]["answer"], response)
        self.assertEqual(before, canonical(t.events))
        for agent in ("ORG", "OFFICE", "AUDITOR"):
            result = brief(dict(agent=agent, task="ASK", question=self.by_fill, round_seq=6, reply_seq=0), t.events)
            for reply in result["replies"]:
                self.assertNotIn("USDT", reply["answer"])
        for data, key, value in ((t.events[0]["data"]["rows"]["COMMANDER"], "decision", "WAIT"),
                                 (t.events[1]["data"], "submission", 3),
                                 (t.events[4]["data"]["outcome"], "net", 100)):
            with patch.dict(data, {key: value}), self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                self.ask(self.realized)

    def test_legacy_empty_memory_rejects_unpinned_late_and_csv_only(self):
        for kind in ("unpinned", "late", "csv"):
            with self.subTest(kind=kind):
                t = self.t = _Tape()
                t.submit()
                entry = t.events[0]
                if kind == "late":
                    entry["created_ms"] = t.close + I
                else:
                    del entry["data"]["audit_bars"], entry["data"]["paper_check"]
                    if kind == "csv":
                        entry["data"].update(source="CSV", status="HISTORY")
                t.at(65)
                legacy = []
                _append(legacy, t.market, "research")
                t.events.append(dict(legacy[0], seq=2))
                self.assertIn("전체 제출 집계를 보류", self.ask(self.overview))
                self.assertNotRegex(self.ask(self.realized), "USDT|0건|체결 기록이 없습니다")

    def test_failed_memory_cannot_answer_from_personal_ledger_or_archive(self):
        from agents.analysis_team import calculate

        def broken(obs):
            if obs["agent"] == "MEMORY":
                raise RuntimeError("PRIVATE_FAILURE")
            return calculate(obs)

        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        empty = []
        with patch("agents.analysis_team.calculate", side_effect=broken):
            _append(empty, t.market, "research")
            t.events.append(dict(empty[0], seq=6))
            t.at(66)
            _append(t.events, t.market, "research")
        for seq in (6, 7):
            for query in (self.realized, self.by_fill, self.overview, "당시 보관함 기준 7인 제출 #1의 청산 손익은?"):
                reply = brief(dict(agent="MEMORY", task="ASK", question=query, round_seq=seq, reply_seq=0),
                              t.events)["replies"][0]
                self.assertEqual(reply["status"], "ERROR")
                self.assertIn("다음 확정봉", reply["answer"])
                self.assertNotRegex(reply["answer"], "USDT|청산 기록|PRIVATE_FAILURE")
        self.assertNotIn("USDT", self.ask(self.realized))

    def test_legacy_empty_memory_never_uses_same_time_or_later_ledger_entries(self):
        t = self.t
        t.buy()
        t.exit()
        t.events[-1]["data"]["asof_ms"] = t.close
        t.events[-1]["created_ms"] = t.close
        legacy = []
        _append(legacy, t.market, "research")
        t.events.append(dict(legacy[0], seq=6))
        previous = self.ask(self.by_fill)
        self.assertIn("이 기간에 확인된 개인 모의 매도 체결이 없습니다", previous)
        self.assertNotIn("USDT", previous)
        t.at(65)
        _append(t.events, t.market, "research")
        self.assertIn("매도 체결 1건", self.ask(self.by_fill))
        result = brief(dict(agent="MEMORY", task="ASK", question=self.by_fill, round_seq=6, reply_seq=0), t.events)
        self.assertEqual(result["replies"][0]["answer"], previous)

    def test_archive_replays_exact_subject_without_saved_memory_and_rejects_forgery(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        empty = []
        _append(empty, t.market, "research")
        t.events.append(dict(empty[0], seq=6))
        frozen = t.events[-1]["data"]
        self.assertNotIn("memory", frozen["frame"]["inputs"])
        ordinary = "7인 제출 #1의 청산 손익은?"
        q = "당시 보관함 기준 " + ordinary
        self.assertNotIn("USDT", self.ask(ordinary))
        self.assertIn("전량 청산 기록 #5", self.ask(q))
        for agent in ("ORG", "OFFICE", "AUDITOR"):
            replies = brief(dict(agent=agent, task="ASK", question=q, round_seq=6, reply_seq=0), t.events)["replies"]
            for reply in replies:
                self.assertNotRegex(reply["answer"], "USDT|청산 기록")
        for invalid in ("#1과 #2", "#1 2", "#01", "#2", "#5", "#6", "#7", "#0", "#-1"):
            self.assertNotRegex(self.ask(q.replace("#1", invalid)), "USDT|청산 기록|매수 #")
        for bad in ("어제 " + q, q + " 매도해", q.replace("7인", "15인"), q.replace("7인", "ETH")):
            self.assertNotRegex(self.ask(bad), "USDT|청산 기록|매수 #")
        for original, number, archive in ((deepcopy(frozen), 1, True), (frozen, True, True), (frozen, 1, 1)):
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                submission_cycle(t.events, 6, original, number, archive=archive)
        for idx, path, key, wrong in ((0, ("rows", "COMMANDER"), "decision", "WAIT"),
                                      (1, (), "submission", 2), (4, ("outcome",), "net", 100)):
            forged = deepcopy(t.events)
            data = forged[idx]["data"]
            for field in path:
                data = data[field]
            data[key] = wrong
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                submission_cycle(forged, 6, forged[-1]["data"], 1, archive=True)

    def test_same_close_siblings_no_order_and_cost_loss_for_only_one(self):
        t = self.t
        entry = t.bars[56]["close"]
        t.bars[58].update(low=entry, close=entry+.10)
        t.submit()
        t.buy()
        t.submit()
        t.exit()
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        before = canonical(t.events)
        for n, question in ((1, "제출 1번의 손익이 어때?"), (4, "개인 모의 원장 제출 #4 손익")):
            reply = self.ask(question)
            self.assertIn(f"7인 제출 #{n}에는 연결된 주문이 없어", reply)
            self.assertNotRegex(reply, "USDT|%|매수 #3|청산 기록 #7")
        question = "7인 제출 #2의 청산손익은?"
        closed, = t.items()
        self.assertLess(closed["net"], 0)
        self.assertGreater(closed["change_pct"], 0)
        result = self.ask(question)
        for part in ("7인 제출 #2", "매수 #3", "청산 기록 #7", "KST 마감 전",
                     f'비용 전 {closed["gross"]:+.9g}', f'실현 순손익 {closed["net"]:+.9g}',
                     f'수수료 {closed["fees"]:.9g}', f'스프레드 {closed["spread"]:.9g}',
                     f'슬리피지 {closed["slippage"]:.9g}'):
            self.assertIn(part, result)
        self.assertNotRegex(result, "%|평가 #|PRIVATE_|주문 승인")
        for query in (question, "제출 #2의 수수료는?", "MEMORY에게 7인 제출 #2 손익 알려줘"):
            self.assertEqual(route(query), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(self.ask(query), result)
        self.assertEqual(route("제출 #2 모의 손익"), dict(view="OUTCOMES", seq=2))
        self.assertIn("평가 #8", self.ask("7인 제출 #2 결과"))
        message = brief(dict(agent="MEMORY", task="ASK", question=question, round_seq=9, reply_seq=0), t.events)
        self.assertEqual(message["replies"][0]["answer"], result)
        self.assertEqual(before, canonical(t.events))
        # A pre-upgrade reply remains stored verbatim even after the fix.
        old = deepcopy(message)
        old["replies"][0]["answer"] = "이전 회차의 저장된 답변"
        t.append("BRIEF", old)
        self.assertEqual(summary(t.events)["items"][-1]["replies"], old["replies"])

    def test_closed_comparisons_use_owner_of_fill_and_separate_6_bar_forecast(self):
        for move, reverse, price, costs, profits in (
                (-.10, False, 1, 0, 0), (.10, False, 0, 1, 0), (1., True, 0, 0, 1)):
            with self.subTest(move=move):
                t = self.t = _Tape()
                exit_price = t.bars[56]["close"] + move
                t.bars[58].update(low=min(exit_price, t.bars[58]["low"]),
                                  high=max(exit_price, t.bars[58]["high"]), close=exit_price)
                if reverse:
                    # Exactly flat at evaluation is a miss for a LONG.
                    target = t.bars[56]["open"]
                    t.bars[61].update(low=min(target, t.bars[61]["low"]), close=target)
                t.submit()
                t.buy()
                t.submit()
                t.exit()
                t.audit()
                t.at(65)
                _append(t.events, t.market, "research")
                row, = t.items()
                self.assertEqual(row["net"] > 0, bool(profits))
                if reverse:
                    self.assertEqual(row["change_pct"], 0)
                for question in (self.overview, "당시 개인 원장 기준 오늘 청산"):
                    reply = self.ask(question)
                    for text in (f"상승 적중 {int(not reverse)}/1건", f"적중 후 순손실 {price+costs}건",
                                 f"이 중 가격 하락 {price}건 · 비용 손실 {costs}건", f"오판 후 순이익 {profits}건",
                                 "대조 사례 · 제출 #2 · 평가 #8", "청산 기록 #7"):
                        self.assertIn(text, reply)
                    self.assertNotIn("…", reply)

    def test_period_loss_all_costs_and_direct_only(self):
        t = self.t
        price = t.bars[56]["close"]
        t.bars[58].update(low=price, close=price+.10)
        t.submit()  # An untraded sibling on the same candle.
        t.buy()
        t.exit()
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        before = canonical(t.events)
        row, = t.items()
        self.assertLess(row["net"], 0)
        self.assertGreater(row["gross"], 0)
        q = "이번 달 손실 원인을 분석해줘."
        message = self.ask(q)
        for text in ("전량 청산 1건 중 손실 1건", "비용 반영 후 손실 전환 1건", "비용 전부터 손실 0건",
                     "7인 제출 #2 · 청산 기록 #6", f'실현 순손익 {row["net"]:+.9g} USDT',
                     f'수수료 {row["fees"]:.9g}', f'스프레드 {row["spread"]:.9g}', f'슬리피지 {row["slippage"]:.9g}'):
            self.assertIn(text, message)
        self.assertNotRegex(message, "평가 #|%|PRIVATE_|주문 승인")
        for query in (q, "이번 달 청산 수수료는?", "MEMORY에게 이번달 개인 모의 순손익 알려줘"):
            self.assertEqual(route(query), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(self.ask(query), message)
        for agent in ("MEMORY", "AUDITOR", "ORG"):
            request = dict(agent=agent, task="ASK", question=q, round_seq=len(t.events), reply_seq=0)
            replies = brief(request, t.events)["replies"]
            if agent == "MEMORY":
                self.assertEqual(replies[0]["answer"], message)
            else:
                for result in replies:
                    self.assertNotRegex(result["answer"], "USDT|제출 #|청산 기록")
                    self.assertIn("MEMORY에게", result["answer"])
        self.assertNotIn("USDT", answer(t.events[-1]["data"], "MEMORY", q)["answer"])
        self.assertEqual(canonical(t.events), before)
        t.events[5]["data"]["outcome"]["fees"] += 1
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            self.ask(q)

    def test_market_spread_is_not_a_private_cost_without_explicit_paper_scope(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        _append(t.events, t.market, "research")
        for q in ("오늘 스프레드 알려줘", "어제 스프레드", "지난달 스프레드는?"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="FLOW", task="ASK"))
            reply = self.ask(q, "FLOW")
            self.assertIn("스프레드", reply)
            self.assertNotRegex(reply, "MEMORY에게|순손익|청산 기록")
            self.assertNotRegex(self.ask(q), "USDT|매수 #|청산 기록")
        for q in ("오늘 모의 스프레드", "오늘 청산 스프레드는?", "오늘 개인 거래 스프레드 알려줘"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertIn("청산 기록 #5", self.ask(q))
        self.assertEqual(route("오늘 국채 수익률"), dict(view="BRIEF", agent="NOVA", task="ASK"))
        self.assertEqual(route("지난달 강제 청산 통계"), dict(view="BRIEF", agent="FLOW", task="ASK"))

    def test_period_never_substitutes_a_recent_settlement_for_an_unrequested_date(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        _append(t.events, t.market, "research")
        for q in ("지난달 청산", "지난 달 청산 원인?", "지난달 수익", "지난달 모의 청산 내역"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            reply = self.ask(q)
            self.assertIn("지난달 ·", reply)
            self.assertIn("이 기간에 확인된 개인 모의 전량 청산이 없습니다", reply)
            self.assertNotRegex(reply, "USDT|매수 #|청산 기록")
        for q in ("올해 손실", "이번 달과 지난달 비용 비교", "지난주 비용 알려줄래?",
                  "지난달 매도 수익은?", "작년 순손익", "2024년 1월 청산", "지난주 모의 매수 비용"):
            self.assertNotRegex(self.ask(q), "USDT|매수 #|청산 기록|최근 개인 모의", q)
        with patch("agents.analysis_team_instructions.TopicClassifier") as provider:
            self.assertEqual(route("지난달과 이번 달 비용 비교", provider=provider), dict(view="CHOOSE"))
            provider.classify.assert_not_called()
        for q, label in (("지난주 손익", "지난주"), ("이번주 손실", "이번 주"), ("이번달 청산", "이번 달")):
            self.assertIn(label + " ·", self.ask(q))
        self.assertIn("청산 기록 #5", self.ask("오늘 청산"))

    def test_memory_calendar_aliases_and_unavailable_dates_use_the_selected_round(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        _append(t.events, t.market, "research")
        before = canonical(t.events)

        def replies(question):
            request = dict(agent="MEMORY", task="ASK", question=question, round_seq=len(t.events), reply_seq=0)
            result, = brief(request, t.events)["replies"]
            self.assertEqual(result["answer"], self.ask(question))
            return result["answer"]

        self.assertIn("청산 기록 #5", replies("오늘 손익"))
        for short, name in (("금일", "오늘"), ("전일", "어제"), ("금주", "이번 주"),
                            ("전주", "지난주"), ("금월", "이번 달"), ("전월", "지난달")):
            for prefix in ("", "당시 개인 원장 기준 "):
                with self.subTest(short=short, prefix=prefix):
                    question = prefix + short + " 개인 모의 손익"
                    self.assertEqual(replies(question), replies(prefix + name + " 개인 모의 손익"))
                    self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        for question in ("2024-01-01 개인 모의 손익", "2024.1.1 손익", "2024/01/01 수수료",
                         "지난 5분 손익", "지난 월요일 손익", "지난 일주일 손익", "전월과 금월 비용 비교",
                         "2023년 11월 15일 개인 손익", "2024-01 손익", "오전 10시 손익", "12:30 손익"):
            with self.subTest(question=question):
                reply = replies(question)
                self.assertNotRegex(reply, "USDT|주문 #|청산 기록|최근 개인 모의")
        self.assertEqual(route("전일 국채 10년물 수익률"), dict(view="BRIEF", agent="NOVA", task="ASK"))
        self.assertEqual(route("전월 스프레드"), dict(view="BRIEF", agent="FLOW", task="ASK"))
        self.assertEqual(before, canonical(t.events))

    def test_period_uses_kst_final_fill_not_receipt_or_submission(self):
        for stamp, yes, no, span in (
                ("2024-02-29T23:55:00+09:00", "지난달", "이번달", "2024-02-01부터 2024-03-01"),
                ("2025-01-01T00:00:00+09:00", "이번달", "지난달", "2025-01-01부터 2025-01-01"),
                ("2026-03-01T23:55:00+09:00", "지난주", "이번주", "2026-02-23부터 2026-03-02"),
                ("2026-03-02T00:00:00+09:00", "오늘", "어제", "2026-03-02부터 2026-03-02")):
            with self.subTest(stamp=stamp):
                t = self.t = _Tape()
                offset = int(datetime.fromisoformat(stamp).timestamp()*1000) - t.bars[58]["timestamp_ms"] - I
                for bar in t.bars:
                    bar["timestamp_ms"] += offset
                t.at(55)
                t.buy()
                t.at(57)
                t.command("paper_sync")
                t.command("paper_sell")
                t.at(60)
                t.command("paper_sync")  # One close late, possibly in a different KST period.
                t.at(65)
                _append(t.events, t.market, "research")
                included = self.ask(yes + " 모의 손익")
                self.assertIn(span, included)
                self.assertIn("청산 기록 #5", included)
                self.assertNotIn("USDT", self.ask(no + " 모의 손익"))
                self.assertNotIn("USDT", self.ask(yes + "과 " + no + " 개인 손실 비교"))

    def test_exclude_same_millisecond_settlement_and_later_records_on_reask(self):
        t = self.t
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        t.at(59)
        t.now = t.close
        t.market["asof"] = datetime.fromtimestamp(t.close/1000, timezone.utc).isoformat()
        t.market["observations"]["bybit"]["checked"] = t.market["asof"]
        # Store the completed sale exactly at the next research cutoff.
        t.command("paper_sync")
        _append(t.events, t.market, "research")
        question = "제출 #1 청산손익은?"
        old = self.ask(question)
        old_period = self.ask("이번 주 개인 모의 손익")
        before_fill = self.ask(self.realized)
        self.assertIn("매도 체결 기록이 없습니다", before_fill)
        self.assertNotIn("USDT", before_fill)
        empty = self.ask(self.by_fill)
        self.assertIn("이 기간에 확인된 개인 모의 매도 체결이 없습니다", empty)
        self.assertNotIn("USDT", empty)
        pending_overview = self.ask(self.overview)
        self.assertIn("매도 중 1건 · 청산 완료 0건", pending_overview)
        self.assertNotIn("미주문 내역", pending_overview)
        self.assertNotIn("USDT", pending_overview)
        self.assertNotIn("USDT", old_period)
        self.assertIn("매도 진행 중", old)
        self.assertNotIn("청산 기록", old)
        sale = "7인 제출 #1 매도 체결량"
        pending = self.ask(sale)
        for text in ("매도 #4", "체결 대기", "체결량 0 BTC", "매도 수수료 0 USDT"):
            self.assertIn(text, pending)
        self.assertNotIn("청산 기록", pending)
        t.at(60)
        _append(t.events, t.market, "research")
        self.assertIn("전량 청산 기록 #5", self.ask(question))
        self.assertIn("청산 기록 #5", self.ask("이번 주 개인 모의 손익"))
        prior = brief(dict(agent="MEMORY", task="ASK", question="이번 주 개인 모의 손익",
                           round_seq=6, reply_seq=0), t.events)
        self.assertEqual(prior["replies"][0]["answer"], old_period)
        earlier_report = brief(dict(agent="MEMORY", task="ASK", question=self.overview, round_seq=6,
                                    reply_seq=0), t.events)
        self.assertEqual(earlier_report["replies"][0]["answer"], pending_overview)
        earlier_total = brief(dict(agent="MEMORY", task="ASK", question=self.realized, round_seq=6,
                                   reply_seq=0), t.events)
        self.assertEqual(earlier_total["replies"][0]["answer"], before_fill)
        earlier_fills = brief(dict(agent="MEMORY", task="ASK", question=self.by_fill, round_seq=6,
                                   reply_seq=0), t.events)
        self.assertEqual(earlier_fills["replies"][0]["answer"], empty)
        self.assertIn("정산 기록 #5", self.ask(self.by_fill))
        self.assertIn("청산 기록 #5", self.ask(self.realized))
        self.assertIn("매도 중 0건 · 청산 완료 1건", self.ask(self.overview))
        self.assertIn("전량 체결", self.ask(sale))
        self.assertIn("잔량 0 BTC", self.ask(sale))
        earlier = brief(dict(agent="MEMORY", task="ASK", question=sale, round_seq=6, reply_seq=0), t.events)
        self.assertEqual(earlier["replies"][0]["answer"], pending)
        reply = brief(dict(agent="MEMORY", task="ASK", question=question, round_seq=6, reply_seq=0), t.events)
        self.assertEqual(reply["replies"][0]["answer"], old)

    def test_no_inferred_profit_for_pending_cancelled_held_and_partial_sale(self):
        for status in ("체결 대기", "사용자 취소", "보유 중", "부분 매도"):
            with self.subTest(status=status):
                t = self.t = _Tape()
                t.buy()
                if status == "부분 매도":
                    t.bars[58]["volume"] = 100.
                    t.exit()
                elif status == "보유 중":
                    t.at(57)
                    t.command("paper_sync")
                elif status == "사용자 취소":
                    t.command("paper_cancel")
                t.at(60)
                _append(t.events, t.market, "research")
                self.assertNotIn("USDT", self.ask("오늘 개인 모의 손익"))
                expected = {"체결 대기": "매수 대기", "사용자 취소": "미체결 종료",
                            "보유 중": "보유", "부분 매도": "매도 중"}
                overview = self.ask(self.overview)
                self.assertIn(expected[status]+" 1건", overview)
                self.assertNotIn("USDT", overview)
                reply = self.ask("7인 제출 #1 모의 손익")
                self.assertIn(status, reply)
                self.assertNotRegex(reply, "전량 청산 기록|비용 전|평가 #")
                if status == "부분 매도":
                    self.assertIn(f'실현 순손익 {t.personal.book.snapshot()["realized"]:+.9g}', reply)
                    self.assertIn("전량 청산 통계에서 제외", reply)
                else:
                    self.assertNotIn("실현 순손익", reply)
                    self.assertNotIn("USDT", self.ask(self.realized))

    def test_sell_fill_near_break_even_has_the_same_sign_and_value_as_position_ledger(self):
        from agents.analysis_paper_period import _sell_fills
        from agents.offline_paper_execution_v145 import simulate_fill
        from agents.offline_position_ledger_v147 import PositionLedger

        # Multiplying the first executed price by quantity and dividing back
        # moves it by one ULP, enough to flip this tiny residual after fees.
        ledger = PositionLedger()
        history = []
        for side, price in (("BUY", 90038.70108 / 1.0004), ("SELL", 90137.79815457902 / .9996)):
            fill = simulate_fill(side=side, quantity=.003, reference_price=price, available_volume=1.,
                                 spread_bps=2., slippage_bps=3., fee_bps=5.5)
            ledger.apply(fill)
            history.append(dict(price=fill.fill_price, fee=fill.fee, quantity=fill.quantity, at_ms=3*I))
        item = dict(seq=1, state="CLOSED", buy_seq=2, sell_seqs=[4], bought=.003, sold=.003)
        orders = [dict(seq=2, history=history[:1]), dict(seq=4, event_seq=5, history=history[1:])]
        settlement = dict(submission=1, sync_seq=5, net=ledger.realized_pnl)
        report = dict(items=[item], orders=orders, settlements=[settlement])
        sync = dict(kind="PAPER_SYNC", seq=5, created_ms=3*I+1, data=dict(bars=[dict(timestamp_ms=2*I)]))
        with patch("agents.analysis_trade_review._outcomes", return_value=(report, dict(realized=ledger.realized_pnl))):
            row, = _sell_fills([sync], 4*I)
        self.assertEqual(row["net"], ledger.realized_pnl)

    def _sell_across_month(self, *, first_delta=None):
        t = self.t
        # Monday 00:00 starts three periods. Both sells become known in June.
        stamp = datetime.fromisoformat("2026-05-31T23:55:00+09:00")
        offset = int(stamp.timestamp()*1000) - t.bars[58]["timestamp_ms"] - I
        for bar in t.bars:
            bar["timestamp_ms"] += offset
        t.bars[58]["volume"] = 100.
        if first_delta is not None:
            price = t.bars[56]["close"] + first_delta
            t.bars[58].update(low=price, close=price)
        t.at(55)
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        t.at(60)
        t.command("paper_sync")
        t.at(65)
        _append(t.events, t.market, "research")
        return t

    def test_realized_loss_and_profit_words_keep_each_partial_sale_in_its_month(self):
        t = self._sell_across_month(first_delta=-.05)
        book = t.personal.book.snapshot()
        _, first, buy = book["history"]
        allocated = buy["fee"] * first["quantity"] / buy["quantity"]
        net = (first["price"] - buy["price"]) * first["quantity"] - allocated - first["fee"]
        self.assertLess(net, 0)
        self.assertGreater(book["realized"], 0)
        before = canonical(t.events)
        for when, word, value, label in (("지난달", "손실 원인", net, "손실 1건"),
                                         ("이번 달", "수익", book["realized"]-net, "수익 1건")):
            question = f"당시 개인 원장 기준 {when} 실현 {word}은?"
            self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            reply = self.ask(question)
            self.assertEqual(reply, self.ask(self.by_fill.replace("이번 달", when)))
            self.assertIn(f"실현 순손익 {value:+.9g} USDT", reply)
            self.assertIn(f"{label} · {value:+.9g} USDT", reply)
            self.assertIn("수수료 전부터 손실 1건" if value < 0 else "손실 0건", reply)
            self.assertNotIn(f'{book["realized"]:+.9g}', reply)
        closed = self.ask("당시 개인 원장 기준 이번 달 전량 청산 손익은?")
        self.assertIn(f'실현 순손익 {book["realized"]:+.9g} USDT', closed)
        self.assertIn("전량 청산 1건", closed)
        self.assertEqual(canonical(t.events), before)

    def test_realized_loss_includes_fees_when_the_sale_price_improved(self):
        t = self._sell_across_month(first_delta=.10)
        _, first, buy = t.personal.book.snapshot()["history"]
        self.assertGreater(first["price"], buy["price"])
        reply = self.ask("당시 개인 원장 기준 전월 부분 매도 포함 실현 손실 이유를 알려줘")
        self.assertIn("수수료 전부터 손실 0건, 수수료 반영 후 손실 전환 1건", reply)
        self.assertIn("손실 1건 · -", reply)
        self.assertNotIn("USDT", self.ask("당시 개인 원장 기준 지난달 ETH 실현 손실 이유는?"))

    def test_sell_fills_split_one_delayed_sync_across_kst_day_week_and_month(self):
        t = self._sell_across_month()
        before = canonical(t.events)
        total = t.personal.book.snapshot()["realized"]
        second, first, buy = t.personal.book.snapshot()["history"]
        self.assertEqual(first["quantity"], 1.)
        nets = []
        for fill, when, periods in (
                (first, "2026-05-31 23:55", ("지난달", "전월", "지난주", "전주", "어제", "전일")),
                (second, "2026-06-01 00:00", ("이번 달", "금월", "이번 주", "금주", "오늘", "금일"))):
            allocated = buy["fee"] * fill["quantity"] / buy["quantity"]
            net = (fill["price"] - buy["price"]) * fill["quantity"] - allocated - fill["fee"]
            nets.append(net)
            for period in periods:
                q = self.by_fill.replace("이번 달", period)
                self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
                reply = self.ask(q)
                for text in ("매도 체결 기준 · 부분 매도 포함", f'매도 체결 1건 · {fill["quantity"]:.9g} BTC',
                             f'실현 순손익 {net:+.9g} USDT', f'배분 매수 수수료 {allocated:.9g} USDT',
                             f'매도 수수료 {fill["fee"]:.9g} USDT', f'최근 체결 · 7인 제출 #1 · 매도 #4 · {when} KST',
                             "정산 기록 #5 · 2026-06-01 00:00:10 KST", "미실현 손익은 제외"):
                    self.assertIn(text, reply)
                self.assertNotIn(f"{total:+.9g}", reply)
                self.assertEqual(self.ask("MEMORY에게 당시 개인 원장 기준 " + period + " 실현순손익은?"), reply)
        self.assertAlmostEqual(fsum(nets), total)
        for q in ("이번 달 손익", "이번 달 실현 순손익", "당시 개인 원장 기준 오늘 청산", "당시 개인 원장 기준 이번 달 손실 원인"):
            previous = self.ask(q)
            self.assertIn("전량 청산 1건", previous)
            self.assertIn(f"실현 순손익 {total:+.9g} USDT", previous)
        self.assertEqual(before, canonical(t.events))

    def test_period_fill_report_requires_explicit_ledger_and_reconciled_costs(self):
        t = self.t
        for bar in t.bars[56:59]:
            bar["volume"] = 100.
        t.buy()
        t.at(59)
        t.command("paper_sync")  # Three buy prices, then the remaining order expires.
        t.command("paper_sell")
        t.bars[60]["volume"] = 100.
        t.at(61)
        t.command("paper_sync")
        t.at(62)
        _append(t.events, t.market, "research")
        selected = len(t.events)
        sale, expired, *buys = t.personal.book.snapshot()["history"]
        self.assertEqual(expired["status"], "EXPIRED")
        amount = fsum(b["fee"] for b in buys) / 3
        net = sale["price"] - fsum(b["price"] for b in buys) / 3 - amount - sale["fee"]
        partial = self.ask(self.by_fill)
        self.assertIn(f"매도 체결 1건 · 1 BTC · 실현 순손익 {net:+.9g} USDT", partial)
        self.assertIn(f"배분 매수 수수료 {amount:.9g} USDT", partial)
        self.assertIn("정산 기록 #5", partial)
        self.assertNotIn("USDT", self.ask("당시 개인 원장 기준 이번 달 손익"))
        self.assertNotIn("USDT", answer(t.events[-1]["data"], "MEMORY", self.by_fill)["answer"])
        for agent in ("AUDITOR", "ORG"):
            replies = brief(dict(agent=agent, task="ASK", question=self.by_fill, round_seq=selected,
                                 reply_seq=0), t.events)["replies"]
            for reply in replies:
                self.assertNotRegex(reply["answer"], "USDT|매도 #|정산 기록")
        for q in ("이번 달 부분 매도 포함 실현손익", self.by_fill+" 주문해", self.by_fill+" #1",
                  "당시 개인 원장 기준 어제와 오늘 실현 손익", "당시 개인 원장 기준 오늘 ETH 실현 손익"):
            self.assertNotIn("USDT", self.ask(q))
        t.command("paper_sync")
        t.at(63)
        _append(t.events, t.market, "research")
        full = self.ask(self.by_fill)
        self.assertIn(f'매도 체결 2건 · 3 BTC · 실현 순손익 {t.personal.book.snapshot()["realized"]:+.9g}', full)
        self.assertIn("정산 기록 #7", full)
        old = brief(dict(agent="MEMORY", task="ASK", question=self.by_fill, round_seq=selected,
                         reply_seq=0), t.events)
        self.assertEqual(old["replies"][0]["answer"], partial)
        from agents.analysis_trade_review import _outcomes
        for field in ("realized", "net"):
            report, book = _outcomes(t.events[:-1], t.close-1)
            target = book if field == "realized" else report["settlements"][0]
            target[field] += .01
            with patch("agents.analysis_trade_review._outcomes", return_value=(report, book)):
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    self.ask(self.by_fill)

    def test_realized_total_reconciles_one_closed_sale_and_an_active_sale_at_each_cutoff(self):
        t = self.t
        t.bars[58].update(close=105., low=104.8)
        t.buy()
        t.exit()
        t.audit()
        closed, = t.items()
        # A different candle window, with one partial sale still in progress.
        t.bars = candles(65)
        for bar in t.bars:
            bar["timestamp_ms"] += 100*I
        t.at(55)
        t.buy()
        t.bars[58]["volume"] = 100.
        t.exit()
        t.at(60)
        _append(t.events, t.market, "research")
        selected = len(t.events)
        before = canonical(t.events)
        paid = t.bars[56]["close"] * 1.0004 * 1.00055
        partial = t.bars[58]["close"] * .9996 * .99945 - paid
        realized = t.personal.book.snapshot()["realized"]
        self.assertAlmostEqual(realized, closed["net"] + partial)
        reply = self.ask(self.realized)
        for value in (f'전량 청산 1건 · 순손익 {closed["net"]:+.9g} USDT', "7인 제출 #1 · 청산 기록 #5",
                      "미종결 · 7인 제출 #7 · 부분 매도 1 BTC", f"실현 순손익 {partial:+.9g} USDT",
                      f"누적 실현 순손익 {realized:+.9g} USDT", "미실현 손익은 제외"):
            self.assertIn(value, reply)
        self.assertNotRegex(reply, "평가 #|%")
        full = self.ask("당시 개인 원장 기준 전체 손익")
        self.assertIn(f'실현 순손익 {closed["net"]:+.9g} USDT', full)
        self.assertNotIn("누적 실현", full)
        for q in (self.realized, "MEMORY에게 당시 개인 원장 기준 부분 매도 포함 실현손익 알려줘"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(self.ask(q), reply)
        self.assertNotIn("USDT", answer(t.events[-1]["data"], "MEMORY", self.realized)["answer"])
        for name in ("AUDITOR", "ORG"):
            result = brief(dict(agent=name, task="ASK", question=self.realized, round_seq=selected,
                                reply_seq=0), t.events)
            for row in result["replies"]:
                self.assertNotRegex(row["answer"], "USDT|청산 기록|부분 매도")
        for q in ("누적 실현 손익", "당시 개인 원장 기준 ETH 누적 실현손익", self.realized+" 매수해줘",
                  "이번 달 부분 매도 포함 실현손익", "당시 개인 원장 기준 누적 실현손익 #1"):
            self.assertNotIn("USDT", self.ask(q))
        self.assertEqual(canonical(t.events), before)
        t.command("paper_sync")
        t.at(61)
        _append(t.events, t.market, "research")
        final = self.ask(self.realized)
        self.assertIn("전량 청산 2건", final)
        total = fsum(r["net"] for r in t.items())
        self.assertIn(f"누적 실현 순손익 {total:+.9g} USDT", final)
        self.assertNotIn("미종결 · 7인 제출", final)
        old = brief(dict(agent="MEMORY", task="ASK", question=self.realized, round_seq=selected,
                         reply_seq=0), t.events)
        self.assertEqual(old["replies"][0]["answer"], reply)

    def test_realized_replays_only_audits_known_strictly_before_the_selected_cutoff(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(62)
        t.now = t.close
        t.market["asof"] = datetime.fromtimestamp(t.close/1000, timezone.utc).isoformat()
        t.market["observations"]["bybit"]["checked"] = t.market["asof"]
        t.append("AUDIT", prepare(t.events, t.market, t.now))
        _append(t.events, t.market, "research")
        for n, expected in ((62, []), (63, [6])):
            if n == 63:
                t.at(n)
                _append(t.events, t.market, "research")
            with patch("agents.analysis_trade_review.audit_history", wraps=audit_history) as audit:
                reply = self.ask(self.realized)
            events, asof = audit.call_args.args
            self.assertEqual(asof, t.close-1)
            self.assertEqual([e["seq"] for e in events if e["kind"] == "AUDIT"], expected)
            self.assertIn("청산 기록 #5", reply)
            self.assertNotIn("평가 #", reply)

    def test_partial_buy_remainder_is_not_the_held_position(self):
        cases = (("PARTIAL", "부분 체결", 1),
                 ("CANCELLED", "부분 체결 후 잔량 취소 · 사용자 취소", 1),
                 ("EXPIRED", "부분 체결 후 잔량 기한 만료", 3),
                 ("SETTLE_FIRST", "변경 전 마감 봉 정산 필요", 1))
        for status, label, filled in cases:
            with self.subTest(status=status):
                t = self.t = _Tape()
                for bar in t.bars[56:59]:
                    bar["volume"] = 100.  # One BTC per eligible candle.
                t.buy()
                t.at(59 if status == "EXPIRED" else 57)
                t.command("paper_sync")
                if status == "CANCELLED":
                    t.command("paper_cancel")
                elif status == "SETTLE_FIRST":
                    t.at(58)
                    t.append("RISK_STOP", {})
                order, = order_review(t.events, t.now)["items"]
                self.assertEqual(order["status"], status)
                self.assertAlmostEqual(order["remaining"], order["quantity"] - filled)
                t.at(60)
                _append(t.events, t.market, "research")
                question = "7인 제출 #1 매수 잔량"
                original = canonical(t.events)
                reply = self.ask(question)
                for text in (label, "매수 #2", f"체결량 {filled} BTC",
                             f'잔량 {order["remaining"]:.10g} BTC', f"보유량 {filled} BTC",
                             "최종 손익은 미확정"):
                    self.assertIn(text, reply)
                self.assertNotRegex(reply, "전량 청산 기록|실현 순손익|잔여 ")
                result = brief(dict(agent="MEMORY", task="ASK", question=question,
                                    round_seq=len(t.events), reply_seq=0), t.events)
                self.assertEqual(result["replies"][0]["answer"], reply)
                self.assertEqual(canonical(t.events), original)

    def test_cancelled_buy_remainder_survives_partial_and_final_exit_at_each_cutoff(self):
        t = self.t
        t.bars[56]["volume"] = 100.
        t.bars[58]["volume"] = 25.
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_cancel")
        remainder = order_review(t.events, t.now)["items"][0]["remaining"]
        t.command("paper_sell")
        t.at(59)
        t.command("paper_sync")
        t.at(60)
        _append(t.events, t.market, "research")
        question = "7인 제출 #1 매수 잔량"
        partial = self.ask(question)
        for text in (f"잔량 {remainder:.10g} BTC", "사용자 취소", "체결량 1 BTC",
                     "보유량 0.75 BTC", "부분 매도 0.25 BTC"):
            self.assertIn(text, partial)
        sale = "7인 제출 #1 매도 잔량"
        self.assertEqual(route(sale), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        selling = self.ask(sale)
        for text in ("매도 #5", "전량 매도 요청", "부분 체결", "체결량 0.25 BTC",
                     "잔량 0.75 BTC", "매도 수수료 0.0147011172 USDT", "기록 #6"):
            self.assertIn(text, selling)
        self.assertNotIn(f"잔량 {remainder:.10g}", selling)
        self.assertNotIn("청산 기록", selling)
        self.assertEqual(self.ask("7인 제출 #1 매도 수수료"), selling)
        t.command("paper_sync")
        t.at(61)
        _append(t.events, t.market, "research")
        closed = self.ask(question)
        self.assertIn(f"잔량 {remainder:.10g} BTC", closed)
        self.assertIn("전량 청산 기록 #8", closed)
        self.assertNotIn("보유량", closed)
        sold = self.ask(sale)
        for text in ("매도 #5", "전량 체결", "체결량 1 BTC", "잔량 0 BTC",
                     "매도 수수료 0.058853949 USDT", "전량 청산 기록 #8"):
            self.assertIn(text, sold)
        self.assertNotIn(f"잔량 {remainder:.10g}", sold)
        old = brief(dict(agent="MEMORY", task="ASK", question=sale, round_seq=7, reply_seq=0), t.events)
        self.assertEqual(old["replies"][0]["answer"], selling)
        earlier = brief(dict(agent="MEMORY", task="ASK", question=question, round_seq=7, reply_seq=0), t.events)
        self.assertEqual(earlier["replies"][0]["answer"], partial)

    def test_no_sale_does_not_quote_buy_fees_or_sibling_fills(self):
        for state in ("cancelled", "open", "held"):
            with self.subTest(state=state):
                t = self.t = _Tape()
                t.submit()
                t.buy()
                if state == "cancelled":
                    t.command("paper_cancel")
                elif state == "held":
                    t.at(57)
                    t.command("paper_sync")
                t.at(60)
                _append(t.events, t.market, "research")
                original = canonical(t.events)
                for seq in (1, 2):
                    reply = self.ask(f"7인 제출 #{seq} 매도 수수료")
                    self.assertIn(f"7인 제출 #{seq}", reply)
                    self.assertIn("매도 주문이 없습니다", reply)
                    self.assertNotRegex(reply, "USDT|BTC|매도 #|매수 #|청산 기록")
                self.assertEqual(original, canonical(t.events))

    def test_expiry_without_liquidity_neither_charges_nor_doubles_unfilled_sell(self):
        t = self.t
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        for bar in t.bars[58:61]:
            bar["volume"] = 0.
        t.at(61)
        t.command("paper_sync")
        t.at(62)
        _append(t.events, t.market, "research")
        latest, expired, buy = order_review(t.events, t.now)["items"]
        self.assertEqual((latest["status"], expired["status"]), ("OPEN", "EXPIRED"))
        self.assertEqual(latest["remaining"], buy["quantity"])
        q = "7인 제출 #1 매도 잔량과 수수료"
        self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        message = self.ask(q)
        for text in ("최근 매도 #5", "체결 대기", f'잔량 {buy["quantity"]:.10g} BTC',
                     "매도 주문 2건", "기한 만료 1건", "누적 매도 체결량 0 BTC", "누적 매도 수수료 0 USDT"):
            self.assertIn(text, message)
        self.assertNotRegex(message, "청산 기록|실현 순손익|매수 #")

    def test_reissued_sales_attribute_only_real_fills_and_latest_remaining(self):
        t = self.t
        t.bars = candles(70)
        t.at(55)
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.bars[57].update(open=105., close=105., low=104., high=106.)
        for n in (58, 62, 66):
            if n > 58:
                for bar in t.bars[n-3:n]:
                    bar["volume"] = 25.
            t.at(n)
            t.command("paper_sync")
        t.at(67)
        _append(t.events, t.market, "research")
        q = "7인 제출 #1 매도 사유가 뭐야?"
        for done in (False, True):
            if done:
                t.at(68)
                t.command("paper_sync")
                t.at(69)
                _append(t.events, t.market, "research")
            doc = order_review(t.events, t.now)
            latest, older, oldest, buy = doc["items"]
            self.assertEqual((older["status"], oldest["status"]), ("EXPIRED", "EXPIRED"))
            fills = [h for row in doc["items"][:-1] for h in row["history"] if h["quantity"]]
            reply = self.ask(q)
            self.assertEqual(reply, self.ask("7인 제출 #1 매도 수수료"))
            for text in ("매도 #6", "손실 제한", "매도 주문 3건", "기한 만료 2건",
                         f'잔량 {latest["remaining"]:.10g} BTC',
                         f'매도 수수료 {fsum(h["fee"] for h in latest["history"]):.10g} USDT',
                         f'누적 매도 체결량 {fsum(h["quantity"] for h in fills):.10g} BTC',
                         f'누적 매도 수수료 {fsum(h["fee"] for h in fills):.10g} USDT'):
                self.assertIn(text, reply)
            self.assertNotIn(f'잔량 {oldest["remaining"]:.10g} BTC', reply)
            total = self.ask(self.realized)
            self.assertIn(f'누적 실현 순손익 {t.personal.book.snapshot()["realized"]:+.9g} USDT', total)
            period = self.ask(self.by_fill)
            self.assertIn(f'매도 체결 {len(fills)}건', period)
            self.assertIn(f'실현 순손익 {t.personal.book.snapshot()["realized"]:+.9g} USDT', period)
            self.assertIn(f'최근 체결 · 7인 제출 #1 · 매도 #{6 if done else 5}', period)
            self.assertEqual("부분 매도 1.5 BTC" in total, not done)
            if done:
                self.assertIn("전량 청산 기록 #8", reply)
            else:
                self.assertIn("체결 대기", reply)
                self.assertIn("체결량 0 BTC", reply)
                self.assertNotIn("청산 기록", reply)
            self.assertIn(f'매수 수수료 {buy["history"][0]["fee"]:.10g} USDT',
                          self.ask("7인 제출 #1 매수 수수료"))

    def test_no_fallback_for_ambiguous_other_scope_and_tampered_cycle(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(65)
        _append(t.events, t.market, "research")
        for q in ("제출 #1과 #9 손익", "제출 #1 2 손익", "제출 #1.5 손익", "제출 #-1 손익",
                  "제출 #01 손익", "제출 #1 말고 다른 손익", "지난달 제출 #1 손익", "어제 개인 모의 손익",
                  "2024년 1월 개인 손익", "주문 #1 손익", "15인 제출 #1 손익", "제출 #1 손익 보고 매도해",
                  "제출 #2 손익", "제출 #1 BTC 방향 결과와 실현액", "ETH 제출 #1 손익",
                  "제출 #1 매수 매도", "제출 #1 매도 잔량과 #2 수수료", "어제 제출 #1 매도 사유"):
            self.assertNotRegex(self.ask(q), r"USDT|청산 기록|매수 #|평가 #|제출 #\d")
        questions = ("7인 제출 #1 청산손익", "7인 제출 #1 매도 수수료")
        for q in questions:
            self.assertNotIn("USDT", answer(t.events[-1]["data"], "MEMORY", q)["answer"])
            for agent in ("AUDITOR", "EXECUTOR", "SHIELD", "OFFICE", "ORG"):
                replies = brief(dict(agent=agent, task="ASK", question=q, round_seq=6, reply_seq=0), t.events)["replies"]
                for row in replies:
                    self.assertIn("MEMORY에게", row["answer"])
                    self.assertNotRegex(row["answer"], "USDT|매도 #")
        t.events[4]["data"]["outcome"]["fees"] += 1
        for q in questions:
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                self.ask(q)

    def test_no_private_cycle_from_evicted_submission_or_unbound_round(self):
        t = self.t
        t.buy()
        t.submit()
        # 100 newer ballots displace the selected SUBMIT. A price receipt
        # left in the frame would still not authorize a settlement lookup.
        sibling = t.events[-1]["data"]
        for _ in range(99):
            t.append("SUBMIT", sibling)
        t.exit()
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        frozen = t.events[-1]["data"]
        memory = frozen["frame"]["inputs"]["memory"]
        self.assertNotIn("USDT", self.ask("이번 달 개인 모의 손익"))
        self.assertEqual(len(memory), 100)
        self.assertTrue(any(r.get("subject_seq") == 1 for r in memory))
        self.assertFalse(any(r["seq"] == 1 for r in memory))
        self.assertIn("해당 제출을 확인할 수 없습니다", self.ask("7인 제출 #1의 청산손익은?"))
        self.assertIn("해당 제출을 확인할 수 없습니다", self.ask("7인 제출 #1 매도 수수료"))
        self.assertIn("연결된 주문이 없어", self.ask("7인 제출 #102의 청산손익은?"))
        self.assertIn("매도 주문이 없습니다", self.ask("7인 제출 #102 매도 잔량"))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            submission_cycle(t.events, len(t.events), deepcopy(frozen), 102)

        q = "당시 개인 원장 기준 이번 달 손실 원인을 분석해줘."
        self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        before = canonical(t.events)
        row, = t.items()
        archive = "당시 보관함 기준 7인 제출 #1의 청산 손익은?"
        trade = self.ask(archive)
        for phrase in ("당시 보관함 기준 · 개인 모의 원장", "7인 제출 #1 · 매수 #2", "전량 청산 기록 #105",
                       f'비용 후 실현 순손익 {row["net"]:+.9g} USDT', f'수수료 {row["fees"]:.9g}',
                       f'스프레드 {row["spread"]:.9g}', f'슬리피지 {row["slippage"]:.9g}'):
            self.assertIn(phrase, trade)
        self.assertNotRegex(trade, "평가 #|PRIVATE_|paper_check|audit_bars")
        self.assertNotIn("USDT", self.ask("7인 제출 #1의 청산 손익은?"))
        self.assertNotIn("USDT", self.ask(archive.replace("#1", "#3")))
        self.assertEqual(canonical(t.events), before)
        result = self.ask(q)
        for part in ("당시 개인 원장 기준", "최근 기억 밖 1건", "개인 모의 전량 청산 1건",
                     f'실현 순손익 {row["net"]:+.9g} USDT', "7인 제출 #1 · 청산 기록 #105",
                     "상승 적중 1/1건", "평가 #106"):
            self.assertIn(part, result)
        self.assertEqual(result, self.ask("MEMORY에게 당시 개인 원장 기준 이번달 개인 모의 수수료는?"))
        self.assertNotIn("USDT", self.ask("당시 개인 원장 기준 지난달 손익"))
        self.assertNotIn("USDT", answer(frozen, "MEMORY", q)["answer"])
        for agent in ("MEMORY", "AUDITOR", "ORG"):
            message = brief(dict(agent=agent, task="ASK", question=q, round_seq=len(t.events), reply_seq=0), t.events)
            for reply in message["replies"]:
                if agent == "MEMORY":
                    self.assertEqual(reply["answer"], result)
                else:
                    self.assertNotRegex(reply["answer"], "USDT|청산 기록|최근 기억 밖")
        self.assertEqual(canonical(t.events), before)
        totals = self.ask(self.overview)
        for value in ("전체 7인 제출 101건", "주문 없음 100건", "청산 완료 1건", "청산 기록 #105",
                      f'실현 순손익 {row["net"]:+.9g} USDT'):
            self.assertIn(value, totals)
        self.assertNotIn("…", totals)
        realized = self.ask(self.realized)
        self.assertIn("7인 제출 #1 · 청산 기록 #105", realized)
        self.assertIn(f'누적 실현 순손익 {row["net"]:+.9g} USDT', realized)
        self.assertNotIn("평가 #", realized)
        self.assertEqual(canonical(t.events), before)
        t.events[104]["data"]["outcome"]["net"] += 1
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            self.ask(self.realized)
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            self.ask(self.overview)
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            self.ask(q)

    def test_ledger_period_has_strict_time_and_topic_boundaries(self):
        t = self.t
        t.buy()
        t.exit()
        t.at(60)
        _append(t.events, t.market, "research")
        q = "당시 개인 원장 기준 오늘 청산"
        first = self.ask(q)
        self.assertIn("최근 기억 밖 0건", first)
        self.assertIn("평가 전 1건 (기간 대기 1건 · 마감 후 미평가 0건)", first)
        self.assertNotIn("가장 이른 미평가", first)
        self.assertNotRegex(first, "적중|평가 #")
        for extra in ("이번 달과 지난 달 비용 비교", "작년 청산", "이번 달 주문해", "오늘 BTC와 ETH 손실",
                      "오늘 제출 #1 손익", "이번 달 매도해", "이번 주 통계", "당시 개인 원장 기준 오늘 손익"):
            self.assertNotIn("USDT", self.ask("당시 개인 원장 기준 " + extra))
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        self.assertIn("평가 #7", self.ask(q))
        past = brief(dict(agent="MEMORY", task="ASK", question=q, round_seq=6, reply_seq=0), t.events)
        self.assertEqual(first, past["replies"][0]["answer"])

    def test_settlements_distinguish_elapsed_windows_from_pending_at_the_saved_cutoff(self):
        t = self.t
        t.submit()  # Same price window, no order. Only the next signal owns a settlement.
        t.buy()
        t.exit()
        t.audit()
        for shift in (100, 200, 300):
            t.bars = candles(65)
            for bar in t.bars:
                bar["timestamp_ms"] += shift*I
            t.at(55)
            t.buy()
            t.exit()
        t.at(62)
        # The last six-bar window closes exactly at this research cutoff.
        # The current chart can grade it, but the frozen round cannot yet.
        self.assertEqual(readiness(t.events, t.market, t.now)["items"],
                         [dict(seq=8, state="GAP"), dict(seq=13, state="GAP"), dict(seq=18, state="DIRECT")])
        _append(t.events, t.market, "research")
        selected = len(t.events)
        before = canonical(t.events)
        q = "당시 개인 원장 기준 이번 달 청산"
        monthly = self.ask(q)
        overview = self.ask(self.overview)
        self.assertIn("동일 구간 중복 1건", overview)
        for reply in (monthly, overview):
            self.assertIn("전량 청산 4건", reply)
            self.assertIn("평가 전 3건 (기간 대기 1건 · 마감 후 미평가 2건)", reply)
            self.assertIn("제출 #8 · 청산 기록 #12 · 6봉 마감 2023-11-15 20:45 KST", reply)
            self.assertIn("시세와 저장 여유", reply)
            self.assertIn("청산한 거래의 6봉 상승 적중 1/1건", reply)
            self.assertNotRegex(reply, "시세 누락|평가 가능|…")
        today = self.ask("당시 개인 원장 기준 오늘 청산")
        self.assertIn("평가 전 2건 (기간 대기 1건 · 마감 후 미평가 1건)", today)
        self.assertIn("제출 #13 · 청산 기록 #17 · 6봉 마감 2023-11-16 05:05 KST", today)
        self.assertNotIn("제출 #8", today)
        self.assertEqual(canonical(t.events), before)
        t.audit()
        t.at(63)
        _append(t.events, t.market, "research")
        updated = self.ask(q)
        self.assertIn("평가 전 2건 (기간 대기 0건 · 마감 후 미평가 2건)", updated)
        self.assertIn("청산한 거래의 6봉 상승 적중 2/2건", updated)
        saved = json.loads(canonical(t.events))
        prior = brief(dict(agent="MEMORY", task="ASK", question=q, round_seq=selected, reply_seq=0), saved)
        self.assertEqual(prior["replies"][0]["answer"], monthly)

    def test_overview_is_explicit_and_replays_each_submission_not_each_candle(self):
        t = self.t
        t.submit()
        t.buy()
        t.submit()
        t.exit()
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        frozen = t.events[-1]["data"]
        before = canonical(t.events)
        reply = self.ask(self.overview)
        for text in ("전체 7인 제출 3건", "출처 · Bybit 3건 · CSV 0건", "주문 없음 2건",
                     "미주문 내역 · 과거 CSV 0건 · Bybit 관망 0건 · 하락 0건 · 상승 2건.",
                     "상승 미주문 심사 · 당시 제한 없이 통과 1건 · 같은 봉 선행 매수 0건 · 같은 봉 SHIELD 거부 0건",
                     "심사 미통과 1건 · 자료·검산 문제 0건 · 기록 미확인 0건. 미주문 사유는 단정할 수 없습니다.",
                     "청산 완료 1건", "가격 평가 · 완료 3건", "동일 구간 중복 2건",
                     "적중 1/1건", "7인 제출 #2 · 청산 기록 #7"):
            self.assertIn(text, reply)
        for text in (self.overview, "MEMORY에게 당시 개인 원장 기준 전체 7인 제출 결과 알려줘",
                     "당시 개인 원장 기준 전체 손익"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(self.ask(text), reply)
        for text in ("전체 제출 결과", "이번 달 전체 제출 결과", "개인 원장 기준 전체 손익",
                     self.overview + "지금 주문해줘", "ETH " + self.overview, self.overview+" #1"):
            self.assertNotIn("전체 7인 제출", self.ask(text))
        self.assertNotIn("USDT", answer(frozen, "MEMORY", self.overview)["answer"])
        for agent in ("ORG", "AUDITOR"):
            doc = brief(dict(agent=agent, task="ASK", question=self.overview, round_seq=len(t.events),
                             reply_seq=0), t.events)
            for item in doc["replies"]:
                self.assertNotRegex(item["answer"], "USDT|전체 7인 제출|주문 없음|청산 기록|미주문")
        self.assertEqual(canonical(t.events), before)

    def test_overview_separates_spent_slot_denial_missing_data_and_unverified_screenings(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        t.submit()  # The quote passed again, but that slot was already used.
        t.submit()
        del t.events[-1]["data"]["paper_check"]
        t.submit()
        t.events[-1]["data"]["paper_check"]["reason"] = "PRIVATE_TEXT"
        t.market = dict(t.market, observations={})
        t.submit()
        t.append("RISK_STOP", {})
        t.submit()
        t.at(57)
        _append(t.events, t.market, "research")
        before = canonical(t.events)
        reply = self.ask(self.overview)
        for text in ("전체 7인 제출 6건", "주문 없음 5건", "미체결 종료 1건", "하락 0건 · 상승 5건.",
                     "당시 제한 없이 통과 0건 · 같은 봉 선행 매수 1건 · 같은 봉 SHIELD 거부 0건",
                     "심사 미통과 1건 · 자료·검산 문제 1건 · 기록 미확인 2건"):
            self.assertIn(text, reply)
        self.assertNotRegex(reply, "PRIVATE|USDT|%|사용자 취소")
        self.assertEqual(canonical(t.events), before)

    def test_overview_only_earlier_same_slot_veto_blocks_a_passing_quote(self):
        t = self.t
        t.submit()
        _append(t.events, dict(t.market, observations={}), "research", "review", "finish")
        t.personal = Personal(t.events)
        t.submit()
        t.at(57)
        _append(t.events, t.market, "research")
        payload = dict(agent="MEMORY", task="ASK", round_seq=len(t.events), reply_seq=0, question=self.overview)
        prior = brief(payload, t.events)
        reply = prior["replies"][0]["answer"]
        self.assertIn("당시 제한 없이 통과 1건 · 같은 봉 선행 매수 0건 · 같은 봉 SHIELD 거부 1건", reply)
        self.assertIn("심사 미통과 0건 · 자료·검산 문제 0건 · 기록 미확인 0건", reply)
        t.append("RISK_STOP", {})
        self.assertEqual(brief(payload, t.events), prior)

    def test_overview_distinguishes_short_from_a_legacy_error_sentinel(self):
        t = self.t
        for row in t.bars:
            row.update(open=200-row["open"], close=200-row["close"],
                       high=200-row["low"], low=200-row["high"])
        t.at(55)
        _committee(t.events, t.market)
        data = deepcopy(t.events[-1]["data"])
        del data["audit_bars"]
        data["rows"]["COMMANDER"].update(status="ERROR", decision="WAIT")
        t.append("SUBMIT", data)
        t.at(57)
        _append(t.events, t.market, "research")
        reply = self.ask(self.overview)
        self.assertIn("Bybit 관망 0건 · 하락 1건 · 상승 0건 · 판단 미확인 1건.", reply)
        self.assertNotRegex(reply, "상승 미주문 심사|SHIELD|USDT")

    def test_overview_no_order_includes_archive_and_wait_without_a_hypothetical_return(self):
        t = self.t
        t.bars[54]["volume"] = 1.
        t.at(55)
        t.submit()
        copy = deepcopy(t.events[0]["data"])
        copy.update(source="CSV", status="HISTORY")
        del copy["audit_bars"], copy["paper_check"]
        t.append("SUBMIT", copy)
        t.audit()
        t.at(65)
        _append(t.events, t.market, "research")
        reply = self.ask(self.overview)
        for text in ("출처 · Bybit 1건 · CSV 1건", "주문 없음 2건", "가격 평가 · 완료 1건",
                     "미주문 내역 · 과거 CSV 1건 · Bybit 관망 1건 · 하락 0건 · 상승 0건.",
                     "과거 자료 1건", "관망 1건", "방향 표본 없음"):
            self.assertIn(text, reply)
        self.assertNotRegex(reply, "USDT|적중 0/0|%|상승 미주문 심사")

    def test_overview_keeps_touching_windows_and_excludes_duplicate_and_overlap(self):
        t = self.t
        t.bars = candles(77)
        # Give the chair the volume confirmation required for direction,
        # including both publications in the same evaluation window.
        for index in (60, 61, 66):
            t.bars[index]["volume"] = 2500.
        for size in (55, 61, 62, 62, 67):
            _committee(t.events, report(t.bars[:size]))
        self.assertEqual(_grade(t.events, report(t.bars[:76])), 5)
        t.at(77)
        _append(t.events, t.market, "research")
        reply = self.ask(self.overview)
        for expected in ("주문 없음 5건", "가격 평가 · 완료 5건", "동일 구간 중복 1건",
                         "겹침 1건 제외", "방향 적중 3/3건"):
            self.assertIn(expected, reply)
        self.assertNotIn("USDT", reply)

    def test_overview_does_not_promise_an_assessment_after_prices_have_expired(self):
        t = self.t
        bars = candles(320)
        _committee(t.events, report(bars[:55]))
        t.market = report(bars[-55:])
        t.close = t.market["market"]["close_ms"]
        t.now = t.close + 10_000
        self.assertEqual(audit_history(t.events, t.now)["audit"]["items"][0]["status"], "READY")
        self.assertEqual(readiness(t.events, t.market, t.now)["items"], [dict(seq=2, state="GAP")])
        _append(t.events, t.market, "research")
        before = canonical(t.events)
        answer = self.ask(self.overview)
        for text in ("마감 후 미평가 1건", "시세와 저장 여유", "방향 표본 없음", "주문 없음 1건"):
            self.assertIn(text, answer)
        self.assertNotRegex(answer, "평가 가능|USDT|적중 0/0")
        self.assertEqual(canonical(t.events), before)
        payload = dict(agent="MEMORY", task="ASK", round_seq=len(t.events), reply_seq=0, question=self.overview)
        prior = brief(payload, t.events)
        self.assertEqual(prior["replies"][0]["answer"], answer)
        prior["replies"][0]["answer"] = "이전 버전의 답변 · 평가 가능 1건"
        t.append("BRIEF", prior)
        self.assertEqual(summary(t.events)["items"][-1]["replies"], prior["replies"])

    def test_overview_distinguishes_no_memory_late_unpinned_and_due(self):
        t = self.t
        _append(t.events, t.market, "research")
        reply = self.ask(self.overview)
        self.assertIn("전체 제출 집계를 보류", reply)
        self.assertNotRegex(reply, "USDT|0건")
        self.assertNotRegex(self.ask(self.realized), "USDT|0건|체결 기록이 없습니다")
        t = self.t = _Tape()
        t.submit()
        data = deepcopy(t.events[0]["data"])
        del data["audit_bars"], data["paper_check"]
        t.append("SUBMIT", data)
        t.at(56)
        t.append("SUBMIT", t.events[0]["data"])
        t.at(65)
        _append(t.events, t.market, "research")
        answer = self.ask(self.overview)
        for text in ("출처 · Bybit 3건", "가격 평가 · 완료 0건", "마감 후 미평가 1건",
                     "상승 1건 · 판단 미확인 2건.", "당시 제한 없이 통과 1건",
                     "제출 지연 1건", "기준 미확인 1건", "방향 표본 없음"):
            self.assertIn(text, answer)
        self.assertNotIn("USDT", answer)
