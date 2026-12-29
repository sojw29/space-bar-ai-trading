"""Team journal tests using only local, temporary sandbox accounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL
from agents import analysis_team_store as journal


class TeamStoreTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = 1700000000.125
        self.accounts = Accounts(Path(temp.name), "https://preview.example", clock=lambda: self.now)
        first, self.cookie = self.accounts.handle({"action": "create"}, "", None)
        self.owner, self.code = first["id"], first["code"]
        self.store = journal.TeamStore(self.accounts)

    def append(self, expected=0, **kwargs):
        params = dict(request_id=f"{expected:032x}", kind="MEETING_OPEN",
                      data={"asset": "BTC", "inputs": [1.5, None, True, "발표"]})
        params.update(kwargs)
        return self.store.append(self.cookie, self.owner, expected=expected, **params)

    def read(self):
        return self.store.read(self.cookie, self.owner)

    def query(self, sql):
        with closing(sqlite3.connect(self.accounts.path)) as db, db:
            return db.execute(sql).fetchall()

    def test_upgrade_and_restart_preserve_account_and_history(self):
        self.assertEqual(self.read(), [])
        plan = dict(action="approve_test", account=self.owner, version=0)
        before, _ = self.accounts.handle(plan, self.cookie, None)
        first = self.append()
        self.assertEqual(set(first), {"seq", "kind", "data", "request_id", "created_ms", "digest"})
        self.assertEqual(first["seq"], 1)
        self.assertEqual(first["created_ms"], 1700000000125)
        self.assertRegex(first["digest"], r"^[0-9a-f]{64}$")
        self.now += 0.5
        second = self.append(1, kind="VOTE")
        self.assertEqual(second["created_ms"], 1700000000625)
        self.assertEqual(second["seq"], 2)
        accounts = Accounts(self.accounts.path.parent, self.accounts.origin, clock=self.accounts.clock)
        restored = journal.TeamStore(accounts).read(self.cookie, self.owner)
        self.assertEqual(restored, [first, second])
        for value in (self.owner, self.code, self.cookie.split(";")[0],
                      self.accounts.session(self.cookie), str(self.accounts.path)):
            self.assertNotIn(value, json.dumps(restored))
        after, _ = accounts.handle({"action": "view"}, self.cookie, None)
        for key in ("archive_revision", "premium", "receipts"):
            self.assertEqual(after[key], before[key])

    def test_account_isolation_session_rotation_and_deletion(self):
        event = self.append()
        other, token = self.accounts.handle({"action": "create"}, "", None)
        self.assertEqual(self.store.read(token, other["id"]), [])
        other_event = self.store.append(token, other["id"], expected=0, request_id=event["request_id"],
                                        kind=event["kind"], data=event["data"])
        self.assertNotEqual(event["digest"], other_event["digest"])
        for invalid in (None, "", "bad", token):
            with self.assertRaises(PermissionError):
                self.store.read(invalid, self.owner)
            with self.assertRaises(PermissionError):
                self.store.append(invalid, self.owner, expected=0, request_id=event["request_id"],
                                  kind=event["kind"], data=event["data"])
        login = {"action": "login", "code": self.code}
        _, renewed = self.accounts.handle(login, "", None)
        with self.assertRaises(PermissionError):
            self.read()
        self.assertEqual(self.store.read(renewed, self.owner), [event])
        self.accounts.handle(dict(action="delete", account=self.owner), renewed, None)
        for table in ("team_events", "team_heads"):
            self.assertEqual(self.query(f"SELECT owner FROM {table}"), [(other["id"],)])
        self.assertEqual(self.store.read(token, other["id"]), [other_event])

    def test_expiry_does_not_renew_and_account_cleanup_cascades(self):
        event = self.append()
        self.now += SESSION_TTL
        with self.assertRaises(PermissionError):
            self.read()
        with self.assertRaises(PermissionError):
            self.append()
        self.now += ACCOUNT_TTL - SESSION_TTL - 1
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.assertEqual(self.read(), [event])
        self.now += 1
        with self.assertRaises(PermissionError):
            self.read()
        with self.assertRaises(PermissionError):
            self.append(1)
        self.accounts.handle(dict(action="view"), "", None)
        for table in ("team_events", "team_heads"):
            self.assertEqual(self.query(f"SELECT * FROM {table}"), [])

    def test_idempotency_is_canonical_but_type_sensitive(self):
        first = self.append(data={"a": True, "b": 2})
        second = self.append(1)
        self.now += 123
        self.assertEqual(self.append(data={"b": 2, "a": True}), first)
        for change in (dict(data={"a": 1, "b": 2}), dict(data=first["data"], kind="CLOSE"),
                       dict(request_id="f" * 32), dict(expected=3)):
            with self.assertRaises(OverflowError):
                self.append(**change)
        self.assertEqual(self.read(), [first, second])

    def test_concurrent_retries_and_competing_writers(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = [task.result() for task in [pool.submit(self.append) for _ in range(4)]]
            self.assertEqual(first, first[:1] * 4)
            tasks = [pool.submit(self.append, 1, request_id=key * 32) for key in "abcd"]
        winners = [task.result() for task in tasks if not task.exception()]
        self.assertEqual(len(winners), 1)
        self.assertEqual(sum(isinstance(task.exception(), OverflowError) for task in tasks), 3)
        self.assertEqual(self.read(), first[:1] + winners)

    def test_reject_malformed_or_lossy_data(self):
        cycle = {}
        cycle["nested"] = cycle
        for data in (None, [], {1: "value"}, {"x": (1,)}, {"x": ["\ud800"]},
                     {"x": float("nan")}, {"x": [float("inf")]}, cycle):
            with self.assertRaises(ValueError):
                self.append(data=data)
        for change in (dict(kind=""), dict(kind="vote"), dict(kind="VOTE!"),
                       dict(request_id="bad"), dict(request_id="g" * 32),
                       dict(expected=-1), dict(expected=True), dict(expected=0.0)):
            with self.assertRaises(ValueError):
                self.append(**change)
        self.assertEqual(self.read(), [])

    def test_private_context_cannot_be_copied_to_event_evidence(self):
        token = self.cookie.split(";")[0].split("=")[1]
        for value in (self.owner, self.cookie, token, self.accounts.session(self.cookie),
                      str(self.accounts.path)):
            with self.assertRaises(ValueError):
                self.append(data={"notes": [{"error": "contains " + value}]})
        self.assertEqual(self.read(), [])

    def test_capacity_counts_utf8_bytes_and_preserves_replay(self):
        with patch.object(journal, "MAX_EVENT_BYTES", 11), patch.object(journal, "MAX_TOTAL_BYTES", 21):
            with self.assertRaises(OverflowError):
                self.append(data={"x": "한글"})
            first = self.append(data={"x": "한"})
            with self.assertRaises(OverflowError):
                self.append(1, data=first["data"])
            second = self.append(1, data={"x": "ab"})
            self.assertEqual(self.append(data=first["data"]), first)
        with patch.object(journal, "MAX_EVENTS", 2):
            with self.assertRaises(OverflowError):
                self.append(2)
            self.assertEqual(self.read(), [first, second])

    def test_emergency_reserve_and_clearance_expiry_inside_commit(self):
        with patch.object(journal, "MAX_EVENTS", 1), patch.object(journal, "MAX_TOTAL_BYTES", 2):
            first = self.append(data={})
            for kind, data in (("RESEARCH", {}), ("RISK_RESUME", {}), ("RISK_STOP", {"extra": 1})):
                with self.assertRaisesRegex(OverflowError, "TEAM_CAPACITY"):
                    self.append(1, kind=kind, data=data)
            stop = self.append(1, kind="RISK_STOP", data={})
            self.assertEqual(self.append(1, kind="RISK_STOP", data={}), stop)
            with self.assertRaisesRegex(OverflowError, "TEAM_CAPACITY"):
                self.append(2, kind="RISK_STOP", data={})
            self.assertEqual(self.read(), [first, stop])
        now = int(self.now*1000)
        close = now - now % journal.INTERVAL_MS
        self.now = (close + journal.INTERVAL_MS) / 1000
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.append(2, kind="RISK_RESUME", data=dict(close_ms=close, asof_ms=now))
        self.assertEqual(self.read(), [first, stop])

    def test_tamper_head_loss_and_valid_prefix_truncation_fail_closed(self):
        first, second = self.append(), self.append(1)
        for sql in ("UPDATE team_events SET data='{}' WHERE seq=1",
                    "UPDATE team_events SET data='NaN' WHERE seq=1",
                    "UPDATE team_events SET digest='bad' WHERE seq=2",
                    "UPDATE team_events SET kind='OTHER' WHERE seq=1",
                    "UPDATE team_events SET created_ms=1 WHERE seq=1",
                    "DELETE FROM team_events WHERE seq=1",
                    "DELETE FROM team_events WHERE seq=2",
                    "DELETE FROM team_events",
                    "UPDATE team_heads SET payload_bytes=0",
                    "DELETE FROM team_heads"):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(":memory:")) as backup:
                    with closing(sqlite3.connect(self.accounts.path)) as db:
                        db.backup(backup)
                        self.query(sql)
                        with self.assertRaises(sqlite3.DatabaseError):
                            self.read()
                        with self.assertRaises(sqlite3.DatabaseError):
                            self.append()
                        backup.backup(db)
        self.assertEqual(self.read(), [first, second])

    def test_clock_rollback_blocks_read_and_write_without_reordering(self):
        self.now += 30
        first = self.append()
        self.now -= 0.125
        with self.assertRaises(sqlite3.DatabaseError):
            self.read()
        with self.assertRaises(sqlite3.DatabaseError):
            self.append(1)
        self.now += 0.125
        second = self.append(1)
        self.assertEqual(self.read(), [first, second])

    def test_failed_head_write_rolls_back_event(self):
        self.query("""CREATE TRIGGER fail_head BEFORE INSERT ON team_heads
                      BEGIN SELECT RAISE(ABORT,'failure'); END""")
        with self.assertRaises(sqlite3.Error):
            self.append()
        self.assertEqual(self.read(), [])

    def test_missing_file_is_not_recreated(self):
        self.accounts.path.unlink()
        with self.assertRaises(sqlite3.Error):
            self.read()
        with self.assertRaises(sqlite3.Error):
            self.append()
        self.assertFalse(self.accounts.path.exists())
