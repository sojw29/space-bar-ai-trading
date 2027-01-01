"""Private decision audit lifecycle. Closed synthetic candles, no network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
import unittest
from unittest.mock import patch

from agents import analysis_audit as audit
from agents import analysis_team_store as journal
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import first_round, calculate
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.ohlcv_indicators_v225 import PROVIDERS
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class AuditSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.bars = candles(260)
        self.at(55)
        self.restart()
        user, self.cookie = self.accounts.handle(dict(action="create"), "", None)
        self.owner, self.code, self.version = user["id"], user["code"], 0
        self.enterContext(patch("agents.analysis_team_session.first_round",
                                new=lambda frozen, compute=calculate, names=None: first_round(frozen, compute, names)))

    def restart(self):
        self.accounts = Accounts(self.folder, "https://preview.example", clock=lambda: self.now)
        self.store = DeskStore(self.accounts)

    def at(self, count, size=200):
        self.data = report(deepcopy(self.bars[max(0, count-size):count]))
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()

    def command(self, action):
        body = dict(action=action, owner=self.owner, request_id=f"{self.version+1:032x}", expected=self.version)
        if action in ("convene", "submit", "research", "review", "revise"):
            body.update(source="BYBIT", close_ms=self.data["market"]["close_ms"], agent="ALL")
        return body

    def send(self, action, **fields):
        view = self.store.handle(self.cookie, dict(self.command(action), **fields), lambda: self.data)
        self.version += 1
        self.assertEqual(view["version"], self.version)
        return view

    def view(self):
        return self.store.handle(self.cookie, dict(action="view"), None)

    def submit(self):
        self.send("convene")
        return self.send("submit")

    def events(self):
        return self.store.journal.read(self.cookie, self.owner)

    def check(self, *, blocked=False):
        body = dict(action="audit_check", owner=self.owner, expected=self.version)
        result = self.store.handle(self.cookie, body, lambda: self.data)
        self.assertEqual(result, dict(owner=self.owner, version=self.version, paper_only=True,
                                     orders_enabled=False, audit_check=result["audit_check"]))
        expected = dict(asof_ms=int(self.now*1000), close_ms=self.data["market"]["close_ms"],
                        items=result["audit_check"]["items"])
        if blocked:
            expected["save_blocked"] = "TEAM_CAPACITY"
        self.assertEqual(result["audit_check"], expected)
        return result["audit_check"]["items"]

    def preview(self, items, *, blocked=True, page=None, selected=None):
        body = dict(action="audit_check", owner=self.owner, expected=self.version, preview=True)
        if page is not None:
            body["preview_page"] = page
        response = self.store.handle(self.cookie, body, lambda: self.data)
        expected = dict(asof_ms=int(self.now*1000), close_ms=self.data["market"]["close_ms"], items=items)
        if blocked:
            rows = response["audit_check"]["preview"]
            expected.update(save_blocked="TEAM_CAPACITY", preview=rows)
            if page is not None:
                expected["page"] = dict(number=page, items=selected)
            else:
                selected = items
            eligible = [r["seq"] for r in selected if r["state"] not in ("GAP", "CONFLICT", "QUEUED")]
            self.assertEqual([r["seq"] for r in rows], eligible)
        self.assertEqual(response, dict(owner=self.owner, version=self.version, paper_only=True,
                                        orders_enabled=False, audit_check=expected))
        return expected.get("preview")

    def test_capacity_preview_matches_saved_submission_research_review_and_revision(self):
        self.submit()
        self.send("research")
        self.send("review")
        self.at(56)
        self.send("revise")
        self.send("review")
        self.at(63)
        before, view = self.events(), self.view()
        due = [dict(seq=i, state="DIRECT") for i in range(2, 7)]
        with patch.object(journal, "MAX_EVENTS", 6):
            self.assertEqual(self.check(blocked=True), due)
            preview = self.preview(due)
            self.assertEqual([len(r["rows"]) for r in preview], [7, 15, 0, 15, 0])
            self.assertTrue(any(row["previous"] is not None for row in preview[3]["rows"]))
            for index, item in enumerate(preview):
                start = 56 if index < 3 else 57
                opening, closing = self.bars[start]["open"], self.bars[start+5]["close"]
                self.assertEqual((item["open"], item["close"]), (opening, closing))
                self.assertAlmostEqual(item["change_pct"], 100*(closing/opening-1))
                for row in item["rows"]:
                    self.assertEqual(set(row), {"agent", "status", "direction", "hit", "reference",
                                                "previous", "previous_hit"})
            self.restart()
            self.assertEqual(self.preview(due), preview)
            self.assertEqual(self.events(), before)
            self.assertEqual(self.view(), view)
        self.assertIsNone(self.preview(due, blocked=False))
        saved = self.send("audit")["audit"]["items"]
        keys = ("seq", "open", "close", "change_pct", "rows")
        self.assertEqual(preview, [{key: r[key] for key in keys} for r in reversed(saved)])
        self.assertIsNone(self.preview([], blocked=False))

    def test_check_full_journal_keeps_export_and_emergency_stop_available(self):
        with patch.object(journal, "MAX_EVENTS", 2):
            self.submit()
            self.assertEqual(self.check(), [])  # No matured receipt yet.
            self.at(62)
            before = self.events()
            due = [dict(seq=2, state="DIRECT")]
            self.assertEqual(self.check(blocked=True), due)
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.send("audit")
            self.assertEqual(self.events(), before)
            self.restart()
            self.assertTrue(self.send("risk_stop")["risk"]["halted"])
            self.assertEqual(self.check(blocked=True), due)
            export = dict(action="audit_history", calls=True, owner=self.owner, expected=3)
            doc = self.store.handle(self.cookie, export, None)
            self.assertEqual(doc["calls"][0]["submit_seq"], 2)
            self.assertEqual(doc["audit_history"]["audit"], self.view()["audit"])
            self.assertEqual(doc["audit_history"]["audit"]["scored"], 0)
            self.at(120, size=55)
            self.assertEqual(self.check(), [dict(seq=2, state="GAP")])
            self.assertTrue(self.view()["risk"]["halted"])

    def test_check_exact_utf8_capacity_of_one_batch_excludes_queued_records(self):
        for _ in range(25):
            self.submit()
        self.at(62)
        events = self.events()
        batch = audit.prepare(events, self.data, int(self.now*1000))
        self.assertEqual(len(batch["records"]), 24)
        expected = [dict(seq=i, state="DIRECT" if i < 50 else "QUEUED") for i in range(2, 51, 2)]

        def size(data):
            return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        exact = sum(size(e["data"]) for e in events) + size(batch)
        with patch.object(journal, "MAX_TOTAL_BYTES", exact-1):
            self.assertEqual(self.check(blocked=True), expected)
            preview = self.preview(expected)
            self.assertEqual(len(preview), 24)
            queued, = self.preview(expected, page=1, selected=[dict(seq=50, state="DIRECT")])
            # 50 journal events permit a second page number, but only one subject is queued.
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.preview(expected, page=2, selected=[])
            self.assertEqual(self.preview(expected), preview)
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.send("audit")
            self.assertEqual(self.events(), events)
        with patch.object(journal, "MAX_TOTAL_BYTES", exact):
            self.assertEqual(self.check(), expected)
            self.assertIsNone(self.preview(expected, blocked=False))
            self.assertIsNone(self.preview(expected, page=1, blocked=False))
            self.assertEqual(self.send("audit")["audit"]["scored"], 24)
            self.assertEqual(self.events()[-1]["data"], batch)
            self.assertEqual(self.check(blocked=True), [dict(seq=50, state="DIRECT")])
            tail, = self.preview([dict(seq=50, state="DIRECT")])
            self.assertEqual(tail, queued)
        saved = self.send("audit")["audit"]
        self.assertEqual(saved["scored"], 25)
        self.assertEqual(queued, {k: saved["items"][0][k] for k in ("seq", "open", "close", "change_pct", "rows")})

    def prefix_request(self):
        return dict(action="audit_check", owner=self.owner, expected=self.version,
                    preview=True, offer_prefix=True)

    def prefix_check(self):
        result = self.store.handle(self.cookie, self.prefix_request(), lambda: self.data)
        self.assertEqual(result["version"], self.version)
        return result["audit_check"]

    def receipt_limit(self, events, receipt):
        return sum(journal._encode(e["data"])[1] for e in events) + journal._encode(receipt)[1]

    def test_scheduler_rejects_partial_and_final_offers_even_with_verified_prices(self):
        self.submit()
        self.submit()
        self.send("risk_stop")
        self.at(62)
        store, events, now = self.store.journal, self.events(), int(self.now*1000)
        head = (len(events), events[-1]["digest"])
        batch = audit.prepare(events, self.data, now)
        for final in (False, True):
            receipt = dict(batch, records=batch["records"][:2 if final else 1])
            receipt["prefix"] = audit._prefix_offer(head[1], receipt, final=final)
            for checked in (None, audit.CheckedAudit(events, receipt, now)):
                with self.subTest(final=final, checked=checked is not None), self.accounts._writer() as (db, _):
                    window, session = store._authorize(db, self.cookie, self.owner)
                    with self.assertRaisesRegex(ValueError, "^SCHEDULE_SCOPE$"):
                        store._append_scheduled(db, self.owner, window, session, head, batch["close_ms"],
                                                [("AUDIT", receipt)], audit_only=True, checked=checked)
        self.assertEqual(self.events(), events)

    def assert_final_preflight_rejected(self, *, trim=False):
        # Even an internally constructed offer with a correct token cannot
        # seal an unfinished journal. The individual price records are valid.
        events = self.events()
        now = int(self.now*1000)
        receipt = audit.prepare(events, self.data, now)
        if trim:
            self.assertGreater(len(receipt["records"]), 1)
            receipt["records"].pop()
        audit.verify_pending(events, receipt, now)
        receipt["prefix"] = audit._prefix_offer(events[-1]["digest"], receipt, final=True)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.CheckedAudit(events, receipt, now)
        self.assertEqual(self.events(), events)

    def test_final_audit_saves_all_six_only_after_confirmation_and_seals_the_journal(self):
        with patch.object(journal, "MAX_EVENTS", 12):
            for _ in range(6):
                self.submit()
            self.at(62)
            self.assertNotIn("prefix", self.prefix_check())
            stopped = self.send("risk_stop")
            self.assertTrue(stopped["risk"]["halted"])
            before = self.events()
            due = [dict(seq=n, state="DIRECT") for n in range(2, 13, 2)]
            self.assertEqual(self.check(blocked=True), due)
            preview = self.preview(due)
            check = self.prefix_check()
            offer = check["prefix"]
            self.assertEqual(set(offer), {"count", "token", "final"})
            self.assertIs(offer["final"], True)
            self.assertEqual(offer["count"], 6)
            self.assertRegex(offer["token"], r"^[0-9a-f]{64}\Z")
            self.assertEqual(check["preview"], preview)
            self.assertEqual(check["save_blocked"], "TEAM_CAPACITY")
            self.assert_final_preflight_rejected(trim=True)
            plain = self.command("audit")
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.send("audit")
            self.assertEqual(self.events(), before)
            request = dict(plain, prefix=offer)
            saved = self.send("audit", prefix=offer)
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (6, 0))
            for key in ("risk", "paper", "events", "active", "team", "dialogue"):
                self.assertEqual(saved[key], stopped[key])
            keys = ("seq", "open", "close", "change_pct", "rows")
            self.assertEqual(preview, [{k: row[k] for k in keys} for row in reversed(saved["audit"]["items"])])
            events = self.events()
            self.assertEqual(events[:-1], before)
            self.assertEqual(events[-1]["kind"], "AUDIT")
            self.assertEqual(events[-1]["data"]["prefix"], offer)
            with self.assertRaisesRegex(OverflowError, "^TEAM_VERSION_CONFLICT$"):
                self.store.journal.check_snapshot(self.cookie, self.owner, before, int(self.now*1000))
            self.restart()
            self.assertEqual(self.view(), saved)
            watch = self.store.handle(self.cookie, dict(action="watch", owner=self.owner), None)
            self.assertEqual(watch["version"], len(events))
            self.assertEqual(self.store.handle(self.cookie, request, None), saved)
            with TemporaryDirectory() as tmp:
                copy = Accounts(Path(tmp), "https://preview.example", clock=lambda: self.now)
                with closing(sqlite3.connect(self.accounts.path)) as source, closing(sqlite3.connect(copy.path)) as dest:
                    source.backup(dest)
                    self.assertEqual(dest.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                restored = DeskStore(copy)
                self.assertEqual(restored.journal.read(self.cookie, self.owner), events)
                self.assertEqual(restored.handle(self.cookie, dict(action="view"), None), saved)
            with self.assertRaisesRegex(OverflowError, "^TEAM_REQUEST_CONFLICT$"):
                self.store.handle(self.cookie, plain, None)
            self.assertNotIn("prefix", self.prefix_check())
            # Exercise the storage boundary directly. In particular a spare
            # protective slot cannot be used after this terminal receipt.
            for kind in ("RISK_STOP", "RISK_RESUME", "PAPER_CANCEL", "PAPER_SELL", "PAPER_SYNC",
                         "PAPER_BUY", "RESEARCH", "AUDIT"):
                data = events[-1]["data"] if kind == "AUDIT" else {}
                with self.subTest(kind=kind), self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                    self.store.journal.append(self.cookie, self.owner, expected=self.version,
                                              request_id="f"*32, kind=kind, data=data)
            self.assertEqual(self.events(), events)

    def test_byte_only_overflow_stop_seals_once_and_replays_after_restart(self):
        self.submit()
        self.submit()
        self.at(62)
        # The two-byte latch uses one byte of emergency space. The event
        # count and the paper protection reserve still have ample room.
        size = self.receipt_limit(self.events(), {})
        with patch.object(journal, "MAX_TOTAL_BYTES", size-1):
            self.assertNotIn("prefix", self.prefix_check())
            stopped = self.send("risk_stop")
            before = self.events()
            self.assertLess(len(before)+1, journal.MAX_EVENTS)
            offer = self.prefix_check()["prefix"]
            self.assertEqual((offer["final"], offer["count"]), (True, 2))
            _, can_save = self.store.journal.read_for_audit_check(self.cookie, self.owner)
            batch = audit.prepare(before, self.data, int(self.now*1000))
            self.assertTrue(can_save(dict(batch, prefix=offer)))
            self.assertFalse(can_save(batch))
            forged = audit._prefix_offer("another head", batch, final=True)
            self.assertFalse(can_save(dict(batch, prefix=forged)))
            self.assertFalse(can_save(dict(batch, prefix=dict(offer, count=1))))
            self.assert_final_preflight_rejected(trim=True)
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.send("audit")
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.send("audit", prefix=dict(offer, final=1))
            for invalid in (dict(offer, count=1), dict(token=offer["token"], count=1)):
                with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                    self.send("audit", prefix=invalid)
            self.assertEqual(self.events(), before)
            request = dict(self.command("audit"), prefix=offer)
            saved = self.send("audit", prefix=offer)
            self.assertIs(saved["audit_sealed"], True)
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (2, 0))
            for key in ("risk", "paper", "events"):
                self.assertEqual(saved[key], stopped[key])
            self.restart()
            self.assertEqual(self.view(), saved)
            self.assertEqual(self.store.handle(self.cookie, request, None), saved)
            self.assertEqual(self.store.journal.watch(self.cookie, self.owner)["version"], self.version)
            events = self.events()
            self.assertEqual(events[:-1], before)
            for kind in ("RISK_STOP", "RISK_RESUME", "PAPER_SELL", "PAPER_CANCEL", "PAPER_SYNC", "AUDIT"):
                with self.subTest(kind=kind), self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                    self.store.journal.append(self.cookie, self.owner, expected=self.version,
                                              request_id="f"*32, kind=kind, data={})
            self.assertEqual(self.events(), events)
            # A syntactically valid protective row with a matching head and
            # digest after the seal must fail even on a lightweight poll.
            last = events[-1]
            with self.accounts._writer() as (db, _):
                self.store.journal._insert(db, self.owner, self.version+1, last["digest"], "e"*32,
                                           "PAPER_SYNC", last["created_ms"], "{}", self.receipt_limit(events, {}))
            for read in (self.events, lambda: self.store.journal.watch(self.cookie, self.owner)):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "^TEAM_HISTORY_INVALID$"):
                    read()

    def test_final_receipt_cannot_create_its_own_byte_overflow(self):
        self.submit()
        self.at(62)
        self.send("risk_stop")
        events = self.events()
        stamp = int(self.now*1000)
        receipt = audit.prepare(events, self.data, stamp)
        receipt["prefix"] = audit._prefix_offer(events[-1]["digest"], receipt, final=True)
        checked = audit.CheckedAudit(events, receipt, stamp)
        # Even a correctly confirmed and preflighted final assessment may
        # not use the extra slot if the stop fits exactly in normal space.
        used = sum(journal._encode(e["data"])[1] for e in events)
        with patch.object(journal, "MAX_TOTAL_BYTES", used):
            self.assertNotIn("prefix", self.prefix_check())
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.store.journal.append(self.cookie, self.owner, expected=self.version,
                                          request_id="f"*32, kind="AUDIT", data=receipt, check=checked)
            self.assertEqual(self.events(), events)
            raw, size = journal._encode(receipt)
            with self.accounts._writer() as (db, _):
                self.store.journal._insert(db, self.owner, self.version+1, events[-1]["digest"], "f"*32,
                                           "AUDIT", stamp, raw, used+size)
            for read in (self.events, lambda: self.store.journal.watch(self.cookie, self.owner)):
                with self.assertRaisesRegex(sqlite3.DatabaseError, "^TEAM_HISTORY_INVALID$"):
                    read()

    def test_ordinary_audit_at_exact_byte_limit_does_not_seal_the_book(self):
        self.submit()
        self.at(62)
        before = self.events()
        batch = audit.prepare(before, self.data, int(self.now*1000))
        with patch.object(journal, "MAX_TOTAL_BYTES", self.receipt_limit(before, batch)):
            self.assertNotIn("audit_sealed", self.send("audit"))
            self.assertTrue(self.send("risk_stop")["risk"]["halted"])
            self.assertEqual(self.store.journal.watch(self.cookie, self.owner)["version"], self.version)
            self.assertNotIn("prefix", self.prefix_check())

    def test_byte_only_overflow_during_settlement_then_stop_and_final_audit(self):
        self.submit()
        self.send("paper_buy", submission=2, mode="MARKET")
        self.at(57)
        self.send("paper_sync")
        self.send("paper_sell")
        used = sum(journal._encode(e["data"])[1] for e in self.events())
        with patch.object(journal, "MAX_TOTAL_BYTES", used):
            self.at(59)
            closed = self.send("paper_sync")
            self.assertEqual(closed["paper"]["quantity"], 0)
            self.assertIsNone(closed["paper"]["pending"])
            self.at(62)
            self.assertNotIn("prefix", self.prefix_check())
            stopped = self.send("risk_stop")
            offer = self.prefix_check()["prefix"]
            self.assertIs(offer["final"], True)
            saved = self.send("audit", prefix=offer)
            self.assertEqual(saved["paper"], stopped["paper"])
            self.assertEqual(saved["risk"], stopped["risk"])
            self.assertEqual(saved["audit"]["scored"], 1)
            self.assertIs(saved["audit_sealed"], True)
            self.assertEqual(self.store.journal.watch(self.cookie, self.owner)["version"], self.version)

    def test_byte_overflow_preserves_protective_exit_and_requires_a_flat_book(self):
        self.submit()
        self.send("paper_buy", submission=2, mode="MARKET")
        self.at(57)
        self.send("paper_sync")
        used = sum(journal._encode(e["data"])[1] for e in self.events())
        with patch.object(journal, "MAX_TOTAL_BYTES", used):
            stopped = self.send("risk_stop")
            self.assertGreater(stopped["paper"]["quantity"], 0)
            self.at(62)
            self.assertNotIn("prefix", self.prefix_check())
            self.assert_final_preflight_rejected()
            self.send("paper_sync")
            self.send("paper_sell")
            self.at(64)
            self.assertEqual(self.send("paper_sync")["paper"]["quantity"], 0)
            self.assertNotIn("prefix", self.prefix_check())  # Last record is no longer the stop.

    def test_final_offer_binds_owner_head_complete_batch_prices_and_close(self):
        other, cookie = self.accounts.handle(dict(action="create"), "", None)
        with patch.object(journal, "MAX_EVENTS", 4):
            # Two otherwise identical prefixes must still produce different offers.
            for action in ("convene", "submit", "convene", "submit", "risk_stop"):
                self.store.handle(cookie, dict(self.command(action), owner=other["id"]), lambda: self.data)
                self.send(action)
            self.at(62)
            before = self.events()
            offer = self.prefix_check()["prefix"]
            accept = dict(self.command("audit"), prefix=offer)
            other_check = dict(self.prefix_request(), owner=other["id"])
            other_offer = self.store.handle(cookie, other_check, lambda: self.data)["audit_check"]["prefix"]
            self.assertNotEqual(other_offer["token"], offer["token"])
            with self.assertRaises(PermissionError):
                self.store.handle(cookie, accept, None)
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(cookie, dict(accept, owner=other["id"]), lambda: self.data)
            forged = ("1" if offer["token"][0] == "0" else "0") + offer["token"][1:]
            for invalid in (dict(offer, count=1), dict(offer, token=forged)):
                with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                    self.send("audit", prefix=invalid)
            for invalid in (dict(offer, final=False), dict(offer, final=1), dict(offer, count=25)):
                with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                    self.send("audit", prefix=invalid)
            changed = deepcopy(self.data)
            changed["market"]["bars"][-1]["volume"] += 1
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: changed)
            self.at(63)
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
            fresh = self.prefix_check()["prefix"]
            self.assertNotEqual(fresh["token"], offer["token"])

            def revoke():
                self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
                return self.data

            with self.assertRaises(PermissionError):
                self.store.handle(self.cookie, dict(accept, prefix=fresh), revoke)
            _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
            self.assertEqual(self.events(), before)

    def test_final_audit_needs_all_mature_windows_and_an_overflow_stop(self):
        self.submit()
        self.at(56)
        self.submit()
        self.send("risk_stop")
        with patch.object(journal, "MAX_EVENTS", 4):
            self.at(62)
            early = self.prefix_check()
            self.assertEqual([r["seq"] for r in early["preview"]], [2])
            self.assertNotIn("prefix", early)
            self.assert_final_preflight_rejected()
            self.at(63)
            self.assertIs(self.prefix_check()["prefix"]["final"], True)
            with patch.object(journal, "MAX_EVENTS", 5):
                self.assertNotIn("prefix", self.prefix_check())
            self.at(120, size=55)
            self.assertNotIn("prefix", self.prefix_check())

    def test_final_audit_never_seals_an_unsettled_order_or_open_position(self):
        self.submit()
        self.send("paper_buy", submission=2, mode="MARKET")
        self.at(62)
        with patch.object(journal, "MAX_EVENTS", 3):
            stopped = self.send("risk_stop")
            self.assertEqual(stopped["paper"]["pending"]["status"], "SETTLE_FIRST")
            self.assertNotIn("prefix", self.prefix_check())
            self.assert_final_preflight_rejected()
            # A stop must leave settlement of the earlier, already due fill available.
            self.assertTrue(self.send("paper_sync")["paper"]["history"])

    def test_final_audit_cannot_absorb_protective_exit_capacity(self):
        self.submit()
        self.send("paper_buy", submission=2, mode="MARKET")
        self.at(57)
        self.send("paper_sync")
        with patch.object(journal, "MAX_EVENTS", 4):
            stopped = self.send("risk_stop")
            self.assertGreater(stopped["paper"]["quantity"], 0)
            self.assertIsNone(stopped["paper"]["pending"])
            self.at(62)
            self.assertNotIn("prefix", self.prefix_check())
            self.assert_final_preflight_rejected()
            self.send("paper_sync")
            self.send("paper_sell")
            self.at(64)
            self.assertEqual(self.send("paper_sync")["paper"]["quantity"], 0)
            self.assertNotIn("prefix", self.prefix_check())  # Last action was a sync.

    def test_final_offer_includes_the_entire_24_subject_batch(self):
        for _ in range(24):
            self.submit()
        with patch.object(journal, "MAX_EVENTS", self.version):
            self.send("risk_stop")
            self.at(62)
            offer = self.prefix_check()["prefix"]
            self.assertIs(offer["final"], True)
            self.assertEqual(offer["count"], 24)
            saved = self.send("audit", prefix=offer)
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (24, 0))
            self.assertTrue(saved["risk"]["halted"])

    def test_final_audit_after_all_sixteen_protective_syncs_and_emergency_stop(self):
        self.submit()
        self.send("paper_buy", submission=2, mode="MARKET")
        self.at(57)
        self.send("paper_sync")
        self.send("paper_sell")
        limit = self.version
        # A thin book keeps the exit partially filled through repeated sell
        # expiries. Its last eligible candle has enough volume to close it.
        for bar in self.bars[57:72]:
            bar["volume"] = 1.
        with patch.object(journal, "MAX_EVENTS", limit):
            for count in range(58, 74):
                self.at(count)
                paper = self.send("paper_sync")["paper"]
                if count < 73:
                    self.assertGreater(paper["quantity"], 0)
            self.assertEqual(self.version, limit+16)
            self.assertEqual(paper["quantity"], 0)
            self.assertIsNone(paper["pending"])
            stopped = self.send("risk_stop")
            self.assertEqual(stopped["version"], limit+17)
            offer = self.prefix_check()["prefix"]
            self.assertIs(offer["final"], True)
            saved = self.send("audit", prefix=offer)
            self.assertEqual(saved["version"], limit+18)
            self.assertEqual(saved["paper"], stopped["paper"])
            self.assertEqual(saved["risk"], stopped["risk"])
            self.restart()
            self.assertEqual(self.view(), saved)
            watch = self.store.handle(self.cookie, dict(action="watch", owner=self.owner), None)
            self.assertEqual(watch["version"], limit+18)

    def test_final_offer_cannot_strand_a_queued_25th_subject(self):
        for _ in range(25):
            self.submit()
        with patch.object(journal, "MAX_EVENTS", self.version):
            self.send("risk_stop")
            self.at(62)
            check = self.prefix_check()
            self.assertEqual(len(check["preview"]), 24)
            self.assertEqual(check["items"][-1], dict(seq=50, state="QUEUED"))
            self.assertNotIn("prefix", check)
            self.assert_final_preflight_rejected()

    def final_check(self, **extra):
        body = dict(action="audit_check", owner=self.owner, expected=self.version,
                    preview=True, offer_final=True)
        return self.store.handle(self.cookie, dict(body, **extra), lambda: self.data)["audit_check"]

    def test_explicit_final_review_replays_all_pages_and_only_once(self):
        # More than two pages and more than the thirty-item summary.
        for _ in range(49):
            self.submit()
        with patch.object(journal, "MAX_EVENTS", self.version):
            stopped = self.send("risk_stop")
            self.at(62)
            before = self.events()
            check = self.final_check()
            self.assertEqual(set(check), {"items", "preview", "close_ms", "asof_ms", "save_blocked", "prefix"})
            self.assertEqual(check["save_blocked"], "TEAM_CAPACITY")
            self.assertEqual(check["items"], [dict(seq=n, state="DIRECT") for n in range(2, 99, 2)])
            offer = check["prefix"]
            self.assertEqual(offer, dict(count=49, final=True, all=True, token=offer["token"]))
            self.assertEqual(self.events(), before)
            request = dict(self.command("audit"), prefix=offer)
            saved = self.send("audit", prefix=offer)
            self.assertNotIn("audit_queue", saved)
            self.assertIs(saved["audit_sealed"], True)
            self.assertEqual(len(saved["audit"]["items"]), 30)
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (49, 0))
            self.assertIs(saved["risk"]["halted"], True)
            self.assertIs(saved["orders_enabled"], False)
            for key in ("paper", "risk", "events", "active", "team"):
                self.assertEqual(saved[key], stopped[key])
            self.restart()
            self.assertEqual(self.view(), saved)
            self.assertEqual(self.store.handle(self.cookie, request, None), saved)
            with self.assertRaisesRegex(OverflowError, "^TEAM_REQUEST_CONFLICT$"):
                self.store.handle(self.cookie, dict(request, prefix=dict(offer, count=48)), None)
            events = self.events()
            self.assertEqual(events[:-1], before)
            body = dict(action="audit_history", owner=self.owner, expected=self.version, calls=True)
            history = self.store.handle(self.cookie, body, None)["audit_history"]["audit"]["items"]
            self.assertEqual(len(history), 49)
            self.assertEqual(check["preview"], [{key: r[key] for key in ("seq", "open", "close", "change_pct", "rows")}
                                                for r in reversed(history)])
            self.assertTrue(all(r["audit_seq"] == self.version for r in history))
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                audit.recorded(events + [dict(kind="RISK_STOP", seq=self.version+1, data={})])
            # Recomputing a token over the first two pages must not make
            # a missing last subject admissible on preflight or recovery.
            data = events[-1]["data"]
            data["records"].pop()
            data["prefix"] = audit._prefix_offer(before[-1]["digest"], data, final=True)
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                audit.recorded(events)
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                audit.CheckedAudit(before, data, int(self.now*1000))

    def test_final_review_refuses_incomplete_or_changed_evidence_and_invalid_requests(self):
        for args in (dict(offer_final=1), dict(offer_final=False), dict(preview=False),
                     dict(offer_prefix=True), dict(preview_page=1), dict(records=[])):
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.final_check(**args)
        for _ in range(25):
            self.submit()
        self.at(56)
        self.submit()
        with self.assertRaisesRegex(ValueError, "^AUDIT_FINAL_UNAVAILABLE$"):
            self.final_check()
        self.send("risk_stop")
        self.at(63)
        # A routine stop without pre-existing overflow is insufficient.
        with self.assertRaisesRegex(ValueError, "^AUDIT_FINAL_UNAVAILABLE$"):
            self.final_check()
        with patch.object(journal, "MAX_EVENTS", self.version-1):
            before = self.events()
            self.at(62)
            with self.assertRaisesRegex(ValueError, "^AUDIT_FINAL_UNAVAILABLE$"):
                self.final_check()  # 25 ready, one still pending
            self.at(120, size=55)
            with self.assertRaisesRegex(ValueError, "^AUDIT_FINAL_UNAVAILABLE$"):
                self.final_check()  # missing history
            self.at(63)
            offer = self.final_check()["prefix"]
            self.assertEqual(offer["count"], 26)
            for wrong in (dict(all=1), dict(all=False), dict(final=1), dict(count=24), dict(count=1001),
                          dict(count=True), dict(count=26.0), dict(extra=1)):
                with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                    self.send("audit", prefix=dict(offer, **wrong))
            for wrong in (dict(count=25), dict(token="0"*64)):
                with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                    self.send("audit", prefix=dict(offer, **wrong))
            self.data["market"]["bars"][-1]["volume"] += 1  # affects only the last score
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.send("audit", prefix=offer)
            self.at(64)
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.send("audit", prefix=offer)
            self.assertEqual(self.events(), before)

    def test_final_review_enforces_byte_ceiling_and_ordinary_batch_limit(self):
        for _ in range(25):
            self.submit()
        used = self.receipt_limit(self.events(), {})
        with patch.object(journal, "MAX_TOTAL_BYTES", used-1):
            self.send("risk_stop")
            self.at(62)
            events, fits = self.store.journal.read_for_audit_check(self.cookie, self.owner)
            now = int(self.now*1000)
            offer = self.final_check()["prefix"]
            data = audit.plan(events, self.data, now, prefix=offer, can_save=fits).receipt
            size = journal._encode(data)[1]
            for marker in ({}, {"prefix": dict(count=25, final=True, token=offer["token"])}):
                with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                    audit.verify_pending(events, {**{k: v for k, v in data.items() if k != "prefix"}, **marker}, now)
            with patch.object(journal, "MAX_EVENT_BYTES", size-1):
                with self.assertRaisesRegex(ValueError, "^AUDIT_FINAL_UNAVAILABLE$"):
                    self.final_check()
                with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                    self.send("audit", prefix=offer)
                self.assertEqual(self.events(), events)
            with patch.object(journal, "MAX_EVENT_BYTES", size):
                self.assertEqual(self.send("audit", prefix=offer)["audit"]["scored"], 25)

    def test_prefix_persists_only_the_first_fitting_scores_and_replays_after_restart(self):
        for _ in range(25):
            self.submit()
        self.at(62)
        before = self.events()
        batch = audit.prepare(before, self.data, int(self.now*1000))
        request = self.command("audit")
        limit = self.receipt_limit(before, batch) - 1
        with patch.object(journal, "MAX_TOTAL_BYTES", limit):
            # A partial write is an explicit first-page option. The original
            # preview, plain audit and all of the pending subjects stay intact.
            check = self.prefix_check()
            prefix = check.pop("prefix")
            self.assertEqual(set(prefix), {"count", "token"})
            self.assertEqual(prefix["count"], 23)
            self.assertRegex(prefix["token"], r"^[0-9a-f]{64}\Z")
            self.assertEqual(check["save_blocked"], "TEAM_CAPACITY")
            self.assertEqual(check["preview"], self.preview(check["items"]))
            self.assertEqual(len(check["preview"]), 24)
            self.assertEqual(check["items"][-1], dict(seq=50, state="QUEUED"))
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, dict(self.prefix_request(), preview_page=1), None)
            with self.assertRaisesRegex(OverflowError, "^TEAM_CAPACITY$"):
                self.send("audit")
            self.assertEqual(self.events(), before)

            accept = dict(request, prefix=prefix)
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, dict(accept, prefix=dict(prefix, count=22)), lambda: self.data)
            saved = self.store.handle(self.cookie, accept, lambda: self.data)
            self.version += 1
            self.assertEqual(saved["version"], self.version)
            self.assertEqual(saved["audit_queue"], dict(scored=23, remaining=2, missing=0, conflicts=0))
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (23, 2))
            events = self.events()
            self.assertEqual(events[:-1], before)
            self.assertEqual(events[-1]["kind"], "AUDIT")
            expected = dict(batch, records=batch["records"][:23], prefix=prefix)
            self.assertEqual(events[-1]["data"], expected)
            # The remaining scores are individually valid. Omitting just one
            # must nevertheless invalidate the offer on replay.
            truncated = dict(expected, records=expected["records"][:-1])
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                audit.recorded(before + [dict(events[-1], data=truncated)])
            self.restart()
            self.assertEqual(self.view()["audit"], saved["audit"])
            self.assertEqual(self.store.handle(self.cookie, accept, None)["audit"], saved["audit"])
            with self.assertRaisesRegex(OverflowError, "^TEAM_REQUEST_CONFLICT$"):
                self.store.handle(self.cookie, request, None)
            self.assertEqual(self.events(), events)
        # The scheduler can later cite a single price window from this group
        # after the direct chart has rolled off. Check the whole source first.
        later = report(self.bars[-200:])
        stamp = int(datetime.fromisoformat(later["asof"]).timestamp()*1000)
        recovered = audit.prepare(events, later, stamp)
        self.assertEqual([r["reused_audit_seq"] for r in recovered["records"]], [51, 51])
        audit.verify_pending(events, recovered, stamp)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            audit.verify_pending(before + [dict(events[-1], data=truncated)], recovered, stamp)
        self.assertEqual(self.check(), [dict(seq=n, state="DIRECT") for n in (48, 50)])
        plain = self.command("audit")
        self.assertEqual(self.send("audit")["audit"]["scored"], 25)
        with self.assertRaisesRegex(OverflowError, "^TEAM_REQUEST_CONFLICT$"):
            self.store.handle(self.cookie, dict(plain, prefix=prefix), None)

    def test_prefix_pins_prices_close_and_capacity_and_leaves_stop_reserve_available(self):
        self.submit()
        self.submit()
        self.at(62)
        before = self.events()
        batch = audit.prepare(before, self.data, int(self.now*1000))
        full = self.receipt_limit(before, batch)
        with patch.object(journal, "MAX_TOTAL_BYTES", full-1):
            offer = self.prefix_check()["prefix"]
            self.assertEqual(offer["count"], 1)
            accept = dict(self.command("audit"), prefix=offer)
            forged = ("0" if offer["token"][0] != "0" else "1") + offer["token"][1:]
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, dict(accept, prefix=dict(offer, token=forged)), lambda: self.data)
            self.data["market"]["bars"][-1]["volume"] += 1
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
            self.at(63)
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
        self.at(62)
        with patch.object(journal, "MAX_TOTAL_BYTES", full):
            self.assertNotIn("prefix", self.prefix_check())
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
        one = dict(batch, records=batch["records"][:1], prefix=offer)
        # Even the token itself must be included in the byte budget.
        with patch.object(journal, "MAX_TOTAL_BYTES", self.receipt_limit(before, one)):
            self.assertEqual(self.prefix_check()["prefix"], offer)
        with patch.object(journal, "MAX_TOTAL_BYTES", self.receipt_limit(before, one)-1):
            self.assertNotIn("prefix", self.prefix_check())
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
        with patch.object(journal, "MAX_EVENTS", self.version):
            self.assertNotIn("prefix", self.prefix_check())
            with self.assertRaisesRegex(ValueError, "^AUDIT_STALE$"):
                self.store.handle(self.cookie, accept, lambda: self.data)
            self.assertEqual(self.events(), before)
            self.assertTrue(self.send("risk_stop")["risk"]["halted"])
            self.assertEqual(self.view()["audit"]["pending"], 2)

    def test_prefix_rejects_client_selection_and_revoked_session(self):
        self.submit()
        self.submit()
        self.at(62)
        before = self.events()
        req, check = self.command("audit"), self.prefix_request()
        for bad in (None, True, 1, {}, "f"*63, "f"*65, "A"*64, "g"*64, "f"*64+"\n"):
            with self.subTest(prefix=bad), self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, dict(req, prefix=dict(token=bad, count=1)), None)
        for bad in (None, 0, True, 1.0, 24, -1, "2"):
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, dict(req, prefix=dict(token="a"*64, count=bad)), None)
        offer = dict(token="f"*64, count=1)
        for body in (dict(req, prefix=offer, count=1), dict(req, prefix=offer, seq=2),
                     dict(req, prefix=dict(offer, seq=2)), dict(req, prefix="a"*64),
                     dict(check, offer_prefix=1), dict(check, offer_prefix=False),
                     {k: v for k, v in check.items() if k != "preview"}):
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, body, None)
        batch = audit.prepare(before, self.data, int(self.now*1000))
        with patch.object(journal, "MAX_TOTAL_BYTES", self.receipt_limit(before, batch)-1):
            accept = dict(req, prefix=self.prefix_check()["prefix"])

            def revoke():
                self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
                return self.data

            with self.assertRaises(PermissionError):
                self.store.handle(self.cookie, accept, revoke)
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.assertEqual(self.events(), before)

    def test_preview_pages_count_queued_subjects_even_when_a_price_is_unusable(self):
        # Repeat validated submissions as in the batch-limit test. Older prices
        # are available only for the first group. The second group has a gap,
        # the third a disputed candle, and the most recent chart is complete.
        events = []
        for n, count in ((55, 24), (117, 1), (179, 1), (241, 23)):
            self.at(n)
            if n == 179:  # The fixture advanced beyond the original eight-hour session.
                _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
            self.submit()
            sample = self.events()[-1]
            for _ in range(count):
                events.append(dict(sample, seq=len(events)+1))
        self.at(248, size=90)
        self.data["market"]["bars"][170-158]["volume"] += 1
        before = deepcopy(events)

        def history(prior, chart):
            if prior[-1] == self.bars[54]:
                return self.bars[55:158], 0

        def read(**kwargs):
            return audit.readiness(events, self.data, int(self.now*1000), history,
                                   can_save=lambda receipt: False, **kwargs)

        baseline = read()
        self.assertEqual(baseline["items"], [dict(seq=n, state="BRIDGE" if n <= 24 else "QUEUED")
                                             for n in range(1, 50)])
        first = read(preview=True, preview_page=1)
        part = [dict(seq=25, state="GAP"), dict(seq=26, state="CONFLICT")]
        part.extend(dict(seq=n, state="DIRECT") for n in range(27, 49))
        self.assertEqual(first.pop("page"), dict(number=1, items=part))
        self.assertEqual([r["seq"] for r in first.pop("preview")], list(range(27, 49)))
        self.assertEqual(first, baseline)
        last = read(preview=True, preview_page=2)
        self.assertEqual(last.pop("page"), dict(number=2, items=[dict(seq=49, state="DIRECT")]))
        tail, = last.pop("preview")
        self.assertEqual((tail["seq"], tail["open"], tail["close"]),
                         (49, self.bars[242]["open"], self.bars[247]["close"]))
        self.assertEqual(last, baseline)
        self.assertEqual(events, before)

    def test_check_never_writes_and_rechecks_close_and_session(self):
        self.submit()
        self.at(61)
        self.assertEqual(self.check(), [])
        self.at(62)
        before = self.events()
        self.assertEqual(self.check(), [dict(seq=2, state="DIRECT")])
        self.assertEqual(self.events(), before)
        original, now = audit.readiness, self.now

        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            if revoke:
                self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
            else:
                self.now += I/1000
            return result

        with patch.object(audit, "readiness", side_effect=change):
            revoke = False
            with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                self.check()
            self.now = now
            revoke = True
            with self.assertRaises(PermissionError):
                self.check()
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.assertEqual(self.events(), before)
        self.assertEqual(self.check(), [dict(seq=2, state="DIRECT")])

    def test_direct_chart_must_agree_with_local_boundary_before_its_first_bar(self):
        self.submit()
        self.send("research")
        self.send("review")
        self.at(255)
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        app = Research.__new__(Research)
        app.public, app.lock, app.history, app.training = True, Lock(), {}, {}
        app.clock = lambda: datetime.fromisoformat(self.data["asof"])
        rows = deepcopy(self.bars[:255])
        app.observations = {"bybit": dict(checked=self.data["asof"], close_ms=self.data["market"]["close_ms"],
                                         incident=None, _daily_rows=(PROVIDERS["bybit"], rows, {}))}
        self.store = DeskStore(self.accounts, history=app.paper_history, reconcile=app.audit_prices_match)
        rows[54]["volume"] += 1
        before = self.events()
        self.assertEqual(self.check(), [dict(seq=n, state="CONFLICT") for n in (2, 3, 4)])
        with self.assertRaises(audit.AuditConflict):
            self.send("audit")
        self.assertEqual(self.events(), before)
        rows[54] = self.bars[54]
        self.assertEqual(self.check(), [dict(seq=n, state="DIRECT") for n in (2, 3, 4)])
        self.assertEqual(self.send("audit")["audit"]["scored"], 3)
        self.assertEqual(self.check(), [])

    def test_closed_boundary_retry_concurrency_and_restart(self):
        initial = self.submit()
        self.assertNotIn("audit_bars", initial["events"][-1]["data"])
        self.assertEqual(self.events()[-1]["data"]["audit_bars"], self.bars[:55])
        self.assertEqual(initial["audit"]["items"][0]["status"], "PENDING")
        self.at(61)
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            self.send("audit")
        self.at(62)
        self.assertEqual(self.view()["audit"]["items"][0]["status"], "READY")
        body = self.command("audit")
        before = self.view()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.store.handle(self.cookie, body, lambda: self.data), range(2)))
        self.assertEqual(results[0], results[1])
        after = results[0]
        self.assertEqual(after["version"], 3)
        for key in ("paper", "events", "active", "risk", "team", "dialogue"):
            self.assertEqual(after[key], before[key])
        result, = after["audit"]["items"]
        self.assertEqual(result["status"], "SCORED")
        self.assertEqual((result["open"], result["close"]), (self.bars[56]["open"], self.bars[61]["close"]))
        self.assertEqual(len(result["rows"]), 7)
        self.assertFalse(after["audit"]["used_for_book"] or after["audit"]["orders_enabled"])
        self.restart()
        self.assertEqual(self.view(), after)
        self.assertEqual(self.store.handle(self.cookie, body, None), after)
        self.version = 3
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            self.send("audit")

    def test_revision_and_chair_outcomes_only_enter_a_later_frame(self):
        self.send("research")
        self.send("review")
        self.at(56)
        self.send("revise")
        self.send("review")
        self.at(62)
        first = self.send("audit")["audit"]
        self.assertEqual((first["scored"], first["pending"]), (2, 2))
        self.at(63)
        second = self.send("audit")["audit"]
        self.assertEqual([len(e["rows"]) for e in second["items"]], [0, 15, 0, 15])
        self.assertEqual(second["items"][1]["prior_seq"], 1)
        self.assertEqual(second["statistics"]["overlaps"], 1)
        for n, count in [(63, 2), (64, 4)]:
            self.at(n)
            later = self.send("research")["team"]
            row = next(r for r in later["opinions"] if r["agent"] == "MEMORY")
            self.assertEqual(row["metrics"]["audit_count"], count)
            self.assertLess(row["metrics"]["audit_last"]["recorded_ms"], later["close_ms"])

    def test_server_only_price_window_and_commit_time(self):
        self.submit()
        self.at(62)
        for change in (dict(source="CSV"), dict(status="HISTORY"), dict(symbol="ETHUSDT"),
                       dict(orders_enabled=True), dict(paper_only=False), dict(live_trading_approved=True),
                       dict(asof="2099-12-01T00:00:00+00:00"), dict(asof="2026-01-01")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                audit.prepare(self.events(), dict(self.data, **change), int(self.now*1000))
        self.data["observations"]["bybit"]["chart_check"]["status"] = "DIFFERENT"
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            self.send("audit")
        self.at(62)
        self.data["market"]["bars"][0]["volume"] += 1
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            self.send("audit")
        self.at(62)
        saved = self.store.journal.append

        def late(*args, **kwargs):
            self.now += I/1000
            return saved(*args, **kwargs)

        with patch.object(self.store.journal, "append", side_effect=late):
            with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                self.send("audit")
        self.assertEqual(self.view()["version"], 2)

    def test_gap_does_not_starve_recent_signal_and_can_be_recovered(self):
        self.submit()
        self.at(253)
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.submit()
        self.at(260)
        self.assertEqual(self.check(), [dict(seq=2, state="GAP"), dict(seq=4, state="DIRECT")])
        with patch.object(journal, "MAX_EVENTS", 4):
            ready, = self.preview([dict(seq=2, state="GAP"), dict(seq=4, state="DIRECT")])
            self.assertEqual(ready["seq"], 4)
        result = self.send("audit")["audit"]
        self.assertEqual(result["items"][0]["seq"], 4)
        self.assertEqual((result["scored"], result["pending"]), (1, 1))
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            self.send("audit")
        app = Research.__new__(Research)
        app.public, app.lock, app.history = True, Lock(), {}
        app.clock = lambda: datetime.fromisoformat(self.data["asof"])
        view = dict(checked=self.data["asof"], close_ms=self.data["market"]["close_ms"], incident=None)
        app.observations = {"bybit": view}
        view["_daily_rows"] = (PROVIDERS["bybit"], self.bars, {})
        self.store = DeskStore(self.accounts, history=app.paper_history)
        self.assertEqual(self.check(), [dict(seq=2, state="BRIDGE")])
        with patch.object(journal, "MAX_EVENTS", 5):
            recovered, = self.preview([dict(seq=2, state="BRIDGE")])
        old = self.send("audit")["audit"]["items"][1]
        self.assertEqual(recovered, {k: old[k] for k in ("seq", "open", "close", "change_pct", "rows")})
        self.assertEqual((old["seq"], old["bridged"], old["indirect"]), (2, 5, 5))
        self.assertEqual((old["open"], old["close"]), (self.bars[56]["open"], self.bars[61]["close"]))
        self.restart()
        self.assertEqual(self.view()["audit"]["scored"], 2)

    def test_archived_frame_cannot_override_disagreement_in_a_short_local_ledger(self):
        self.submit()
        self.at(62)
        self.send("research")
        self.at(260)
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        app = Research.__new__(Research)
        app.public, app.lock, app.history, app.training = True, Lock(), {}, {}
        app.clock = lambda: datetime.fromisoformat(self.data["asof"])
        # Too short to reach the original submission. A discrepancy before
        # today's 200-bar chart is still sufficient to block the saved frame.
        rows = deepcopy(self.bars[56:])
        rows[0]["volume"] += 1
        view = dict(checked=self.data["asof"], close_ms=self.data["market"]["close_ms"], incident=None,
                    _daily_rows=(PROVIDERS["bybit"], rows, {}))
        app.observations = {"bybit": view}
        self.store = DeskStore(self.accounts, history=app.paper_history, reconcile=app.audit_prices_match)
        # This candle is in BOTH the submission's forward window and the
        # later research's frozen inputs. Neither may be graded yet.
        self.assertEqual(self.check(), [dict(seq=n, state="CONFLICT") for n in (2, 3)])
        with self.assertRaises(audit.AuditConflict) as error:
            self.send("audit")
        self.assertEqual(error.exception.counts, dict(scored=0, missing=0, remaining=0, conflicts=2))
        self.assertEqual(self.view()["audit"]["scored"], 0)
        app.history[rows[0]["timestamp_ms"]] = rows[0]
        rows[0] = self.bars[56]
        with self.assertRaises(audit.AuditConflict):
            self.send("audit")
        app.training, app.history = app.history, {}
        with self.assertRaises(audit.AuditConflict):
            self.send("audit")
        app.training.clear()
        self.assertEqual(self.check(), [dict(seq=2, state="WITNESS"), dict(seq=3, state="DIRECT")])
        before = self.view()
        graded = self.send("audit")
        self.assertEqual(graded["audit"]["items"][-1]["witness_seq"], 3)
        for key in ("events", "paper", "risk", "team", "dialogue"):
            self.assertEqual(graded[key], before[key])
        self.restart()
        self.assertEqual(self.view(), graded)

    def test_changed_prior_conflicts_with_result_outside_current_chart(self):
        self.submit()
        self.at(62)
        self.send("audit")
        self.data["market"]["bars"][-1]["close"] += .03
        self.send("convene")
        with self.assertRaisesRegex(ValueError, "^DESK_PRICE_CONFLICT$"):
            self.send("submit")
        # Recreate a submission already saved by an older server. It must
        # still be refused at audit time after the bar leaves the live chart.
        with patch.object(audit, "conflicts_with_history", return_value=False):
            self.send("submit")
        self.at(117, size=55)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            self.send("audit")
        self.assertEqual(self.view()["audit"]["scored"], 1)

    def test_conflicting_research_input_cannot_lock_an_earlier_assessment(self):
        self.submit()
        self.at(61)
        self.data["market"]["bars"][30]["volume"] += .001
        before = self.events()
        with patch("agents.analysis_team_session.first_round", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "^DESK_PRICE_CONFLICT$"):
                self.send("research")
        self.assertEqual(self.events(), before)
        self.assertTrue(self.send("risk_stop")["risk"]["halted"])
        self.at(62)
        graded = self.send("audit")
        self.assertEqual((graded["audit"]["scored"], graded["audit"]["pending"]), (1, 0))
        self.assertTrue(graded["risk"]["halted"])
        self.restart()
        self.assertEqual(self.view()["audit"], graded["audit"])
        self.assertTrue(self.send("research")["risk"]["halted"])

    def test_corrupt_result_never_unlocks_book_or_hides_protective_stop(self):
        self.submit()
        self.at(62)
        self.send("audit")
        events = self.events()
        for field, value in (("seq", True), ("seq", 3), ("digest", "---"), ("indirect", 1)):
            changed = deepcopy(events)
            changed[-1]["data"]["records"][0][field] = value
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                audit.recorded(changed)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.recorded(events + [dict(events[-1], seq=4)])
        with patch("agents.analysis_audit.identity", return_value="unexpected-algorithm-change"):
            blocked = self.send("risk_stop")
            self.assertTrue(blocked["risk"]["halted"])
            self.assertIsNone(blocked["audit"])
            self.assertEqual(blocked["audit_error"], "AUDIT_MISMATCH")
        self.assertTrue(self.view()["risk"]["halted"])
        self.assertEqual(self.view()["audit"]["scored"], 1)

    def test_batch_limit_duplicates_and_no_selection_by_client(self):
        self.submit()
        sample = self.events()[-1]
        events = [dict(sample, seq=i+1) for i in range(31)]
        self.at(62)
        stamp = int(self.now*1000)
        for count in (24, 7):
            data = audit.prepare(events, self.data, stamp)
            self.assertEqual(len(data["records"]), count)
            events.append(dict(seq=len(events)+1, created_ms=stamp, kind="AUDIT", data=data))
        results = audit.summary(events, stamp)
        self.assertEqual((len(results["items"]), results["scored"], results["pending"]), (30, 31, 0))
        self.assertEqual(results["statistics"]["windows"], 1)
        for agent in results["statistics"]["agents"]:
            self.assertEqual((agent["duplicates"], agent["samples"]+agent["abstained"]), (30, 1))
