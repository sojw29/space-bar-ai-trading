"""Recover prices across audit batches without transferring results or authority."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_audit as audit
from agents.analysis_committee_archive import archive
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from . import test_paper_room_audit_session as sessions
    from .test_paper_room import candles
    from .test_paper_room_audit_queue import _commit
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_team_controls import report
else:
    import test_paper_room_audit_session as sessions
    from test_paper_room import candles
    from test_paper_room_audit_queue import _commit
    from test_paper_room_audit_score import fixture
    from test_paper_room_team_controls import report


class AuditReuseTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        cls.bars = candles(262)
        cls.direct = report(cls.bars[:62])
        cls.now = cls.direct["market"]["close_ms"] + 10_000
        cls.recent = report(cls.bars[62:])
        cls.later = cls.now + 200*I
        cls.original = list(fixture(cls.bars[:55]).values())
        cls.prices = audit.prepare(cls.original, cls.direct, cls.now)
        cls.events = list(cls.original)
        _commit(cls.events, dict(cls.prices, records=cls.prices["records"][:1]), cls.now)

    def reject(self, events, data):
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(events, data, self.later)
        event = dict(kind="AUDIT", seq=len(events)+1, data=data, created_ms=self.later)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.recorded([*events, event])

    def test_real_batch_limit_restart_and_new_chair_grade(self):
        case = sessions.AuditSessionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        for _ in range(23):
            case.submit()
        case.send("research")
        case.send("review")
        body = dict(case.command("finish"), agent="ALL", source="BYBIT", close_ms=case.data["market"]["close_ms"])
        case.store.handle(case.cookie, body, None)
        case.version += 1
        case.at(62)
        self.assertEqual(case.check(), [dict(seq=s, state="DIRECT") for s in (*range(2, 47, 2), 47)]
                         + [dict(seq=48, state="QUEUED")])
        first = case.send("audit")
        self.assertEqual(first["version"], 50)
        self.assertEqual((first["audit"]["scored"], first["audit_queue"]["remaining"]), (24, 1))
        direct = audit.prepare(case.events(), case.data, int(case.now*1000))["records"][0]
        case.at(260)
        case.restart()
        with self.assertRaises(PermissionError):
            case.store.handle(case.cookie, case.command("audit"), None)
        _, case.cookie = case.accounts.handle(dict(action="login", code=case.code), "", None)
        with self.assertRaises(PermissionError):
            case.store.handle(case.cookie, dict(case.command("audit"), owner="another-owner"), None)
        old = case.view()
        self.assertEqual(old["version"], first["version"])
        self.assertEqual(old["audit"]["items"][0]["status"], "READY")
        self.assertEqual(case.check(), [dict(seq=48, state="REUSED")])
        graded = case.send("audit")
        item = graded["audit"]["items"][0]
        self.assertEqual((item["kind"], item["seq"], item["audit_seq"]), ("REVIEW", 48, 51))
        self.assertEqual(item["rows"], [])
        self.assertEqual((item["reused_subject_seq"], item["reused_audit_seq"]), (2, 50))
        events = case.events()
        result, = events[-1]["data"]["records"]
        self.assertEqual(result["bars"], direct["bars"])
        self.assertNotEqual(result["digest"], direct["digest"])
        self.assertEqual(archive(events, int(case.now*1000))["items"][0]["assessment"]["audit_seq"], 51)
        self.assertEqual((graded["audit"]["scored"], graded["audit"]["pending"]), (25, 0))
        for key in ("events", "paper", "team", "risk"):
            self.assertEqual(graded[key], old[key])
        self.assertFalse(graded["orders_enabled"])
        case.restart()
        self.assertEqual(case.view(), graded)
        self.assertEqual(case.check(), [])
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            case.send("audit")

    def test_only_seven_person_submissions_and_a_changed_publication_boundary(self):
        events = [self.original[0], dict(self.original[0], seq=2)]
        _commit(events, dict(self.prices, records=self.prices["records"][:1]), self.now)
        current = deepcopy(events)
        ready = audit.readiness(events, self.recent, self.later)
        self.assertEqual(ready["items"], [dict(seq=2, state="REUSED")])
        receipt = audit.prepare(events, self.recent, self.later)
        self.assertEqual(events, current)
        _commit(events, receipt, self.later)
        result = audit.recorded(events)[1]
        self.assertEqual((result["kind"], result["seq"], result["reused_subject_seq"]), ("SUBMIT", 2, 1))
        self.assertEqual(len(result["rows"]), 7)
        self.assertEqual(audit.summary(events, self.later)["statistics"]["windows"], 1)
        changed = deepcopy(self.bars[:55])
        changed[-1]["volume"] += 1
        current[1] = dict(fixture(changed)[1], seq=2)
        with self.assertRaises(audit.AuditConflict):
            audit.prepare(current, self.recent, self.later)
        self.reject(current, receipt)

    def test_priority_reconciliation_and_denied_recovery(self):
        events = deepcopy(self.events)
        direct = audit.prepare(events, self.direct, self.now)
        self.assertEqual(direct["records"], self.prices["records"][1:])
        bridge = audit.prepare(events, self.recent, self.later, lambda *_: (self.bars[55:62], 1))
        self.assertEqual(bridge["records"], [dict(e, bridged=7, indirect=1) for e in direct["records"]])
        for market, history in ((dict(self.recent, observations={}), None), (self.recent, lambda *_: None)):
            with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
                audit.prepare(events, market, self.later, history)
        with self.assertRaises(audit.AuditConflict):
            audit.plan(events, self.recent, self.later, lambda *_: None, reconcile=lambda *_: False)
        stage = audit.plan(events, self.recent, self.later, lambda *_: None,
                           reconcile=lambda close, rows: rows == self.bars[:62])
        self.assertEqual(stage.counts(), dict(scored=2, missing=0, conflicts=0, remaining=0))
        staged = stage.receipt["records"]
        staged[0]["bars"][0]["volume"] += 1
        self.assertEqual(events, self.events)
        self.assertNotEqual(staged[0]["bars"], staged[1]["bars"])
        self.reject(events, stage.receipt)

    def test_observer_conflict_blocks_direct_and_reused_prices_before_scoring(self):
        for current in (self.direct, self.recent):
            for check in (dict(status="MATCHED", differences=1), dict(status="MISMATCH"),
                          dict(status="MATCHED", differences=False)):
                market = deepcopy(current)
                market["observations"]["bybit"]["chart_check"] = check
                with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                    audit.readiness(self.events, market, self.later if current is self.recent else self.now)

    def test_digest_links_and_complete_path_are_mandatory(self):
        receipt = audit.prepare(self.events, self.recent, self.later)
        row = receipt["records"][0]
        for extra in (dict(reused_audit_seq=4.0), dict(reused_subject_seq=True), dict(witness_seq=3),
                      dict(reused_subject_seq=2), dict(reused_audit_seq=5), dict(bridged=1), dict(indirect=1),
                      dict(digest=self.prices["records"][1]["digest"])):
            self.reject(self.events, dict(receipt, records=[dict(row, **extra)]))
        for key in ("reused_audit_seq", "reused_subject_seq"):
            self.reject(self.events, dict(receipt, records=[{k:v for k,v in row.items() if k != key}]))
        corrupted = deepcopy(self.events)
        corrupted[-1]["data"]["records"][0]["digest"] = "0"*64
        self.reject(corrupted, receipt)
        # Even a corresponding edit to the skipped candle in both receipts
        # cannot pass the reused-window digest.
        corrupted, changed = deepcopy(self.events), deepcopy(receipt)
        corrupted[-1]["data"]["records"][0]["bars"][0]["volume"] += 1
        changed["records"][0]["bars"][0]["volume"] += 1
        self.reject(corrupted, changed)

    def test_receipt_must_precede_the_market_cutoff_and_source_must_precede_target(self):
        events = deepcopy(self.events)
        original = audit.prepare(events, self.recent, self.later)
        events[-1].update(created_ms=self.later+1,
                          data=dict(events[-1]["data"], close_ms=self.later-10_000, asof_ms=self.later))
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.prepare(events, self.recent, self.later+1)
        events = deepcopy(self.events)
        events[1]["created_ms"] = events[0]["created_ms"]-1
        partial = audit.plan(events, self.recent, self.later)
        self.assertEqual(partial.missing, 1)
        self.assertEqual([e["seq"] for e in partial.receipt["records"]], [3])
        self.reject(events, original)
        # A later graded opinion cannot provide an earlier one's window.
        reverse = list(self.original)
        _commit(reverse, dict(self.prices, records=self.prices["records"][2:]), self.now)
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.prepare(reverse, self.recent, self.later)

    def test_no_reuse_chain_or_witness_as_reuse_root(self):
        events = list(self.events)
        staged = audit.prepare(events, self.recent, self.later)
        _commit(events, dict(staged, records=staged["records"][:1]), self.later)
        last = audit.prepare(events, self.recent, self.later)
        self.assertEqual(last["records"], staged["records"][1:])
        link = dict(last["records"][0], reused_audit_seq=5, reused_subject_seq=2)
        self.reject(events, dict(last, records=[link]))
        witness = dict(fixture(self.bars[:62])[2], seq=4)
        events = [*self.original, witness]
        checked = audit.prepare(events, self.recent, self.later)
        _commit(events, dict(checked, records=checked["records"][:1]), self.later)
        next_batch = audit.prepare(events, self.recent, self.later)
        self.assertEqual(next_batch["records"][0]["witness_seq"], 4)
        self.reject(events, dict(next_batch, records=[dict(link, reused_subject_seq=1)]))
        # When a saved frame and a direct receipt both exist, prefer the frame.
        events = [*self.events, dict(witness, seq=5, created_ms=self.now+1)]
        result = audit.prepare(events, self.recent, self.later)["records"][0]
        self.assertEqual(result["witness_seq"], 5)
        self.assertNotIn("reused_audit_seq", result)
