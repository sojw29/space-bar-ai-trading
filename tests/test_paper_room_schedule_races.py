"""Pause, revoke and supersede genuine journal writes at controlled worker boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import json
import sqlite3

from agents import analysis_schedule as schedule
from agents import analysis_team_store as journal
from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore
from agents.analysis_schedule_timing import LAG_MS
from agents.analysis_team import calculate, first_round

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class ScheduleRaceTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(schedule, "POLL_SECONDS", 3600))
        self.enterContext(patch("agents.analysis_team_session.first_round",
                                lambda f, compute=calculate, names=None: first_round(f, compute, names)))
        self.data = report(candles(200))
        self.close = self.data["market"]["close_ms"]
        self.now = self.close - 1000
        local = datetime.fromtimestamp(self.close/1000, timezone(timedelta(hours=9)))
        self.config = dict(interval=0, morning=local.strftime("%H:%M"), evening="", weekly="",
                           monthly="", movement_bps=0, positions=False)
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.worker = self.start_worker()
        self.accounts = self.worker.accounts
        user, cookie = self.accounts.handle(dict(action="create"), "", None)
        self.cookie = cookie.split(";")[0]
        self.owner, self.code = user["id"], user["code"]

    def start_worker(self):
        accounts = Accounts(self.folder, "https://example.test", clock=lambda: self.now/1000)
        source = SimpleNamespace(public=True, report=Mock(return_value=self.data))
        worker = schedule.Scheduler(DeskStore(accounts), source)
        self.enterContext(worker.running())
        return worker

    def configure(self, revision=0, enabled=True):
        body = dict(action="schedule", owner=self.owner, expected=revision, enabled=enabled, config=self.config)
        return self.worker.handle(self.cookie, body)["schedule"]

    def ready(self):
        self.now = self.configure()["next_ms"]
        self.assertEqual(self.now, self.close + LAG_MS)

    def view(self, cookie=None):
        return self.worker.view(cookie or self.cookie, self.owner)

    def events(self, cookie=None):
        return self.worker.desk.journal.read(cookie or self.cookie, self.owner)

    def assert_round(self, attempts=1):
        run, = self.view()["history"]
        self.assertEqual((run["close_ms"], run["attempts"], run["state"], run["seq"]),
                         (self.close, attempts, "DONE", 1))
        events = self.events()
        self.assertEqual([event["kind"] for event in events], ["RESEARCH", "REVIEW", "FINISH"])
        self.assertTrue(all(event["data"]["close_ms"] == self.close for event in events))
        self.assertEqual(len(events[0]["data"]["opinions"]), 15)
        self.assertFalse(events[1]["data"]["review"]["orders_enabled"])

    @contextmanager
    def fetching(self):
        """Stop after the journal snapshot. A foreground writer must still make progress."""
        entered, release = Event(), Event()

        def wait_for_foreground():
            entered.set()
            if not release.wait(20):
                raise TimeoutError()
            return self.data

        with ThreadPoolExecutor(max_workers=1) as pool:
            self.worker.research.report.side_effect = wait_for_foreground
            pending = pool.submit(self.worker.tick)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.view()["history"][0]["state"], "RUNNING")
                yield
            finally:
                release.set()
                pending.result(timeout=20)
                self.worker.research.report.side_effect = None

    def test_two_servers_and_reentry_share_one_claim(self):
        other = self.start_worker()
        self.ready()
        with self.fetching():
            self.worker.tick()
            other.tick()
            self.assertEqual(self.worker.research.report.call_count, 1)
            other.research.report.assert_not_called()
            self.assertEqual(self.events(), [])
        other.tick()
        self.assert_round()
        other.research.report.assert_not_called()

    def test_old_worker_cannot_replace_a_new_claim_at_lease_expiry(self):
        other = self.start_worker()
        self.ready()
        with self.fetching():
            self.now += schedule.LEASE_MS-1
            other.tick()
            other.research.report.assert_not_called()
            self.now += 1
            other.tick()
            self.assert_round(attempts=2)
            committed = self.events()
        self.assertEqual(self.events(), committed)
        self.assert_round(attempts=2)

    def test_expiry_after_inserting_history_rolls_back_entire_transaction(self):
        self.ready()
        advance = self.worker._advance

        def expire(*args):
            advance(*args)
            self.now += schedule.LEASE_MS

        with patch.object(self.worker, "_advance", side_effect=expire) as delayed:
            self.worker.tick()
        delayed.assert_called_once()
        self.assertEqual(self.events(), [])
        self.assertEqual(self.view()["history"][0]["state"], "RUNNING")
        self.start_worker().tick()
        self.assert_round(attempts=2)

    def test_pause_and_immediate_reenrollment_do_not_resurrect_old_work(self):
        self.ready()
        with self.fetching():
            self.assertEqual(self.configure(1, False)["status"], "PAUSED")
            with self.assertRaisesRegex(OverflowError, "SCHEDULE_CONFLICT"):
                self.configure(1)
            self.assertEqual(self.configure(2)["revision"], 3)
        self.assertEqual(self.events(), [])
        state = self.view()
        self.assertEqual(state["status"], "ACTIVE")
        self.assertEqual(state["history"][0]["state"], "CANCELLED")

    def login(self):
        _, header = self.accounts.handle(dict(action="login", code=self.code), "", None)
        return header.split(";")[0]

    def check_revoked(self, new_cookie):
        with self.assertRaises(PermissionError):
            self.view()
        state = self.view(new_cookie)
        self.assertEqual(state["status"], "REAUTHORIZE")
        self.assertIsNone(state["next_ms"])
        self.assertEqual(state["history"][0]["state"], "CANCELLED")
        self.assertEqual(self.events(new_cookie), [])

    def test_rotating_cookie_while_reading_market_revokes_claim(self):
        self.ready()
        with self.fetching():
            new_cookie = self.login()
        self.check_revoked(new_cookie)

    def test_logout_while_reading_market_does_not_resume_after_login(self):
        self.ready()
        with self.fetching():
            self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
        self.check_revoked(self.login())

    def test_delete_during_fetch_removes_every_private_row(self):
        self.ready()
        with self.fetching():
            self.accounts.handle(dict(action="delete", account=self.owner), self.cookie, None)
        with self.worker._reader() as db:
            for table in ("accounts", "schedules", "schedule_runs", "team_heads", "team_events"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def stop_entries(self):
        body = dict(action="risk_stop", owner=self.owner, expected=0, request_id="a"*32)
        response = self.worker.handle(self.cookie, body)
        self.assertTrue(response["risk"]["halted"])

    def test_intervening_protective_stop_supersedes_scheduled_review(self):
        self.ready()
        with self.fetching():
            self.stop_entries()
        self.assertEqual([e["kind"] for e in self.events()], ["RISK_STOP"])
        self.assertEqual(self.view()["history"][0]["state"], "RETRY")
        # A cached report dated before the emergency stop cannot represent the new policy.
        self.now += schedule.RETRY_MS
        self.worker.tick()
        self.assertEqual([e["kind"] for e in self.events()], ["RISK_STOP"])
        self.assertEqual(self.view()["history"][0]["state"], "RETRY")
        self.now += schedule.RETRY_MS
        stamp = datetime.fromtimestamp(self.now/1000, timezone.utc).isoformat()
        self.data["asof"] = self.data["observations"]["bybit"]["checked"] = stamp
        self.worker.tick()
        events = self.events()
        self.assertEqual([e["kind"] for e in events], ["RISK_STOP", "RESEARCH", "REVIEW", "FINISH"])
        self.assertEqual(events[2]["data"]["review"]["decision"], "HALTED")
        self.assertEqual(self.view()["history"][0]["seq"], 2)

    def test_conditional_no_trigger_still_requires_original_journal_head(self):
        self.config.update(morning="", positions=True)
        self.ready()
        with self.fetching():
            self.stop_entries()
        run, = self.view()["history"]
        self.assertEqual(run["state"], "RETRY")
        self.assertNotIn("보유 없음", run["message"])
        self.now += schedule.RETRY_MS
        self.worker.tick()
        self.assertEqual(self.view()["history"][0]["state"], "SKIPPED")
        self.assertEqual([e["kind"] for e in self.events()], ["RISK_STOP"])

    def test_error_after_second_insert_leaves_no_prefix_or_private_message(self):
        self.ready()
        store = self.worker.desk.journal
        insert = store._insert
        written = []

        def fail_after_write(db, owner, seq, *rest):
            digest = insert(db, owner, seq, *rest)
            written.append(seq)
            if seq == 2:
                raise sqlite3.OperationalError(f"{self.folder} {self.cookie} {self.code}")
            return digest

        with patch.object(store, "_insert", side_effect=fail_after_write):
            self.worker.tick()
        self.assertEqual(written, [1, 2])
        self.assertEqual(self.events(), [])
        state = self.view()
        self.assertEqual(state["history"][0]["state"], "RETRY")
        for private in (self.owner, self.cookie, self.code, str(self.folder)):
            self.assertNotIn(private, json.dumps(state))
        self.now += schedule.RETRY_MS
        self.worker.tick()
        self.assert_round(attempts=2)

    def test_capacity_at_finish_keeps_protective_reserve_and_pauses(self):
        self.ready()
        # Only two research slots remain above the scheduler's protective reserve.
        with patch.object(journal, "MAX_EVENTS", 18):
            self.worker.tick()
            self.assertEqual(self.events(), [])
            state = self.view()
            self.assertEqual((state["status"], state["revision"]), ("PAUSED", 2))
            self.assertEqual(state["history"][0]["state"], "FAILED")
            self.assertIsNone(state["next_ms"])
            self.stop_entries()
        self.assertEqual([e["kind"] for e in self.events()], ["RISK_STOP"])

    def test_scheduled_batch_rejects_nonresearch_kinds_before_write(self):
        self.ready()
        prepare = schedule.prepare

        def out_of_scope(*args):
            topics, text, batch = prepare(*args)
            batch.append(("PAPER_BUY", {}))
            return topics, text, batch

        with patch.object(schedule, "prepare", side_effect=out_of_scope):
            with patch.object(self.worker.desk.journal, "_insert") as insert:
                self.worker.tick()
                insert.assert_not_called()
        self.assertEqual(self.events(), [])
        self.assertEqual(self.view()["history"][0]["state"], "RETRY")

    def test_clock_rollback_after_report_cannot_backdate_analysis(self):
        self._rollback("before")

    def test_clock_rollback_during_insert_cannot_backdate_analysis(self):
        self._rollback("after")

    def _rollback(self, when):
        self.ready()
        # Both readings remain inside the original lease. The second one is
        # earlier than the evidence cutoff or the already inserted event.
        started = self.now
        self.data["asof"] = datetime.fromtimestamp((started+8000)/1000, timezone.utc).isoformat()
        job = self.worker._claim(self.owner)
        self.now += 10_000
        original = schedule.prepare
        write = self.worker.desk.journal._insert

        def analyze(*args):
            batch = original(*args)
            if when == "before":
                self.now = started+2000
            return batch

        def insert(*args):
            digest = write(*args)
            if when == "after":
                self.now = started+9000
            return digest

        with patch.object(schedule, "prepare", side_effect=analyze), \
                patch.object(self.worker.desk.journal, "_insert", side_effect=insert), \
                self.assertRaisesRegex(ValueError, "SCHEDULE_STALE"):
            self.worker._run(job)
        self.assertEqual(self.events(), [])
