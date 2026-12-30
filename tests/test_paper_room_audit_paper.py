"""Verify only the owner's original forward prices, never the simulation return."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_audit as audit
from agents import analysis_trade_review as trades
from agents.analysis_schedule import RETRY_MS
from agents.analysis_schedule_timing import INTERVAL_MS as I, LAG_MS
from agents.analysis_team import canonical, frame

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_schedule import BASE, ScheduleFixture
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room import candles
    from test_paper_room_schedule import BASE, ScheduleFixture
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


class ArchivedPaperPriceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        cls.market = report(candles(262)[62:])
        cls.now = cls.market["market"]["close_ms"] + 10_000

    def setUp(self):
        t = self.t = _Tape()
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        t.at(62)
        t.command("paper_sync")
        self.events = t.events

    def check(self, events=None, market=None, **kwargs):
        return audit.readiness(events or self.events, market or self.market, self.now, **kwargs)["items"]

    def record(self, events=None):
        return audit.prepare(events or self.events, self.market, self.now)

    def reject(self, data, events=None):
        events = events or self.events
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.verify_pending(events, data, self.now)
        added = dict(kind="AUDIT", data=data, created_ms=self.now, seq=len(events)+1)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.recorded([*events, added])

    def test_identical_measurement_after_sell_and_chart_rolloff(self):
        t = self.t
        before = canonical(self.events)
        original = t.items()[0]
        with patch.object(trades, "paper_windows", side_effect=AssertionError):
            direct = audit.prepare(self.events, t.market, t.now)
            bridged = audit.prepare(self.events, self.market, self.now, lambda *_: (t.bars[55:62], 0))
        self.assertEqual(bridged["records"], [dict(direct["records"][0], bridged=7)])
        self.assertEqual(self.check(), [dict(seq=1, state="PAPER")])
        receipt = self.record()
        audit.verify_pending(self.events, receipt, self.now)
        self.assertEqual(before, canonical(self.events))
        row, = receipt["records"]
        self.assertEqual(row, dict(direct["records"][0], digest=row["digest"],
                                   paper_buy_seq=2, paper_sync_seq=5))
        self.assertNotEqual(row["digest"], direct["records"][0]["digest"])
        t.now = self.now
        t.append("AUDIT", receipt)
        scored, = audit.recorded(self.events)
        self.assertEqual((scored["open"], scored["close"]), (t.bars[56]["open"], t.bars[61]["close"]))
        self.assertEqual(t.items(), [dict(original, grade="SCORED", audit_seq=6, change_pct=scored["change_pct"])])
        summary = trades.outcomes(self.events, self.now)
        self.assertEqual(summary["audit"]["items"], [scored])
        self.assertEqual(summary["settlements"], t.items())
        self.assertEqual(self.check(), [])
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            self.record()
        # A subsequent private receipt must not affect a past observation.
        with patch.object(trades, "paper_windows", wraps=trades.paper_windows) as replay:
            self.assertEqual(audit.recorded(self.events), [scored])
            self.assertEqual(len(replay.call_args.args[0]), 5)

    def test_no_substitution_for_another_same_slot_signal_or_prior_receipt(self):
        t = _Tape()
        t.submit()
        t.buy()
        t.submit()
        t.at(62)
        t.command("paper_sync")
        self.assertEqual(self.check(t.events), [dict(seq=1, state="GAP"), dict(seq=2, state="PAPER"),
                                                dict(seq=4, state="GAP")])
        data = self.record(t.events)
        self.assertEqual([r["seq"] for r in data["records"]], [2])
        t.now = self.now
        receipt = t.append("AUDIT", data)
        self.assertEqual(self.check(t.events), [dict(seq=n, state="GAP") for n in (1, 4)])
        chained = dict(data["records"][0], seq=4, reused_audit_seq=receipt, reused_subject_seq=2)
        del chained["paper_buy_seq"], chained["paper_sync_seq"]
        self.reject(dict(data, records=[chained]), t.events)

    def test_memory_observes_the_recording_cutoff_not_the_old_sync_time(self):
        previous = frame(self.market, events=self.events)
        self.t.now = self.now
        self.t.append("AUDIT", self.record())
        self.assertEqual(frame(self.market, events=self.events), previous)
        next_close = report(candles(263)[63:])
        signal, price = frame(next_close, events=self.events)["inputs"]["memory"]
        self.assertEqual(signal["outcome"]["sync_seq"], 5)
        self.assertEqual((price["kind"], price["seq"], price["subject_seq"], price["created_ms"]),
                         ("AUDIT", 6, 1, self.now))
        self.assertEqual((price["open"], price["close"]), (self.t.bars[56]["open"], self.t.bars[61]["close"]))
        self.assertFalse({"fees", "net", "rows", "outcome", "paper_buy_seq", "paper_sync_seq"} & price.keys())

    def test_disagreement_including_publication_bar_blocks_recovery(self):
        self.assertEqual(self.check(market=dict(self.market, observations={})), [dict(seq=1, state="GAP")])
        self.assertEqual(self.check(history=lambda *_: None), [dict(seq=1, state="GAP")])
        seen = []
        def reconcile(close, bars):
            seen.extend(bars)
            return bars[-7] != self.t.bars[55]
        self.assertEqual(self.check(history=lambda *_: None, reconcile=reconcile), [dict(seq=1, state="CONFLICT")])
        self.assertEqual(seen, self.t.bars[:62])
        chart = report(candles(256)[56:])
        chart["market"]["bars"][0]["volume"] += 1
        with self.assertRaises(audit.AuditConflict):
            audit.plan(self.events, chart, chart["market"]["close_ms"] + 10_000)
        damaged = deepcopy(self.events)
        damaged[-1]["data"]["settlement_id"] = "bad"
        self.assertEqual(self.check(damaged), [dict(seq=1, state="CONFLICT")])
        self.reject(self.record(), damaged)

    def test_price_path_and_exact_provenance_are_bound_to_receipt(self):
        data = self.record()
        entry, = data["records"]
        for change in (dict(paper_buy_seq=2.), dict(paper_sync_seq=True), dict(paper_sync_seq=3),
                       dict(paper_buy_seq=3), dict(paper_sync_seq=6), dict(bridged=1),
                       dict(witness_seq=3), dict(reused_audit_seq=5, reused_subject_seq=1)):
            with self.subTest(change=change):
                self.reject(dict(data, records=[dict(entry, **change)]))
        for keys in (["paper_buy_seq"], ["paper_sync_seq"], ["paper_buy_seq", "paper_sync_seq"]):
            row = {k: v for k, v in entry.items() if k not in keys}
            self.reject(dict(data, records=[row]))
        for index in (0, 3, 6):
            altered, journal = deepcopy(data), deepcopy(self.events)
            altered["records"][0]["bars"][index]["volume"] += 1
            self.reject(altered)
            # Even a coordinated change that leaves fills and direction intact
            # must not validate against an older price-path digest.
            journal[2 if index < 2 else 4]["data"]["bars"][index if index < 2 else index-2]["volume"] += 1
            self.reject(altered, journal)


class ScheduledPaperPriceTests(ScheduleFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        bars = candles(262)
        shift = self.close - bars[54]["timestamp_ms"] - I
        for bar in bars:
            bar["timestamp_ms"] += shift
        for n, action in enumerate(("convene", "submit", "paper_buy", "paper_sync")):
            self.source.data = report(bars[:62 if n == 3 else 55])
            self.now = self.source.data["market"]["close_ms"] + 10_000
            body = dict(owner=self.owner, action=action, request_id=f"{n+1:032x}", expected=n)
            if n < 2:
                body.update(close_ms=self.close, agent="ALL", source="BYBIT")
            if n == 2:
                body.update(submission=2, mode="MARKET")
            self.scheduler.handle(self.cookie, body)
        self.source.data = report(bars[62:])
        self.close = self.source.data["market"]["close_ms"]
        self.now = self.close + LAG_MS - 1
        with self.assertRaises(PermissionError):
            self.view()
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.enterContext(self.running())
        self.now = self.save(config=dict(BASE, audit=True))["next_ms"]

    def test_preflight_outside_writer_and_no_settlement_or_new_order(self):
        before = self.view()
        original = trades.paper_windows
        def inspect(events, now):
            # A separate writer must be able to acquire the lock here.
            with self.accounts._writer():
                return original(events, now)
        with patch.object(trades, "paper_windows", side_effect=inspect) as replay:
            self.scheduler.tick()
            self.assertGreaterEqual(replay.call_count, 1)
        after = self.view()
        self.assertEqual(after["paper"], before["paper"])
        self.assertEqual(after["version"], 5)
        self.assertEqual(after["schedule"]["history"][0]["audit_seq"], 5)
        row, = after["audit"]["items"]
        self.assertEqual((row["seq"], row["paper_buy_seq"], row["paper_sync_seq"]), (2, 3, 4))

    def test_changed_receipt_or_head_after_replay_rejected(self):
        job = self.scheduler._claim(self.owner)
        events = self.desk.journal.read(self.cookie, self.owner)
        data = audit.prepare(events, self.source.data, self.now)
        proof = audit.CheckedAudit(events, data, self.now)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            proof.confirm([*events[:-1], dict(events[-1], digest="other")], data, self.now)
        with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
            proof.confirm(events, data, self.close+I)
        data["records"][0]["bars"][0]["volume"] += 1
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            self.scheduler._save(job, ["audit"], "", batch=[("AUDIT", data)], checked=proof,
                                 expected=(len(events), events[-1]["digest"]))
        self.assertEqual(self.desk.journal.read(self.cookie, self.owner), events)

    def test_stop_after_preflight_wins_and_is_preserved_on_retry(self):
        save = self.scheduler._save
        stopped = []
        def before_write(*args, **kwargs):
            if kwargs.get("checked"):
                stopped.append(self.scheduler.handle(self.cookie, dict(
                    action="risk_stop", owner=self.owner, expected=4, request_id="f"*32)))
            save(*args, **kwargs)
        with patch.object(self.scheduler, "_save", side_effect=before_write):
            self.scheduler.tick()
        view = self.view()
        self.assertTrue(stopped[0]["risk"]["halted"])
        self.assertEqual((view["version"], view["audit"]["scored"], view["schedule"]["history"][0]["state"]),
                         (5, 0, "RETRY"))
        self.now += RETRY_MS
        self.scheduler.tick()
        done = self.view()
        self.assertEqual(done["risk"], stopped[0]["risk"])
        self.assertEqual(done["paper"], stopped[0]["paper"])
        self.assertEqual((done["version"], done["audit"]["scored"], done["schedule"]["history"][0]["audit_seq"]),
                         (6, 1, 6))
