"""Exercise a stopped observer and the real paper journal with a simulated UTC clock."""
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agents import paper_room_session as session
from agents.paper_room_audit import audit
from agents.paper_room_daily import DailyModels
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_observer import encode, observe, writer_lock
from agents.paper_room_supervision import check, sample

if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


@unittest.skipUnless(os.name=="posix","requires Unix writer locks")
class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = DailyModels.from_history(seed_data())

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.book,self.polls,self.journal,self.log = (Path(root.name)/key for key in
                                                    ("book","polls","votes","checks"))
        self.inputs = self.book,self.polls,self.journal,self.model
        self.now = NOW
        self.requests = []
        first = self.collect(self.book,provider="bybit",clock=self.clock)
        self.polls.write_text(encode(first)+"\n")
        self.requests.clear()
        self.sleep(5)
        self.assertTrue(record(*self.inputs,clock=self.clock))
        self.log.touch()
        self.enterContext(patch("socket.socket",side_effect=AssertionError("no network")))

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)

    def collect(self,path,*,provider,clock,stage_poll=None):
        self.requests.append(self.now)
        index = int((clock()-NOW).total_seconds()//300)
        return observe(path,provider=provider,clock=clock,market_fetch=lambda _:market(index),
                       news_fetch=lambda name:rss(name,published=clock()),stage_poll=stage_poll)

    def cycles(self,**options):
        args = dict(provider="bybit",clock=self.clock,sleep=self.sleep,collect=self.collect,session="test")
        return list(session.run(*self.inputs,self.log,**{**args,**options}))

    def review(self):
        return check(*self.inputs,self.log,session="test",clock=self.now.timestamp)

    def pins(self,event):
        return {k:event[k] for k in ("checkpoint","supervision_checkpoint")}

    def test_existing_vote_then_new_cycles_with_both_pins(self):
        first,second = self.cycles(cycles=2)
        self.assertEqual((first["new_polls"],first["new_forecast"]),(0,False))
        self.assertEqual((second["new_polls"],second["new_forecast"]),(1,True))
        last, = self.cycles(**self.pins(second))
        self.assertEqual([t.second for t in self.requests],[15,15])
        self.assertEqual(last["checkpoint"],inspect(*self.inputs,clock=self.clock)["checkpoint"])
        self.assertEqual(last["consecutive_checks"],3)
        self.assertEqual(self.review()["verified"],3)
        self.assertEqual(self.review()["check_timing"]["latest"]["issue_to_check_us"],60000000)
        self.assertEqual(self.review()["elapsed_seconds"],600)
        self.assertFalse(last["orders_enabled"] or last["strategy_approved"] or last["unattended_approved"])
        self.assertEqual(self.log.stat().st_mode&0o777,0o600)

    def test_restart_after_market_commit_reuses_observation(self):
        initial, = self.cycles()
        old = self.log.read_bytes()
        with patch.object(session,"record",side_effect=ValueError("worker failed")):
            with self.assertRaisesRegex(ValueError,"worker failed"):
                self.cycles()
        self.assertEqual(self.log.read_bytes(),old)
        row, = self.cycles(**self.pins(initial))
        self.assertEqual((row["new_polls"],row["new_forecast"]),(0,True))
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.review()["consecutive_checks"],2)

    def test_torn_poll_validates_supervision_pin_before_restoring_exact_bytes(self):
        first, = self.cycles()
        trusted = self.log.read_bytes()
        def short(fd,line):
            os.write(fd,line[:49])
            raise OSError("interrupted")
        with patch("agents.paper_room_resume.append_synced",side_effect=short):
            with self.assertRaisesRegex(OSError,"interrupted"):
                self.cycles()
        partial = self.polls.read_bytes()
        self.log.write_bytes(b" "+trusted)
        with self.assertRaisesRegex(ValueError,"UNVERIFIED_SUPERVISION"):
            self.cycles(**self.pins(first))
        self.assertEqual(self.polls.read_bytes(),partial)
        self.log.write_bytes(trusted)
        final, = self.cycles(**self.pins(first))
        self.assertTrue(self.polls.read_bytes().startswith(partial))
        self.assertEqual(final["restored_poll_bytes"],len(self.polls.read_bytes())-len(partial))
        self.assertGreater(final["restored_poll_bytes"],0)
        self.assertEqual((final["new_polls"],final["new_forecast"]),(0,True))
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.review()["consecutive_checks"],2)

    def test_interrupted_failure_is_restored_without_scheduling_another_market_request(self):
        self.cycles()
        with patch("agents.paper_room_resume.append_synced",side_effect=OSError("halt")):
            with self.assertRaisesRegex(OSError,"halt"):
                self.cycles(collect=Mock(side_effect=TimeoutError()))
        row, = self.cycles(collect=Mock(side_effect=AssertionError()))
        self.assertGreater(row["restored_poll_bytes"],0)
        self.assertEqual((row["status"],row["new_polls"],row["new_forecast"]),("UNVERIFIED",0,False))
        self.assertEqual(self.review()["unsuccessful"],1)

    def test_failed_publish_reuses_vote_and_never_exposes_a_partial_line(self):
        initial, = self.cycles()
        raw = self.log.read_bytes()
        paths = set(self.log.parent.iterdir())
        with patch.object(os,"replace",side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError,"interrupted"):
                self.cycles()
        self.assertEqual(set(self.log.parent.iterdir()),paths)
        self.assertEqual(self.log.read_bytes(),raw)
        prior = self.journal.read_bytes()
        final, = self.cycles(**self.pins(initial))
        self.assertEqual((final["new_polls"],final["new_forecast"]),(0,False))
        self.assertEqual(self.journal.read_bytes(),prior)
        self.assertEqual(self.review()["checks"],2)

    def test_failed_slot_is_not_retried_and_next_cycle_records_the_gap(self):
        self.cycles()
        failed, = self.cycles(collect=Mock(side_effect=TimeoutError("private")))
        self.assertEqual(failed["status"],"UNVERIFIED")
        self.assertEqual(failed["poll_failures"],1)
        self.assertFalse(failed["new_forecast"])
        self.assertNotIn("private",self.log.read_text())
        row, = self.cycles(**self.pins(failed))
        self.assertEqual(row["slot"],failed["slot"]+300)
        self.assertEqual(self.review()["unsuccessful"],1)
        self.assertEqual(self.review()["consecutive_checks"],1)
        self.assertEqual(audit(self.book,poll_log=self.polls)["backfilled"],1)

    def test_supervised_restart_respects_http_deadline_across_skipped_slot(self):
        self.cycles()
        outage = HTTPError("private",429,"private",{"Retry-After":"610"},None)
        failed, = self.cycles(collect=Mock(side_effect=outage),retry_once=True)
        self.assertEqual((failed["poll_failures"],failed["new_forecast"]),(1,False))
        self.assertNotIn("private",self.polls.read_text())
        report = session.snapshot(self.book,poll_log=self.polls,clock=self.now.timestamp)
        self.assertEqual(report["readiness"]["recovery_capacity"]["backfill_bars"],2)
        recovered, = self.cycles(**self.pins(failed))
        self.assertEqual(self.requests,[NOW.replace(minute=15,second=25)])
        self.assertEqual((recovered["status"],recovered["missing_slots"]),("VERIFIED",1))
        result = audit(self.book,poll_log=self.polls)
        self.assertEqual((result["backfilled"],result["observations"]),(2,2))
        health = result["poll_health"]
        self.assertEqual((health["attempts"],health["uninterrupted_bars"]),(3,1))
        self.assertEqual(health["failure_runs"]["latest"]["elapsed_ms"],610000)

    def test_bad_market_number_is_logged_and_supervised_without_stopping_the_cycle(self):
        self.cycles()
        raw = market(1)
        raw["result"]["list"][1][1] = 10**400
        def bad(path,**kwargs):
            return observe(path,market_fetch=lambda _:raw,news_fetch=Mock(side_effect=AssertionError()),
                           **kwargs)
        failed, = self.cycles(collect=bad,retry_once=True)
        self.assertEqual((failed["status"],failed["new_polls"],failed["new_forecast"]),
                         ("UNVERIFIED",1,False))
        report = audit(self.book,poll_log=self.polls)
        self.assertEqual(report["poll_health"]["last_failure_code"],"INVALID_OHLCV_VALUE")
        self.assertEqual(report["observations"],1)
        recovered, = self.cycles(**self.pins(failed))
        self.assertEqual(recovered["status"],"VERIFIED")
        self.assertEqual(self.review()["unsuccessful"],1)
        self.assertEqual(audit(self.book,poll_log=self.polls)["backfilled"],1)

    def test_expired_rss_does_not_backdate_a_forecast_or_check_after_restart(self):
        first, = self.cycles()
        def delayed(source):
            self.sleep(285)
            return rss(source)
        news = Mock(side_effect=delayed)
        def collect(path,**kwargs):
            return observe(path,market_fetch=lambda _:market(1),news_fetch=news,**kwargs)
        with self.assertRaisesRegex(RuntimeError,"MISSED_SESSION_PHASE"):
            self.cycles(collect=collect,retry_once=True)
        news.assert_called_once_with("coindesk")
        report = audit(self.book,poll_log=self.polls)
        self.assertEqual(report["poll_health"]["last_failure_code"],"NEWS_WINDOW_EXPIRED")
        self.assertEqual(report["observations"],1)
        row, = self.cycles(**self.pins(first))
        self.assertEqual(row["missing_slots"],1)
        self.assertEqual((row["status"],row["new_polls"],row["new_forecast"]),("UNVERIFIED",0,False))
        recovered, = self.cycles(**self.pins(row))
        self.assertEqual(recovered["consecutive_checks"],1)
        self.assertEqual(audit(self.book,poll_log=self.polls)["backfilled"],2)

    def test_suspended_retry_keeps_failure_and_does_not_invent_a_receipt(self):
        first, = self.cycles()
        fetch = Mock(side_effect=TimeoutError())
        def stalled(path,**kwargs):
            if fetch.called:
                self.sleep(275)
            return observe(path,market_fetch=fetch,news_fetch=rss,**kwargs)
        with self.assertRaisesRegex(RuntimeError,"MISSED_SESSION_PHASE"):
            self.cycles(collect=stalled,retry_once=True)
        fetch.assert_called_once_with("BTCUSDT")
        self.assertEqual(len(self.log.read_bytes().splitlines()),1)
        health = audit(self.book,poll_log=self.polls)["poll_health"]
        self.assertEqual((health["attempts"],health["failures"]),(2,1))
        self.assertEqual(health["last_failure_code"],"NETWORK_TIMEOUT")
        row, = self.cycles(**self.pins(first))
        self.assertEqual((row["missing_slots"],row["new_polls"],row["status"]),(1,1,"VERIFIED"))
        self.assertEqual(self.review()["consecutive_checks"],1)

    def test_recovered_timeout_does_not_clear_health_failure(self):
        self.cycles()
        calls = []
        def once(*args,**kwargs):
            calls.append(self.now)
            if len(calls)==1:
                raise TimeoutError()
            return self.collect(*args,**kwargs)
        row, = self.cycles(collect=once,retry_once=True)
        self.assertEqual(calls[1]-calls[0],timedelta(seconds=10))
        self.assertEqual((row["status"],row["new_polls"],row["poll_failures"]),("VERIFIED",2,1))
        self.assertEqual(self.review()["verified"],2)
        self.assertEqual(audit(self.book,poll_log=self.polls)["poll_health"]["uninterrupted_bars"],1)

    def test_rollbacks_wrong_session_inconsistent_config_and_invalid_cycles_stop_before_fetch(self):
        first,second = self.cycles(cycles=2)
        self.requests.clear()
        original = self.log.read_bytes()
        for options in (dict(provider="okx"),dict(cycles=0),dict(cycles=True),dict(cycles=290),
                        dict(session="different",**self.pins(second))):
            with self.assertRaises(ValueError):
                self.cycles(**options)
        for raw in (b"",original.splitlines(keepends=True)[0],b" "+original,original[:-1]):
            self.log.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.cycles(**self.pins(second))
            self.assertEqual(self.log.read_bytes(),raw)
        self.assertFalse(self.requests)

    def test_changed_journal_or_receipt_before_publication_cannot_commit(self):
        self.cycles()
        original = self.log.read_bytes()
        verify = session._verify
        def change(*args):
            result = verify(*args)
            if args[1]!=self.log:
                with closing(sqlite3.connect(self.journal)) as db, db:
                    db.execute("CREATE TABLE concurrent_change(n INTEGER)")
            return result
        with patch.object(session,"_verify",side_effect=change):
            with self.assertRaisesRegex(ValueError,"INPUT_CHANGED"):
                self.cycles()
        self.assertEqual(self.log.read_bytes(),original)
        def rewrite(*args):
            result = verify(*args)
            if args[1]!=self.log:
                self.log.write_bytes(original+b" ")
            return result
        with patch.object(session,"_verify",side_effect=rewrite):
            with self.assertRaisesRegex(RuntimeError,"SESSION_FILE_CHANGED"):
                self.cycles()
        self.assertEqual(self.log.read_bytes(),original+b" ")

    def test_no_catch_up_after_suspended_forecast(self):
        self.cycles()
        def suspend(seconds):
            self.sleep(seconds+300 if seconds==45 else seconds)
        with self.assertRaisesRegex(RuntimeError,"MISSED_SESSION_PHASE"):
            self.cycles(sleep=suspend)
        row, = self.cycles()
        self.assertEqual((row["consecutive_checks"],row["missing_slots"]),(1,1))
        self.assertEqual(inspect(*self.inputs,clock=self.clock)["delayed"]["missing_records"],1)

    def test_lock_conflict_path_aliases_and_symlinks_prevent_collection(self):
        for path in (self.log,self.journal):
            with writer_lock(path,os.O_RDONLY),self.assertRaisesRegex(ValueError,"WRITER_BUSY"):
                self.cycles()
        self.log.unlink()
        self.log.symlink_to(self.polls)
        with self.assertRaisesRegex(ValueError,"UNSAFE_SESSION_PATH"):
            self.cycles()
        with self.assertRaisesRegex(ValueError,"SESSION_PATH_COLLISION"):
            list(session.run(*self.inputs,self.polls,provider="bybit",session="test"))
        self.assertFalse(self.requests)

    def test_interleaved_receipts_are_preserved(self):
        other = sample(*self.inputs,session="other",clock=self.now.timestamp)
        first = dict(other,session="test")
        prefix = (encode(first)+"\n"+encode(other)+"\n").encode()
        self.log.write_bytes(prefix)
        self.cycles()
        self.assertTrue(self.log.read_bytes().startswith(prefix))
        self.assertEqual(self.review()["consecutive_checks"],2)

    def test_cli_requires_public_opt_in_and_sanitizes_failures(self):
        args=["cli",str(self.book),str(self.polls),str(self.journal),"unused",
              "--provider","bybit","--log",str(self.log),"--session","test"]
        with patch("sys.argv",args),patch("sys.stderr"),self.assertRaises(SystemExit) as exit:
            session.main()
        self.assertEqual(exit.exception.code,2)
        with patch("sys.argv",args+["--public"]),patch("sys.stderr") as err,patch("builtins.print") as out, \
             patch.object(session,"read_history",side_effect=ValueError("private")),self.assertRaises(SystemExit):
            session.main()
        self.assertNotIn("private",str(err.write.call_args_list))
        out.assert_not_called()
