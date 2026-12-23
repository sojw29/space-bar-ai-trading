from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from agents.paper_room_audit import audit
from agents.paper_room_checkpoint import SessionPrefix, encode_reference_checkpoint
from agents.paper_room_observer import encode,observe,main,writer_lock
from agents.paper_room_monitor import snapshot
from agents.paper_room_resume import main as resume_main, recover_only, resume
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

    def poll(self,path,provider,clock,stage_poll=None):
        index=int((self.now-NOW).total_seconds()//300)
        return observe(path,provider=provider,market_fetch=lambda _:market(index),
                       news_fetch=partial,clock=clock,stage_poll=stage_poll)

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

    def test_clock_regression_after_validation_stops_before_scheduling(self):
        times=iter([NOW+timedelta(minutes=10),NOW+timedelta(minutes=6)])
        with self.assertRaisesRegex(RuntimeError,"CLOCK_ROLLBACK"):
            self.run_session(clock=lambda:next(times),collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.waits,[])
        self.assertEqual(self.log.read_bytes(),self.initial)

    def test_suspend_during_restart_realigns_without_burst_or_fabricated_receipts(self):
        def suspend(seconds):
            self.waits.append(seconds)
            self.now+=timedelta(seconds=592 if len(self.waits)==1 else seconds)
        result=self.run_session(polls=2,sleep=suspend)
        self.assertEqual(self.waits,[305,13,300])
        self.assertEqual(result["appended"],2)
        report=audit(self.book,poll_log=self.log,with_monitor=True)
        self.assertEqual(report["observations"],3)
        self.assertEqual(report["backfilled"],1)
        self.assertEqual(report["poll_health"]["duplicates"],0)
        self.assertEqual(report["poll_health"]["uninterrupted_bars"],2)
        self.assertEqual(len(report["monitor"]["executions"]),1)

    def test_downtime_is_backfill_and_does_not_fabricate_receipts(self):
        self.now+=timedelta(minutes=16)
        status=self.run_session()
        self.assertEqual(self.waits,[])
        self.assertEqual(status["appended"],1)
        report=audit(self.book,poll_log=self.log)
        self.assertEqual(report["backfilled"],2)
        self.assertEqual(report["poll_health"]["uninterrupted_bars"],1)

    def test_backfill_and_entire_batch_must_fit_before_any_request(self):
        self.now += timedelta(minutes=16)
        before = self.book.read_bytes(),self.log.read_bytes()
        fetch = Mock(wraps=self.poll)
        # Two missed candles, the active one and the next one need four rows.
        for limit in (57,58):
            with patch("agents.paper_room_resume.MAX_BARS",limit):
                with self.assertRaisesRegex(ValueError,"SESSION_CAPACITY_REACHED"):
                    self.run_session(polls=2,collect=fetch)
        fetch.assert_not_called()
        self.assertFalse(self.waits)
        self.assertEqual(before,(self.book.read_bytes(),self.log.read_bytes()))
        with patch("agents.paper_room_resume.MAX_BARS",59):
            self.assertEqual(self.run_session(polls=2)["appended"],2)
        status = audit(self.book,poll_log=self.log)
        self.assertEqual((status["bars"],status["backfilled"]),(59,2))

    def test_failure_consumes_a_slot_but_does_not_move_the_last_observed_close(self):
        self.run_session(collect=Mock(side_effect=TimeoutError()))
        status = snapshot(self.book,poll_log=self.log,clock=self.now.timestamp)
        capacity = status["readiness"]["recovery_capacity"]
        self.assertEqual(capacity["backfill_bars"],1)
        self.assertEqual(capacity["remaining_attempts"],39998)
        self.assertEqual(capacity["poll_slots"],9944)
        self.assertIsNone(capacity["remaining_supervision_rows"])
        with patch("agents.paper_room_resume.MAX_BARS",56):
            with self.assertRaisesRegex(ValueError,"SESSION_CAPACITY_REACHED"):
                self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.waits,[305])

    def test_suspend_after_audit_cannot_spend_the_next_poll_reservation(self):
        def suspend(seconds):
            self.sleep(seconds+300)
        with patch("agents.paper_room_resume.MAX_BARS",57):
            with self.assertRaisesRegex(RuntimeError,"SESSION_CAPACITY_REACHED"):
                self.run_session(polls=2,sleep=suspend,collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial)

    def test_sleep_late_mid_batch_keeps_only_completed_attempts(self):
        def suspend(seconds):
            self.sleep(seconds+(300 if self.waits else 0))
        fetch = Mock(wraps=self.poll)
        with patch("agents.paper_room_resume.MAX_BARS",57):
            with self.assertRaisesRegex(RuntimeError,"SESSION_CAPACITY_REACHED"):
                self.run_session(polls=2,sleep=suspend,collect=fetch)
        self.assertEqual(fetch.call_count,1)
        status = audit(self.book,poll_log=self.log)
        self.assertEqual((status["bars"],status["poll_health"]["attempts"]),(56,2))
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_same_slot_retry_fits_last_candle_but_requires_two_log_rows(self):
        with self.log.open("ab") as stream:
            for _ in range(222):
                stream.write((encode(dict(error="NETWORK_TIMEOUT",poll_utc=NOW.isoformat(),
                                          orders_enabled=False,strategy_approved=False))+"\n").encode())
        from agents.paper_room_storage import recovery_capacity
        status = audit(self.book,poll_log=self.log)
        capacity = recovery_capacity(status,NOW,limit=56)
        self.assertEqual((capacity["poll_slots"],capacity["retry_slots"]),(1,0))
        with patch("agents.paper_room_resume.MAX_BARS",56):
            with self.assertRaisesRegex(ValueError,"SESSION_CAPACITY_REACHED"):
                self.run_session(retry_once=True,collect=Mock(side_effect=AssertionError()))
            self.assertEqual(self.run_session()["failures"],0)

    def test_late_dispatch_after_reservation_cannot_write_a_later_candle(self):
        before = self.book.read_bytes(),self.log.read_bytes()
        fetch = Mock(return_value=market(2))
        def late(path,**kw):
            self.now += timedelta(seconds=285)
            return observe(path,market_fetch=fetch,news_fetch=rss,**kw)
        with self.assertRaisesRegex(RuntimeError,"MISSED_POLL_SLOT"):
            self.run_session(collect=late)
        fetch.assert_not_called()
        self.assertEqual((self.book.read_bytes(),self.log.read_bytes()),before)
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_delayed_retry_cannot_take_a_second_reserved_candle(self):
        attempts = []
        def collect(path,**kw):
            attempts.append(self.now)
            if len(attempts)==1:
                raise TimeoutError()
            if len(attempts)==2:
                self.now += timedelta(seconds=275)
            return self.poll(path,**kw)
        with patch("agents.paper_room_resume.MAX_BARS",57):
            result = self.run_session(polls=2,retry_once=True,collect=collect)
        self.assertEqual((result["appended"],result["failures"]),(2,1))
        self.assertEqual(self.waits,[305,10,15])
        report = audit(self.book,poll_log=self.log)
        self.assertEqual((report["bars"],report["backfilled"]),(57,1))
        self.assertEqual(report["poll_health"]["failure_runs"]["later_slot"],1)
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_bounded_retry_preserves_the_failed_attempt(self):
        def fail_once(*args,**kwargs):
            if len(self.waits)==1:
                raise TimeoutError()
            return self.poll(*args,**kwargs)
        with patch("agents.paper_room_resume.MAX_BARS",57):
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
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError,"disk full"):
                self.run_session()
        self.assertEqual(self.log.read_bytes(),self.initial)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            audit(self.book,poll_log=self.log)
        with self.assertRaisesRegex(RuntimeError,"REQUIRES_RESUME"):
            self.poll(self.book,"bybit",lambda:self.now)
        status=self.run_session()
        self.assertGreater(status["restored_bytes"],0)
        self.assertEqual(status["observations"],3)
        self.assertEqual(status["prior_attempts"],2)
        self.assertEqual(audit(self.book,poll_log=self.log)["risk_checks"]["buys"],1)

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

    def test_short_write_restarts_from_the_exact_byte_and_preserves_original_prefix(self):
        write=os.write
        def short(fd,data):
            return write(fd,data[:87])
        with patch("agents.paper_room_outbox.os.write",side_effect=short):
            with self.assertRaisesRegex(OSError,"INCOMPLETE_POLL_WRITE"):
                self.run_session()
        damaged=self.log.read_bytes()
        self.assertEqual(len(damaged),len(self.initial)+87)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            audit(self.book,poll_log=self.log)
        resumed=self.run_session()
        complete=self.log.read_bytes()
        self.assertTrue(complete.startswith(damaged))
        self.assertEqual(len(complete.splitlines()),3)
        self.assertEqual(resumed["restored_bytes"],len(complete.splitlines(keepends=True)[1])-87)
        self.assertEqual(resumed["observations"],3)
        self.assertEqual(audit(self.book,poll_log=self.log)["poll_health"]["duplicates"],0)

    def test_interruption_after_log_sync_never_duplicates_the_line(self):
        with patch("agents.paper_room_resume.acknowledge",side_effect=OSError("shutdown")):
            with self.assertRaises(OSError):
                self.run_session()
        prior=self.log.read_bytes()
        self.assertEqual(len(prior.splitlines()),2)
        self.assertEqual(audit(self.book,poll_log=self.log)["observations"],2)
        resumed=self.run_session()
        self.assertEqual(resumed["restored_bytes"],0)
        self.assertEqual(resumed["prior_attempts"],2)
        self.assertTrue(self.log.read_bytes().startswith(prior))
        self.assertEqual(len(self.log.read_bytes().splitlines()),3)

    def test_repaired_outbox_restores_remaining_http_wait_before_collection(self):
        exc = HTTPError("private",503,"private",{"Retry-After":"720","X-Other":"private"},None)
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session(collect=Mock(side_effect=exc),retry_once=True)
        self.now += timedelta(seconds=320)
        result = self.run_session()
        self.assertGreater(result["restored_bytes"],0)
        self.assertEqual(self.waits,[305,400])
        self.assertEqual(self.now,NOW.replace(minute=17,second=15))
        self.assertNotIn(b"private",self.log.read_bytes())
        report = audit(self.book,poll_log=self.log)
        self.assertEqual(report["backfilled"],2)
        self.assertEqual(report["poll_health"]["failure_runs"]["latest"]["elapsed_ms"],720000)

    def test_unbounded_limit_survives_restart_and_keeps_book_readable(self):
        exc = HTTPError("private",429,"private",{"Retry-After":"9"*20},None)
        self.run_session(collect=Mock(side_effect=exc))
        raw = self.log.read_bytes()
        self.assertIsNone(json.loads(raw.splitlines()[-1])["retry_after_seconds"])
        self.now += timedelta(minutes=6)
        with self.assertRaisesRegex(RuntimeError,"POLL_RETRY_DEFERRED"):
            self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.waits,[305])
        self.assertEqual(self.log.read_bytes(),raw)
        report = snapshot(self.book,poll_log=self.log,clock=self.now.timestamp)
        self.assertTrue(report["readiness"]["recovery_capacity"]["retry_deferred"])

    def test_incomplete_failure_receipt_cannot_masquerade_as_a_healthy_book(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_session(collect=Mock(side_effect=TimeoutError("private")))
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            audit(self.book,poll_log=self.log)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            audit(self.book)
        self.assertGreater(self.run_session()["restored_bytes"],0)
        health=audit(self.book,poll_log=self.log)["poll_health"]
        self.assertEqual(health["failures"],1)
        self.assertEqual(health["last_failure_code"],"NETWORK_TIMEOUT")
        self.assertEqual(health["uninterrupted_bars"],1)
        self.assertNotIn(b"private",self.log.read_bytes())

    def test_incorrect_venue_or_changed_prefix_or_tail_refuses_repair(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError()):
            with self.assertRaises(OSError):
                self.run_session()
        with self.assertRaisesRegex(ValueError,"CONFIGURATION"):
            self.run_session(provider="okx")
        self.assertEqual(self.log.read_bytes(),self.initial)
        for altered in (b" "+self.initial[1:],self.initial+b"corrupt",self.initial[:-1]):
            self.log.write_bytes(altered)
            with self.assertRaisesRegex(ValueError,"PENDING_LOG_"):
                self.run_session(collect=Mock(side_effect=AssertionError()))
            self.assertEqual(self.log.read_bytes(),altered)
        self.log.write_bytes(self.initial)
        self.assertGreater(self.run_session()["restored_bytes"],0)

    def test_legacy_missing_insertion_without_pending_record_is_not_recreated(self):
        self.now+=timedelta(minutes=5)
        self.poll(self.book,"bybit",lambda:self.now)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_POLL_LEDGER"):
            self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial)

    def test_failed_stage_aborts_the_observation_transaction(self):
        with patch("agents.paper_room_resume.stage",side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError,"unavailable"):
                self.run_session()
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertEqual(audit(self.book,poll_log=self.log)["observations"],1)

    def test_rollback_before_recovery_keeps_both_files_unchanged(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError()):
            with self.assertRaises(OSError):
                self.run_session()
        original=self.book.read_bytes()
        self.now-=timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.run_session()
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertEqual(self.book.read_bytes(),original)

    def test_mismatched_collector_result_is_never_appended(self):
        def changed(*args,**kwargs):
            item=self.poll(*args,**kwargs)
            item["inserted"]=False
            return item
        with self.assertRaisesRegex(RuntimeError,"PENDING_POLL_MISMATCH"):
            self.run_session(collect=changed)
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertGreater(self.run_session()["restored_bytes"],0)

    def recover(self,provider="bybit"):
        return recover_only(self.book,self.log,provider=provider,clock=lambda:self.now)

    def checkpoint(self):
        prefix = SessionPrefix({})
        audit(self.book,poll_log=self.log,prefix=prefix)
        return encode_reference_checkpoint(prefix.checkpoint())

    def test_rollback_of_consistent_pair_rejected_before_fetch_or_repair(self):
        original = self.book.read_bytes()
        old = self.checkpoint()
        status = self.run_session(observer_checkpoint=old,emit_checkpoint=True)
        new = status["observer_checkpoint"]
        self.assertEqual(new,self.checkpoint())
        self.assertNotEqual(old,new)
        self.assertEqual(audit(self.book,poll_log=self.log)["risk_checks"]["buys"],1)
        self.book.write_bytes(original)
        self.log.write_bytes(self.initial)
        self.assertEqual(self.checkpoint(),old)
        self.waits.clear()
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            self.run_session(observer_checkpoint=new,collect=Mock(side_effect=AssertionError()))
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            recover_only(self.book,self.log,provider="bybit",observer_checkpoint=new)
        self.assertEqual(self.waits,[])
        self.assertEqual((self.book.read_bytes(),self.log.read_bytes()),(original,self.initial))

    def test_pin_includes_failed_attempt_even_without_another_observation(self):
        old = self.checkpoint()
        failure = self.run_session(observer_checkpoint=old,emit_checkpoint=True,
                                   collect=Mock(side_effect=TimeoutError()))
        current = failure["observer_checkpoint"]
        self.assertEqual(current,self.checkpoint())
        self.assertEqual(old.split(".")[:3],current.split(".")[:3])
        self.assertEqual(failure["failures"],1)
        full = self.log.read_bytes()
        self.log.write_bytes(self.initial)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            self.run_session(observer_checkpoint=current)
        self.log.write_bytes(full.replace(b"NETWORK_TIMEOUT",b"CONNECTION_FAILED"))
        self.assertEqual(audit(self.book,poll_log=self.log)["poll_health"]["failures"],1)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
            self.run_session(observer_checkpoint=current)
        self.log.write_bytes(full)
        self.assertNotIn("observer_checkpoint",self.run_session(observer_checkpoint=current))

    def test_checkpoint_checked_before_repair_and_before_acknowledgement(self):
        old = self.checkpoint()
        with patch("agents.paper_room_resume.acknowledge",side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                self.run_session(observer_checkpoint=old)
        complete = self.log.read_bytes()
        expected = self.checkpoint()
        staged = self.book.read_bytes()
        for size in (len(complete),len(self.initial)+11):
            self.log.write_bytes(complete[:size])
            for field in (2,4):
                parts = expected.split(".")
                parts[field] = "0"*64
                wrong = ".".join(parts)
                with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
                    recover_only(self.book,self.log,provider="bybit",observer_checkpoint=wrong)
                with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
                    self.run_session(observer_checkpoint=wrong,collect=Mock(side_effect=AssertionError()))
                self.assertEqual(self.book.read_bytes(),staged)
                self.assertEqual(self.log.read_bytes(),complete[:size])
        result = recover_only(self.book,self.log,provider="bybit",observer_checkpoint=expected,emit_checkpoint=True)
        self.assertEqual(result["recovery"],"RESTORED")
        self.assertEqual(result["observer_checkpoint"],expected)
        self.assertEqual(self.log.read_bytes(),complete)
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_silent_short_append_preserves_pending_row_and_original_buy(self):
        old = self.checkpoint()
        with patch("agents.paper_room_resume.append_synced",side_effect=lambda fd,data:os.write(fd,data[:19])):
            with self.assertRaisesRegex(RuntimeError,"PENDING_LOG_CONFLICT"):
                self.run_session(observer_checkpoint=old)
        partial = self.log.read_bytes()
        self.assertEqual(len(partial),len(self.initial)+19)
        result = recover_only(self.book,self.log,provider="bybit",observer_checkpoint=old,emit_checkpoint=True)
        self.assertEqual(result["recovery"],"RESTORED")
        self.assertEqual(result["observer_checkpoint"],self.checkpoint())
        self.assertTrue(self.log.read_bytes().startswith(partial))
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")
        self.run_session(observer_checkpoint=result["observer_checkpoint"])
        report = audit(self.book,poll_log=self.log)
        self.assertEqual(report["risk_checks"]["buys"],1)
        self.assertEqual(report["poll_health"]["duplicates"],0)

    def test_resume_cli_opt_in_checkpoint_is_interoperable_and_scoped(self):
        import io
        base = ["resume",str(self.book),str(self.log),"--provider","bybit","--recover-only"]
        pin = self.checkpoint()
        with patch("sys.argv",base+["--emit-observer-checkpoint"]),patch("builtins.print") as output:
            self.assertEqual(resume_main(),0)
            self.assertEqual(json.loads(output.call_args.args[0])["observer_checkpoint"],pin)
        with patch("sys.argv",base+["--expect-observer-checkpoint",pin]),patch("builtins.print") as output:
            self.assertEqual(resume_main(),0)
            self.assertNotIn("ref1.",output.call_args.args[0])
        for invalid in ("",pin.replace("ref1","sb1"),pin+".extra"):
            with self.assertRaisesRegex(ValueError,"INVALID_REFERENCE_CHECKPOINT"):
                self.run_session(observer_checkpoint=invalid)
        changed = pin.rsplit(".",1)[0]+"."+"0"*64
        with patch("sys.argv",base+["--expect-observer-checkpoint",changed,"--emit-observer-checkpoint"]), \
             patch("sys.stderr",new_callable=io.StringIO) as errors,patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as stop:
                resume_main()
            self.assertEqual(stop.exception.code,1)
            output.assert_not_called()
            self.assertIn("SESSION_HISTORY_CHANGED",errors.getvalue())
            self.assertNotIn("ref1.",errors.getvalue())
        self.assertFalse(self.waits)

    def test_final_verification_rejects_rewritten_bytes_even_with_same_poll_count(self):
        from agents.paper_room_outbox import acknowledge
        def rewrite(book,digest):
            acknowledge(book,digest)
            # Same logical event, different bytes after the read-back.
            raw = self.log.read_bytes()
            self.log.write_bytes(raw[:-1]+b" \n")
        with patch("agents.paper_room_resume.acknowledge",rewrite):
            with self.assertRaisesRegex(RuntimeError,"SESSION_HISTORY_CHANGED"):
                self.run_session(emit_checkpoint=True)
        self.assertEqual(audit(self.book,poll_log=self.log)["poll_health"]["attempts"],2)

    def test_offline_repair_at_capacity_releases_last_commit_without_another_poll(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session()
        # Limit this fixture to the 55 warmup / decision bars plus one.
        with patch("agents.paper_room_resume.MAX_BARS",56), \
             patch("agents.paper_room_resume.monitor",side_effect=AssertionError("unexpected collection")):
            with self.assertRaisesRegex(ValueError,"SESSION_CAPACITY_REACHED"):
                self.run_session()
            self.assertEqual(self.log.read_bytes(),self.initial)
            restored=self.recover()
            self.assertEqual(restored["recovery"],"RESTORED")
            self.assertEqual(restored["restored_bytes"],len(self.log.read_bytes())-len(self.initial))
            self.assertEqual((restored["new_polls"],restored["bars"],restored["observations"]),(0,56,2))
            self.assertEqual(restored["attempts"],2)
            self.assertFalse(restored["orders_enabled"])
            self.assertFalse(restored["strategy_approved"])
            self.assertTrue(restored["paper_only"])
            before=self.book.read_bytes(),self.log.read_bytes()
            again=self.recover()
            self.assertEqual(again["recovery"],"NO_PENDING")
            self.assertIsNone(again["restored_bytes"])
            self.assertEqual(before,(self.book.read_bytes(),self.log.read_bytes()))
            self.assertEqual(self.waits,[305])
            self.assertEqual(audit(self.book,poll_log=self.log)["risk_checks"]["buys"],1)
        self.assertEqual(self.run_session()["prior_attempts"],2)
        self.assertEqual(audit(self.book,poll_log=self.log)["risk_checks"]["buys"],1)

    def test_repair_can_itself_be_interrupted_and_restarted(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session()
        write=os.write
        with patch("agents.paper_room_outbox.os.write",side_effect=lambda fd,data:write(fd,data[:31])):
            with self.assertRaisesRegex(OSError,"INCOMPLETE_POLL_WRITE"):
                self.recover()
        torn=self.log.read_bytes()
        self.assertEqual(len(torn),len(self.initial)+31)
        restored=self.recover()
        final=self.log.read_bytes()
        self.assertTrue(final.startswith(torn))
        self.assertEqual(restored["restored_bytes"],len(final)-len(torn))
        self.assertEqual(len(final.splitlines()),2)
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_copy_substituted_during_preflight_cannot_inherit_a_writer_lock(self):
        def swap(book,log,fd,validate):
            log.rename(log.with_suffix(".old"))
            log.write_bytes(self.initial)
        with patch("agents.paper_room_resume.restore_locked",side_effect=swap):
            with self.assertRaisesRegex(RuntimeError,"SESSION_FILE_CHANGED"):
                self.run_session(collect=Mock(side_effect=AssertionError()))
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.assertEqual(self.waits,[])

    def test_offline_repair_after_sync_only_acknowledges_once(self):
        with patch("agents.paper_room_resume.acknowledge",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session()
        complete=self.log.read_bytes()
        recovered=self.recover()
        self.assertEqual((recovered["recovery"],recovered["restored_bytes"]),("ACKNOWLEDGED",0))
        self.assertEqual(self.log.read_bytes(),complete)
        self.assertEqual(self.recover()["recovery"],"NO_PENDING")

    def test_offline_repair_preserves_failure_and_resets_coverage(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session(collect=Mock(side_effect=TimeoutError("private")))
        args=["resume",str(self.book),str(self.log),"--provider","bybit","--recover-only"]
        with patch("agents.paper_room_resume.monitor",side_effect=AssertionError()), \
             patch("sys.argv",args),patch("builtins.print") as output:
            self.assertEqual(resume_main(),2)
        data=json.loads(output.call_args.args[0])
        self.assertEqual((data["last_poll_status"],data["last_failure_code"]),("FAILED","NETWORK_TIMEOUT"))
        self.assertEqual((data["failures"],data["attempts"],data["observations"]),(1,2,1))
        self.assertNotIn("private",encode(data))
        self.assertNotIn(str(self.book),encode(data))
        view=snapshot(self.book,clock=self.now.timestamp,poll_log=self.log)
        self.assertTrue(view["stale"])
        self.assertEqual(view["readiness"]["checks"]["market"],"STALE")
        for key in ("uninterrupted_bars","news_covered_bars"):
            self.assertEqual(view["poll_health"][key],0)

    def test_offline_repair_checks_locks_clock_provider_and_partial_tail(self):
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.run_session()
        with writer_lock(self.log,os.O_RDONLY):
            with self.assertRaisesRegex(ValueError,"SESSION_WRITER_BUSY"):
                self.recover()
        with self.assertRaisesRegex(ValueError,"CONFIGURATION"):
            self.recover(provider="okx")
        self.now-=timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.recover()
        self.now+=timedelta(seconds=1)
        self.assertEqual(self.log.read_bytes(),self.initial)
        self.log.write_bytes(self.initial+b"wrong")
        before=self.book.read_bytes(),self.log.read_bytes()
        with self.assertRaisesRegex(ValueError,"PENDING_LOG_CONFLICT"):
            self.recover()
        self.assertEqual((self.book.read_bytes(),self.log.read_bytes()),before)

    def test_repair_cli_has_no_implicit_network_mode_or_collection_options(self):
        base=["resume",str(self.book),str(self.log),"--provider","bybit"]
        with patch("agents.paper_room_resume.monitor",side_effect=AssertionError()), \
             patch("sys.stderr"):
            for extra in ([],["--public","--recover-only"],["--recover-only","--retry-once"],
                          ["--recover-only","--polls","1"]):
                with self.subTest(extra=extra),patch("sys.argv",base+extra):
                    with self.assertRaises(SystemExit):
                        resume_main()
        with patch("sys.argv",base+["--recover-only"]),patch("builtins.print") as out:
            self.assertEqual(resume_main(),0)
            self.assertEqual(json.loads(out.call_args.args[0])["recovery"],"NO_PENDING")
        with patch("sys.argv",base+["--public"]),patch("builtins.print"), \
             patch("agents.paper_room_resume.resume",return_value={"failures":0}) as poll:
            self.assertEqual(resume_main(),0)
            self.assertEqual(poll.call_args.kwargs["polls"],1)
            self.assertFalse(poll.call_args.kwargs["retry_once"])

    def test_process_exit_mid_write_recovers_with_locks_released(self):
        import subprocess
        import sys
        code="""
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from test_paper_room_resume import NOW,ResumeTests,patch
case=ResumeTests()
case.book,case.log=map(Path,sys.argv[2:])
case.now,case.waits=NOW,[]
def crash(fd,data):
    os.write(fd,data[:31])
    os._exit(77)
with patch("agents.paper_room_resume.append_synced",crash):
    case.run_session()
"""
        process=subprocess.run([sys.executable,"-c",code,str(Path(__file__).resolve().parent),
                                str(self.book),str(self.log)],timeout=15)
        self.assertEqual(process.returncode,77)
        damaged=self.log.read_bytes()
        self.assertEqual(len(damaged),len(self.initial)+31)
        self.now+=timedelta(seconds=306)
        status=self.run_session()
        self.assertTrue(self.log.read_bytes().startswith(damaged))
        self.assertGreater(status["restored_bytes"],0)
        self.assertEqual(status["observations"],3)
        self.assertEqual(audit(self.book,poll_log=self.log)["poll_health"]["duplicates"],0)
