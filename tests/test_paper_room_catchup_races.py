"""Lease, session and write boundaries for opt-in assessment-only runs."""
import json
import sqlite3
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_audit as audit
from agents import analysis_schedule as schedule
from agents import analysis_team_store as journal
from agents.analysis_schedule_timing import INTERVAL_MS as I, LAG_MS

if __package__:
    from . import test_paper_room_schedule_races as races
    from .test_paper_room_review_memory import _append
else:
    import test_paper_room_schedule_races as races
    from test_paper_room_review_memory import _append


class CatchupRaceTests(TestCase):
    def setUp(self):
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            guard = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(guard.assert_not_called)
        # Compose with the real temporary SQLite fixture without inheriting
        # (and collecting a second copy of) its meeting-specific tests.
        fx = self.fx = races.ScheduleRaceTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        # Align the existing 55-bar paper-entry fixture to the account clock.
        # The pending BUY is deliberately left unsynced across the audit window.
        bars = races.candles(62)
        offset = fx.close - bars[54]["timestamp_ms"] - I
        for bar in bars:
            bar["timestamp_ms"] += offset
        original = races.report(bars[:55])
        fx.now = fx.close + LAG_MS
        for i, action in enumerate(("research", "review", "finish", "convene", "submit", "paper_buy")):
            body = dict(action=action, owner=fx.owner, expected=i, request_id=f"{i+1:032x}")
            if action == "paper_buy":
                body.update(submission=5, mode="MARKET")
            else:
                body.update(agent="ALL", source="BYBIT", close_ms=fx.close)
            fx.worker.desk.handle(fx.cookie, body, lambda: original)
        fx.data = races.report(bars)
        fx.worker.research.report.return_value = fx.data
        fx.close = fx.data["market"]["close_ms"]
        fx.now = fx.close - 1000
        fx.config.update(morning="", audit=True)
        self.assertEqual([k for k, v in fx.config.items() if v], ["audit"])
        self.prefix = fx.events()
        fx.ready()
        self.before = fx.worker.handle(fx.cookie, {"action": "view"})
        self.assertEqual(self.before["paper"]["pending"]["seq"], 6)
        self.assertEqual(self.before["audit"]["pending"], 3)
        fx.worker.research.report.assert_not_called()

    def done(self, attempts, *, actor=None, baseline=None, prefix=None):
        fx = self.fx
        actor = actor or fx.worker
        baseline, prefix = baseline or self.before, prefix or self.prefix
        after = actor.handle(fx.cookie, {"action": "view"})
        run, = after["schedule"]["history"]
        self.assertEqual((run["state"], run["topics"], run["attempts"], run["seq"], run["audit_seq"]),
                         ("DONE", ["audit"], attempts, None, len(prefix)+1))
        events = fx.events()
        self.assertEqual(events[:-1], prefix)
        self.assertEqual((events[-1]["kind"], events[-1]["seq"]), ("AUDIT", run["audit_seq"]))
        self.assertEqual([r["seq"] for r in events[-1]["data"]["records"]], [1, 2, 5])
        self.assertEqual((after["audit"]["scored"], after["audit"]["pending"]), (3, 0))
        self.assertEqual(after["schedule"]["expires_ms"], self.before["schedule"]["expires_ms"])
        self.assertEqual(after["schedule"]["next_ms"], fx.close+I+LAG_MS)
        for key in ("paper", "team", "risk", "active", "events"):
            self.assertEqual(after[key], baseline[key])
        self.assertTrue(after["paper_only"])
        self.assertFalse(after["orders_enabled"] or after["audit"]["used_for_book"])

    def stop(self):
        fx = self.fx
        view = fx.worker.handle(fx.cookie, dict(action="risk_stop", owner=fx.owner,
                                               expected=len(self.prefix), request_id="f"*32))
        self.assertTrue(view["risk"]["halted"])
        self.assertEqual(fx.events()[-1]["kind"], "RISK_STOP")
        return view

    def test_concurrent_servers_reclaim_only_at_lease_expiry_and_ignore_stale_return(self):
        fx = self.fx
        other = fx.start_worker()
        with fx.fetching():
            fx.worker.tick()
            other.tick()
            fx.now += schedule.LEASE_MS-1
            other.tick()
            other.research.report.assert_not_called()
            self.assertEqual(fx.events(), self.prefix)
            fx.now += 1
            other.tick()
            self.done(2, actor=other)
            committed = fx.events()
        restarted = fx.start_worker()
        restarted.tick()
        restarted.research.report.assert_not_called()
        self.assertEqual(fx.events(), committed)
        self.done(2, actor=restarted)

    def test_failed_receipt_and_head_write_rollback_then_single_retry_after_restart(self):
        fx = self.fx
        store = fx.worker.desk.journal
        insert = store._insert

        def interrupted(*args):
            insert(*args)
            raise sqlite3.OperationalError(f"{fx.folder} {fx.code} {fx.cookie}")

        with patch.object(store, "_insert", side_effect=interrupted) as interrupted_write:
            fx.worker.tick()
        interrupted_write.assert_called_once()
        self.assertEqual(fx.events(), self.prefix)
        run, = fx.view()["history"]
        self.assertEqual((run["state"], run["seq"], run.get("audit_seq")), ("RETRY", None, None))
        for secret in (fx.code, fx.owner, fx.cookie, str(fx.folder)):
            self.assertNotIn(secret, json.dumps(run))
        replacement = fx.start_worker()
        fx.now += schedule.RETRY_MS-1
        replacement.tick()
        replacement.research.report.assert_not_called()
        fx.now += 1
        replacement.tick()
        fx.worker.tick()
        self.done(2, actor=replacement)

    def test_pause_then_immediate_reenrollment_cancels_inflight_authority(self):
        fx = self.fx
        with fx.fetching():
            self.assertEqual(fx.configure(1, False)["status"], "PAUSED")
            active = fx.configure(2)
            self.assertEqual(active["next_ms"], fx.close+I+LAG_MS)
        fx.start_worker().tick()
        self.assertEqual(fx.events(), self.prefix)
        state = fx.view()
        self.assertEqual((state["status"], state["revision"]), ("ACTIVE", 3))
        self.assertEqual(state["history"][0]["state"], "CANCELLED")

    def check_revoked(self, fresh):
        fx = self.fx
        with self.assertRaises(PermissionError):
            fx.events()
        status = fx.view(fresh)
        self.assertEqual((status["status"], status["next_ms"]), ("REAUTHORIZE", None))
        self.assertEqual(status["history"][0]["state"], "CANCELLED")
        self.assertEqual(fx.events(fresh), self.prefix)
        self.assertEqual(fx.worker.handle(fresh, {"action": "view"})["paper"], self.before["paper"])

    def test_replaced_login_does_not_grant_ongoing_or_future_audit_access(self):
        fx = self.fx
        with fx.fetching():
            fresh = fx.login()
        fx.now += I
        fx.start_worker().tick()
        self.check_revoked(fresh)

    def test_session_expiry_after_status_write_rolls_back_history_and_audit(self):
        fx = self.fx
        advance = fx.worker._advance

        def expire(*args):
            advance(*args)
            fx.now = self.before["schedule"]["expires_ms"]

        with patch.object(fx.worker, "_advance", side_effect=expire) as late:
            fx.worker.tick()
        late.assert_called_once()
        self.check_revoked(fx.login())

    def test_concurrent_emergency_stop_wins_then_retry_cannot_clear_or_settle_it(self):
        fx = self.fx
        with fx.fetching():
            stopped = self.stop()
            prefix = fx.events()
        self.assertEqual(fx.events(), prefix)
        self.assertEqual(fx.view()["history"][0]["state"], "RETRY")
        fx.now += schedule.RETRY_MS
        stamp = datetime.fromtimestamp(fx.now/1000, timezone.utc).isoformat()
        fx.data["asof"] = fx.data["observations"]["bybit"]["checked"] = stamp
        fx.worker.tick()
        self.done(2, baseline=stopped, prefix=prefix)

    def check_reserve(self):
        fx = self.fx
        fx.worker.tick()
        self.assertEqual(fx.events(), self.prefix)
        state = fx.view()
        self.assertEqual((state["status"], state["revision"], state["next_ms"]), ("PAUSED", 2, None))
        run, = state["history"]
        self.assertEqual((run["state"], run["seq"], run.get("audit_seq")), ("FAILED", None, None))
        self.stop()
        self.assertEqual(fx.events()[:-1], self.prefix)

    def test_audit_may_not_consume_protective_event_slots(self):
        with patch.object(journal, "MAX_EVENTS", len(self.prefix)+16):
            self.check_reserve()

    def test_audit_may_not_consume_protective_byte_reserve(self):
        fx = self.fx
        with fx.worker._reader() as db:
            used, = db.execute("SELECT payload_bytes FROM team_heads WHERE owner=?", (fx.owner,)).fetchone()
        with patch.object(journal, "MAX_TOTAL_BYTES", used+journal.MAX_EVENT_BYTES):
            self.check_reserve()

    def test_commit_between_desk_and_schedule_reads_refreshes_the_same_view(self):
        fx = self.fx
        read = fx.worker.desk.handle

        def race(*args):
            result = read(*args)
            fx.worker.tick()
            return result

        with patch.object(fx.worker.desk, "handle", side_effect=race):
            result = fx.worker.handle(fx.cookie, {"action": "view"})
        self.assertEqual(result["schedule"]["history"][0]["audit_seq"], result["version"])
        self.assertEqual(result["audit"]["scored"], 3)
        self.done(1)

    def test_grading_grant_never_accepts_new_committee_or_protective_commands(self):
        fx = self.fx
        store = fx.worker.desk.journal
        expected = len(self.prefix), self.prefix[-1]["digest"]
        with fx.accounts._writer() as (db, _), patch.object(store, "_insert") as insert:
            window, token = store._authorize(db, fx.cookie, fx.owner)
            for kinds in (("RESEARCH", "REVIEW", "FINISH"), ("RISK_RESUME",), ("PAPER_SYNC",),
                          ("AUDIT", "PAPER_CANCEL"), ("AUDIT", "AUDIT")):
                with self.subTest(kinds=kinds), self.assertRaisesRegex(ValueError, "SCHEDULE_SCOPE"):
                    store._append_scheduled(db, fx.owner, window, token, expected,
                                            fx.close, [(kind, {}) for kind in kinds], audit_only=True)
            insert.assert_not_called()
        self.assertEqual(fx.events(), self.prefix)

    def append_batch(self, batch, prefix, *, only):
        fx = self.fx
        store = fx.worker.desk.journal
        with fx.accounts._writer() as (db, _):
            window, token = store._authorize(db, fx.cookie, fx.owner)
            store._append_scheduled(db, fx.owner, window, token, (len(prefix), prefix[-1]["digest"]),
                                    fx.close, batch, audit_only=only)

    def test_commit_rechecks_target_ids_duplicates_and_price_digest_before_insertion(self):
        fx = self.fx
        receipt = audit.prepare(self.prefix, fx.data, fx.now)
        row = receipt["records"][0]
        variants = [
            [dict(row, seq=True)], [dict(row, seq=1.0)], [dict(row, seq=6)],  # pending paper order
            [dict(row, seq=7)], [row, row], list(reversed(receipt["records"])),
            [dict(row, digest="0"*64)], [dict(row, bars=row["bars"][:-1])],
        ]
        with patch.object(fx.worker.desk.journal, "_insert") as insert:
            for i, records in enumerate(variants):
                with self.subTest(index=i), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                    self.append_batch([("AUDIT", dict(receipt, records=records))], self.prefix, only=True)
            with self.assertRaisesRegex(ValueError, "^SCHEDULE_SCOPE$"):
                self.append_batch([("AUDIT", receipt)], self.prefix, only=False)
            insert.assert_not_called()
        self.assertEqual(fx.events(), self.prefix)
        fx.worker.tick()
        self.done(1)
        committed = fx.events()
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            self.append_batch([("AUDIT", receipt)], committed, only=True)
        self.assertEqual(fx.events(), committed)

    def test_mixed_batch_cannot_score_its_own_committee_and_leaves_no_prefix(self):
        fx = self.fx
        receipt = audit.prepare(self.prefix, fx.data, fx.now)
        events = list(self.prefix)
        _append(events, fx.data, "research", "review", "finish")
        future = events[len(self.prefix):]
        batch = [(e["kind"], e["data"]) for e in future]
        record = dict(receipt["records"][0], seq=future[0]["seq"])
        batch.append(("AUDIT", dict(receipt, records=[record])))
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            self.append_batch(batch, self.prefix, only=False)
        self.assertEqual(fx.events(), self.prefix)
        self.assertEqual(fx.worker.handle(fx.cookie, {"action": "view"})["paper"], self.before["paper"])


if __name__ == "__main__":
    import unittest
    unittest.main()
