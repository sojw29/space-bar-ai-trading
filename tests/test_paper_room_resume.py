from datetime import timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents.paper_room_audit import audit
from agents.paper_room_observer import encode,observe,main,writer_lock
from agents.paper_room_resume import resume
if __package__:
    from .test_paper_room_observer import NOW,market,rss
    from .test_paper_room_news_health import partial
else:
    from test_paper_room_observer import NOW,market,rss
    from test_paper_room_news_health import partial


@unittest.skipUnless(os.name=="posix","requires advisory Unix file locks")
class ResumeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.book=Path(temp.name)/"book.sqlite"
        self.log=Path(temp.name)/"polls.jsonl"
        self.now=NOW
        self.waits=[]
        first=observe(self.book,provider="bybit",market_fetch=lambda _:market(),
                      news_fetch=rss,clock=lambda:self.now)
        self.initial=(encode(first)+"\n").encode()
        self.log.write_bytes(self.initial)

    def sleep(self,seconds):
        self.waits.append(seconds)
        self.now+=timedelta(seconds=seconds)

    def poll(self,path,provider,clock):
        index=int((self.now-NOW).total_seconds()//300)
        return observe(path,provider=provider,market_fetch=lambda _:market(index),
                       news_fetch=partial,clock=clock)

    def run_session(self,**kwargs):
        args=dict(provider="bybit",polls=1,collect=self.poll,clock=lambda:self.now,sleep=self.sleep)
        return resume(self.book,self.log,**{**args,**kwargs})

    def test_restarts_append_at_next_boundary_with_no_double_execution(self):
        for i in range(2):
            self.assertEqual(self.run_session()["prior_attempts"],i+1)
        self.assertEqual(self.waits,[305,300])
        self.assertTrue(self.log.read_bytes().startswith(self.initial))
        report=audit(self.book,poll_log=self.log,with_monitor=True)
        self.assertEqual(report["observations"],3)
        self.assertEqual(report["backfilled"],0)
        self.assertEqual(report["poll_health"]["duplicates"],0)
        self.assertEqual(report["poll_health"]["latest_news_status"]["theblock"],"OK")
        self.assertEqual(len(report["monitor"]["executions"]),1)

    def test_downtime_is_backfill_and_does_not_fabricate_receipts(self):
        self.now+=timedelta(minutes=16)
        status=self.run_session()
        self.assertEqual(self.waits,[])
        self.assertEqual(status["appended"],1)
        report=audit(self.book,poll_log=self.log)
        self.assertEqual(report["backfilled"],2)
        self.assertEqual(report["poll_health"]["uninterrupted_bars"],1)

    def test_bounded_retry_preserves_the_failed_attempt(self):
        def fail_once(*args,**kwargs):
            if len(self.waits)==1:
                raise TimeoutError()
            return self.poll(*args,**kwargs)
        status=self.run_session(collect=fail_once,polls=2,retry_once=True)
        self.assertEqual((status["appended"],status["failures"]),(3,1))
        self.assertEqual(self.waits,[305,10,290])
        health=audit(self.book,poll_log=self.log)["poll_health"]
        self.assertEqual(health["last_failure_code"],"NETWORK_TIMEOUT")
        self.assertEqual(health["uninterrupted_bars"],2)

    def test_busy_book_or_log_fails_before_fetch(self):
        import fcntl
        for path in (self.book,self.log):
            with path.open("rb") as busy:
                fcntl.flock(busy,fcntl.LOCK_EX)
                with self.assertRaisesRegex(ValueError,"SESSION_WRITER_BUSY"):
                    self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertEqual(self.waits,[])

    def test_regular_observer_cli_respects_a_running_resume(self):
        args=["observer",str(self.book),"--provider","bybit","--public"]
        with writer_lock(self.book,os.O_RDONLY),patch("sys.argv",args):
            with patch("agents.paper_room_observer.monitor",side_effect=AssertionError()):
                with self.assertRaisesRegex(ValueError,"SESSION_WRITER_BUSY"):
                    main()

    def test_regular_observer_keeps_its_lock_between_polls(self):
        args=["observer",str(self.book),"--provider","bybit","--public"]
        def check(*args,**kwargs):
            with self.assertRaisesRegex(ValueError,"SESSION_WRITER_BUSY"):
                self.run_session()
            yield {"error":"NETWORK_TIMEOUT"}
            with self.assertRaisesRegex(ValueError,"SESSION_WRITER_BUSY"):
                self.run_session()
        with patch("sys.argv",args),patch("agents.paper_room_observer.monitor",check),patch("builtins.print"):
            self.assertEqual(main(),1)
        self.assertEqual(self.run_session()["observations"],2)

    def test_unexpected_append_preserves_evidence_and_aborts(self):
        def change(seconds):
            self.sleep(seconds)
            with self.log.open("ab") as f:
                f.write(b"unexpected")
        with self.assertRaisesRegex(RuntimeError,"SESSION_FILE_CHANGED"):
            self.run_session(sleep=change,collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial+b"unexpected")
        self.assertEqual(audit(self.book)["observations"],1)

    def test_torn_last_commit_requires_reconciliation_before_another_fetch(self):
        # Simulate interruption after SQLite commits but before stdout flushes.
        with patch("agents.paper_room_resume.os.write",side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError,"disk full"):
                self.run_session()
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertEqual(audit(self.book)["observations"],2)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial)

    def test_changed_path_during_wait_aborts_before_collect(self):
        def change(seconds):
            self.sleep(seconds)
            self.log.rename(self.log.with_suffix(".old"))
            self.log.write_bytes(self.initial)
        with self.assertRaisesRegex(RuntimeError,"SESSION_FILE_CHANGED"):
            self.run_session(sleep=change,collect=Mock(side_effect=AssertionError()))
        self.assertEqual(audit(self.book,poll_log=self.log)["observations"],1)

    def test_rollback_bad_provider_and_torn_log_leave_inputs_untouched(self):
        original=self.book.read_bytes()
        with self.assertRaisesRegex(ValueError,"CONFIGURATION"):
            self.run_session(provider="okx")
        self.now-=timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.run_session()
        self.log.write_bytes(self.initial+b"{")
        with self.assertRaisesRegex(ValueError,"INCOMPLETE"):
            self.run_session()
        self.assertEqual(self.book.read_bytes(),original)
        self.assertEqual(self.log.read_bytes(),self.initial+b"{")
        self.assertEqual(self.waits,[])

    def test_reject_symlink_collision_and_invalid_counts(self):
        for count in (0,290,True):
            with self.assertRaises(ValueError):
                self.run_session(polls=count)
        self.log.unlink()
        self.log.symlink_to(self.book)
        with self.assertRaisesRegex(ValueError,"COLLISION"):
            self.run_session()
        self.log.unlink()
        other=self.log.with_suffix(".copy")
        other.write_bytes(self.initial)
        self.log.symlink_to(other)
        with self.assertRaisesRegex(ValueError,"UNSAFE_SESSION_PATH"):
            self.run_session()
