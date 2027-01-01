"""A later verified V26 submission may supply a whole price window, never its vote."""
from copy import deepcopy
from datetime import datetime
from threading import Lock
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_audit as audit
from agents.analysis_app import Research
from agents.analysis_team import canonical
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from . import test_paper_room_audit_session as sessions
    from .test_paper_room import candles
    from .test_paper_room_audit_queue import _commit
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    import test_paper_room_audit_session as sessions
    from test_paper_room import candles
    from test_paper_room_audit_queue import _commit
    from test_paper_room_audit_score import fixture
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


class SubmissionPriceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        cls.bars = candles(262)
        cls.market = report(cls.bars[62:])
        cls.now = cls.market["market"]["close_ms"] + 10_000
        cls.original = fixture(cls.bars[:55])[1]
        cls.direct = report(cls.bars[:62])
        cls.direct_ms = cls.direct["market"]["close_ms"] + 10_000

    def quote(self, offset=7, seq=2):
        bars = deepcopy(self.bars[:55+offset])
        data = fixture(bars)[1]["data"]
        key = audit.submission_quote(data, report(bars))
        self.assertRegex(key, r"^[a-f0-9]{64}$")
        data["audit_quote_id"] = key
        return dict(seq=seq, kind="SUBMIT", created_ms=data["close_ms"]+10_000, data=data)

    def first(self, events, market=None, **kwargs):
        item = audit.readiness(events, market or self.market, self.now, **kwargs)["items"][0]
        self.assertEqual(item["seq"], 1)
        return item["state"]

    def reject(self, events, data):
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.verify_pending(events, data, self.now)
        pending = dict(kind="AUDIT", data=data, seq=len(events)+1, created_ms=self.now)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.recorded([*events, pending])

    def test_private_desk_restart_recovers_legacy_research_revision_and_chair_once(self):
        case = sessions.AuditSessionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.submit()
        case.send("research")
        case.send("review")
        case.at(56)
        case.send("revise")
        case.send("review")
        case.at(63)
        direct = audit.prepare(case.events(), case.data, int(case.now*1000))
        published = case.submit()
        for field in ("audit_bars", "audit_quote_id"):
            self.assertNotIn(field, canonical(published))
        quote = case.events()[-1]
        self.assertEqual((quote["kind"], quote["seq"]), ("SUBMIT", 8))
        self.assertEqual(quote["data"]["audit_bars"], case.bars[8:63])
        self.assertRegex(quote["data"]["audit_quote_id"], r"^[a-f0-9]{64}$")
        case.at(260)
        case.restart()
        with self.assertRaises(PermissionError):
            case.view()
        _, case.cookie = case.accounts.handle(dict(action="login", code=case.code), "", None)
        before = case.view()
        self.assertEqual(case.check(), [dict(seq=n, state="SUBMISSION") for n in range(2, 7)]
                         + [dict(seq=8, state="DIRECT")])
        self.assertEqual(case.view(), before)
        command = case.command("audit")
        after = case.send("audit")
        for key in ("events", "paper", "risk", "team", "dialogue"):
            self.assertEqual(before[key], after[key])
        self.assertNotIn("audit_quote_id", canonical(after))
        scores = list(reversed(after["audit"]["items"]))
        self.assertEqual([len(r["rows"]) for r in scores], [7, 15, 0, 15, 0, 7])
        self.assertEqual([r.get("quote_submission_seq") for r in scores], [8]*5+[None])
        self.assertEqual([r["bars"] for r in case.events()[-1]["data"]["records"][:-1]],
                         [r["bars"] for r in direct["records"]])
        case.restart()
        self.assertEqual(case.store.handle(case.cookie, command, None), after)
        self.assertEqual(case.check(), [])

    def test_memory_cites_only_its_own_source_after_the_audit_is_available(self):
        from agents.analysis_submission_direction import read

        case = sessions.AuditSessionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.submit()
        case.at(62)
        case.submit()
        case.at(259)
        _, case.cookie = case.accounts.handle(dict(action="login", code=case.code), "", None)
        case.send("research")
        case.send("audit")
        case.send("review")
        case.at(260)
        case.send("revise")
        events = case.events()
        earlier = read(events, 5, events[4]["data"], 2, "ORBIT")
        self.assertNotIn("후속 7인 제출", earlier)
        self.assertNotIn("평가 #6", earlier)
        reply = read(events, 8, events[7]["data"], 2, "ORBIT")
        self.assertIn("후속 7인 제출 #4", reply)
        self.assertIn("평가 #6", reply)
        self.assertNotIn("후속 7인 제출", read(events, 8, events[7]["data"], 4, "ORBIT"))

    def test_last_boundary_and_all_seven_bars_must_be_in_one_submission(self):
        original = [self.original]  # This legacy target predates quote markers.
        direct = audit.prepare(original, self.direct, self.direct_ms)
        _commit(original, direct, self.direct_ms)
        expected, = audit.recorded(original)
        for offset in (7, 54):
            with self.subTest(offset=offset):
                events = [self.original, self.quote(offset)]
                self.assertEqual(self.first(events), "SUBMISSION")
                receipt = audit.prepare(events, self.market, self.now)
                row = receipt["records"][0]
                self.assertEqual(row, dict(direct["records"][0], quote_submission_seq=2, digest=row["digest"]))
                self.assertNotEqual(row["digest"], direct["records"][0]["digest"])
                _commit(events, receipt, self.now)
                self.assertEqual(audit.recorded(events)[0], dict(expected, audit_seq=3, recorded_ms=self.now,
                                                                 quote_submission_seq=2))
        early, late = self.quote(6), self.quote(55)
        # The first ends one candle too soon. The second has all seven
        # following bars, but lacks the overlapping signal candle.
        for sources in ([early], [late], [early, dict(late, seq=3)]):
            self.assertEqual(self.first([self.original, *sources]), "GAP")

    def test_legacy_without_marker_can_be_scored_but_cannot_supply_quotes(self):
        source = self.quote()
        del source["data"]["audit_quote_id"]
        events = [self.original, source]
        self.assertEqual(self.first(events), "GAP")
        receipt = audit.prepare(events, self.market, self.now)
        _commit(events, receipt, self.now)
        score, = audit.recorded(events)
        self.assertEqual(score["seq"], 2)
        self.assertNotIn("quote_submission_seq", score)

    def test_a_scored_source_can_still_supply_prices_without_relaying_its_result(self):
        events = [self.original, dict(self.original, seq=2), self.quote(seq=3)]
        missing = dict(self.market, observations={})
        first = audit.prepare(events, missing, self.now)
        self.assertEqual([row["seq"] for row in first["records"]], [3])
        _commit(events, first, self.now)
        recovered = audit.prepare(events, self.market, self.now)
        _commit(events, dict(recovered, records=recovered["records"][:1]), self.now)
        later = audit.prepare(events, self.market, self.now)
        row, = later["records"]
        self.assertEqual(row, recovered["records"][1])
        self.assertEqual(row["quote_submission_seq"], 3)
        # No chain through the indirect assessment of the same signal at #5.
        link = dict(row, reused_audit_seq=5, reused_subject_seq=1)
        del link["quote_submission_seq"]
        self.reject(events, dict(later, records=[link]))
        row["bars"][0]["volume"] += 1
        self.assertEqual(events[2]["data"]["audit_bars"][48], self.bars[55])
        self.reject(events, later)

    def test_both_observers_and_matching_chart_required_for_recovery_only(self):
        source = self.quote()
        events = [self.original, source]
        data = dict(source["data"])
        marker = data.pop("audit_quote_id")
        self.assertEqual(audit.submission_quote(data, self.direct), marker)
        for changes in (dict(status="DELAYED"), dict(source="CSV"), dict(symbol="ETHUSDT"),
                        dict(orders_enabled=True), dict(observations={}), dict(paper_only=False)):
            self.assertIsNone(audit.submission_quote(data, dict(self.direct, **changes)))
        for change in (dict(chart_check=dict(status="MATCHED", differences=1)),
                       dict(status="DELAYED"), dict(checked=self.market["asof"]), dict(ledger={})):
            market = deepcopy(self.direct)
            market["observations"]["bybit"].update(change)
            self.assertIsNone(audit.submission_quote(data, market))
        changed = deepcopy(self.direct)
        changed["market"]["bars"][8]["volume"] += 1
        self.assertIsNone(audit.submission_quote(data, changed))
        changed = deepcopy(self.direct)
        changed["observations"]["bybit"]["ledger"]["close"] += 1
        self.assertIsNone(audit.submission_quote(data, changed))
        self.assertEqual(self.first(events, dict(self.market, observations={})), "GAP")
        self.assertEqual(self.first(events, history=lambda *_: None), "GAP")
        self.assertEqual(self.first(events, history=lambda *_: None, reconcile=lambda *_: False), "CONFLICT")
        self.assertEqual(self.first(events, history=lambda *_: None, reconcile=lambda *_: True), "SUBMISSION")

    def _observer_after_measured_period(self):
        bars = candles(270)
        market = report(bars[70:])
        close = market["market"]["close_ms"]
        now = close + 10_000
        app = Research.__new__(Research)
        app.public, app.lock, app.history, app.training = True, Lock(), {}, {}
        app.clock = lambda: datetime.fromisoformat(market["asof"])
        rows = deepcopy(bars[64:])
        app.observations = {"bybit": dict(checked=market["asof"], close_ms=close, incident=None,
                                         _daily_rows=(PROVIDERS["bybit"], rows, {}))}
        args = dict(history=app.paper_history, reconcile=app.audit_prices_match)
        return bars, market, now, rows, args

    def test_local_dispute_after_measured_period_excludes_whole_price_source(self):
        bars, market, now, rows, args = self._observer_after_measured_period()
        # After #1's measured period, inside #2's 55 bars, before the current chart.
        rows[0]["volume"] += 1
        events = [self.original, self.quote(15)]
        checks = audit.readiness(events, market, now, **args)
        self.assertEqual(checks["items"], [dict(seq=n, state="CONFLICT") for n in (1, 2)])
        with self.assertRaises(audit.AuditConflict):
            audit.plan(events, market, now, **args)
        rows[0] = bars[64]
        record = audit.plan(events, market, now, **args).receipt["records"][0]
        self.assertEqual((record["seq"], record["quote_submission_seq"]), (1, 2))
        # An independent, shorter submission does not cover the disputed bar.
        rows[0] = dict(bars[64], volume=bars[64]["volume"] + 1)
        events = [self.original, self.quote(7), self.quote(15, seq=3)]
        record = audit.plan(events, market, now, **args).receipt["records"][0]
        self.assertEqual((record["seq"], record["quote_submission_seq"]), (1, 2))

    def test_disqualified_quote_keeps_earlier_missing_price_separate(self):
        # Missing bar 55 belongs to the earlier ballot. Bar 64 belongs
        # only to the later quote and conflicts with the current chart.
        events = [self.original, self.quote(15)]
        self.assertEqual(self.first(events), "SUBMISSION")
        changed = deepcopy(self.bars[62:])
        changed[2]["volume"] += 1
        market = report(changed)
        self.assertEqual(audit.readiness(events, market, self.now)["items"],
                         [dict(seq=1, state="GAP"), dict(seq=2, state="CONFLICT")])
        with self.assertRaises(audit.AuditConflict):
            audit.plan(events, market, self.now)
        self.assertEqual(self.first(events), "SUBMISSION")

    def test_research_witness_excludes_local_dispute_outside_window_not_saved_score(self):
        bars, market, now, rows, args = self._observer_after_measured_period()
        witness = fixture(bars[:70])[2]
        events = [self.original, witness]
        clean = audit.plan(events, market, now, **args).receipt
        self.assertEqual(clean["records"][0]["witness_seq"], 2)
        saved = events.copy()
        _commit(saved, dict(clean, records=clean["records"][:1]), now)
        previous = audit.recorded(saved)
        # The amended bar was part of the 15-person snapshot, but not
        # of the older seven prices or today's rolling chart.
        rows[0]["volume"] += 1
        self.assertEqual(audit.recorded(saved), previous)
        self.assertEqual(audit.readiness(events, market, now, **args)["items"],
                         [dict(seq=n, state="CONFLICT") for n in (1, 2)])
        with self.assertRaises(audit.AuditConflict):
            audit.plan(events, market, now, **args)
        rows[0] = bars[64]
        self.assertEqual(audit.plan(events, market, now, **args).receipt, clean)

    def test_research_witness_checks_chart_pins_even_without_local_observer_callback(self):
        witness = fixture(self.bars[:70])[2]
        events = [self.original, witness]
        self.assertEqual(self.first(events), "WITNESS")
        changed = deepcopy(self.bars[62:])
        changed[2]["volume"] += 1
        market = report(changed)
        self.assertEqual(self.first(events, market), "CONFLICT")
        with self.assertRaises(audit.AuditConflict):
            audit.plan(events, market, self.now)

    def test_research_witness_preflight_checks_all_pins_without_regrading_saved_history(self):
        events = [self.original, fixture(self.bars[:70])[2]]
        staged = audit.prepare(events, self.market, self.now)
        # Stage only #1. A separate assessment of #2 would reject the
        # disputed volume on its own, even without checking the witness.
        staged = dict(staged, records=staged["records"][:1])
        self.assertEqual(staged["records"][0]["witness_seq"], 2)
        bars = self.bars[63:118]
        consistent = dict(fixture(bars)[1], seq=3)
        audit.verify_pending([*events, consistent], staged, self.now)
        bars = deepcopy(bars)
        bars[1]["volume"] += 1  # Index 64 is outside #1's prices [55:62].
        amended = dict(fixture(bars)[1], seq=3)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.verify_pending([*events, amended], staged, self.now)

        # A score committed at close 117 precedes the amendment at 118.
        prior = report(self.bars[62:117])
        stamp = prior["market"]["close_ms"] + 10_000
        receipt = audit.prepare(events, prior, stamp)
        _commit(events, dict(receipt, records=receipt["records"][:1]), stamp)
        saved = audit.recorded(events)
        self.assertEqual(saved[0]["witness_seq"], 2)
        self.assertEqual(audit.recorded([*events, dict(amended, seq=4)]), saved)

    def test_research_witness_can_use_a_later_independent_complete_frame(self):
        bars = candles(311)
        market = report(bars[111:])
        now = market["market"]["close_ms"] + 10_000
        first = fixture(bars[40:95])[1]
        long_frame = fixture(bars[:108])[2]
        later = dict(fixture(bars[54:111])[2], seq=3)
        # Only the long frame includes the disputed bar before the signal.
        events = [first, long_frame, later]
        planned = audit.plan(events, market, now, history=lambda *_: None,
                             reconcile=lambda _, window: bars[25] not in window)
        self.assertEqual(planned.counts(), dict(scored=2, missing=0, conflicts=1, remaining=0))
        recovered, direct = planned.receipt["records"]
        self.assertEqual((recovered["seq"], recovered["witness_seq"], direct["seq"]), (1, 3, 3))
        self.assertEqual(recovered["bars"], bars[95:102])
        audit.verify_pending(events, planned.receipt, now)

    def test_research_frame_without_matched_ledger_cannot_witness(self):
        with patch("agents.analysis_team._paper", return_value={}):
            witness = fixture(self.bars[:70])[2]
        self.assertNotIn("ledger", witness["data"]["frame"]["inputs"])
        self.assertEqual(self.first([self.original, witness]), "GAP")

    def test_direct_bridge_witness_reuse_and_own_complete_sync_precede_submission(self):
        events = [self.original, self.quote()]
        direct = audit.readiness(events, self.direct, self.direct_ms)
        self.assertEqual(direct["items"], [dict(seq=1, state="DIRECT")])
        self.assertEqual(self.first(events, history=lambda *_: (self.bars[55:62], 1)), "BRIDGE")
        witness = fixture(self.bars[:62])[2]
        self.assertEqual(self.first([*events, dict(witness, seq=3)]), "WITNESS")
        duplicate = [self.original, dict(self.original, seq=2), self.quote(seq=3)]
        direct = audit.prepare(duplicate, self.direct, self.direct_ms)
        _commit(duplicate, dict(direct, records=direct["records"][:1]), self.direct_ms)
        self.assertEqual(audit.readiness(duplicate, self.market, self.now)["items"][0],
                         dict(seq=2, state="REUSED"))
        tape = _Tape()
        tape.buy()
        tape.at(62)
        tape.command("paper_sync")
        self.assertEqual(self.first([*tape.events, self.quote(seq=4)]), "PAPER")

    def test_origin_marker_clock_and_unused_quote_bars_bound_to_receipt(self):
        events = [self.original, self.quote()]
        receipt = audit.prepare(events, self.market, self.now)
        entry = receipt["records"][0]
        self.assertEqual(entry["quote_submission_seq"], 2)
        # Exclude #2's own assessment so only the link to #1 can reject it.
        receipt = dict(receipt, records=[entry])
        audit.verify_pending(events, receipt, self.now)
        for changes in (dict(quote_submission_seq=True), dict(quote_submission_seq=2.),
                        dict(quote_submission_seq=1), dict(quote_submission_seq=3),
                        dict(witness_seq=2), dict(reused_audit_seq=2, reused_subject_seq=1),
                        dict(paper_buy_seq=1, paper_sync_seq=2), dict(bridged=1), dict(indirect=1)):
            self.reject(events, dict(receipt, records=[dict(entry, **changes)]))
        self.reject(events, dict(receipt, records=[{k:v for k,v in entry.items() if k!="quote_submission_seq"}]))
        for change in (dict(audit_quote_id="0"*64), dict(audit_quote_id=None), dict(meeting_id="other"),
                       dict(source="CSV"),
                       dict(status="DELAYED"), dict(asof=self.market["asof"])):
            changed = dict(events[1], data=dict(events[1]["data"], **change))
            self.reject([self.original, changed], receipt)
        for stamp in (self.direct_ms-1, self.direct_ms+I, self.now+1):
            self.reject([self.original, dict(events[1], created_ms=stamp)], receipt)
        for i in (0, 47, 48, 51, 54):
            changed = deepcopy(events)
            changed[1]["data"]["audit_bars"][i]["volume"] += 1
            self.reject(changed, receipt)
        # Even changing the skipped publication candle in both places does
        # not alter the six scored prices. Its original proof must still fail.
        changed, altered = deepcopy(events), deepcopy(receipt)
        changed[1]["data"]["audit_bars"][48]["volume"] += 1
        altered["records"][0]["bars"][0]["volume"] += 1
        self.reject(changed, altered)
