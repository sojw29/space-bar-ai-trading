from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agents import paper_room_monitor as monitor
from agents import paper_room_receipts as receipts
from agents import paper_room_supervision as supervision
from agents.paper_room_daily import load_advisory
from agents.paper_room_forward_votes import record
from agents.paper_room_observer import observe, encode

if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


class SupervisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = load_advisory(seed_data(),True)

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.db,self.log,self.journal,self.archive = (Path(workspace.name)/name for name in
            ("room.sqlite","polls.jsonl","votes.sqlite","checks.jsonl"))
        self.inputs = self.db,self.log,self.journal,self.model
        self.first = self.step(0)

    def poll(self, i):
        self.now = NOW+timedelta(minutes=5*i)
        event = observe(self.db,provider="bybit",market_fetch=lambda _:market(i),
                        news_fetch=rss,clock=lambda:self.now)
        with self.log.open("a") as stream:
            stream.write(encode(event)+"\n")

    def vote(self):
        self.now += timedelta(seconds=5)
        self.assertTrue(record(*self.inputs,clock=lambda:self.now))
        self.now += timedelta(seconds=5)

    def sample(self, **options):
        options.setdefault("clock",self.now.timestamp)
        return supervision.sample(*self.inputs,session="test",**options)

    def step(self, i):
        self.poll(i)
        self.vote()
        row = self.sample()
        self.assertEqual(row["status"],"VERIFIED")
        return row

    def check(self, *rows, **options):
        if rows:
            self.archive.write_text("".join(encode(row)+"\n" for row in rows))
        options.setdefault("clock",self.now.timestamp)
        return supervision.check(*self.inputs,self.archive,session="test",**options)

    def review_archive(self, digest, **options):
        options.setdefault("clock",self.now.timestamp)
        return supervision.archive(*self.inputs,self.archive,session="test",log_sha256=digest,**options)

    def legacy(self):
        return dict(self.first,version="5050d09",bar_current=True,journal_current=True,
                    stale=False,attempts=1,observations=1,forecast_counts={"recorded":1})

    def test_interleaved_sessions_and_legacy_receipts(self):
        self.step(1)
        pin = self.first["checkpoint"]
        second = self.sample(checkpoint=pin)
        other = dict(second,session="other")
        result = self.check(self.legacy(),other,second,checkpoint=pin)
        self.assertEqual((result["checks"],result["consecutive_checks"],result["elapsed_seconds"]),(2,2,300))
        self.assertEqual(result["outstanding"],["cadence","market","news"])
        self.assertFalse(result["orders_enabled"] or result["strategy_approved"] or result["unattended_approved"])
        self.assertNotIn("sb1.",encode(result))
        with self.assertRaisesRegex(ValueError,"NO_SUPERVISION_RECEIPTS"):
            self.check(other)

    def test_timing_pairs_only_successful_checks_to_their_own_vote(self):
        self.poll(1)
        failed = self.sample()
        self.assertIsNone(self.check(failed)["check_timing"])
        self.vote()
        self.step(2)
        self.now += timedelta(seconds=279,microseconds=999999)
        last = self.sample()
        result = self.check(self.legacy(),failed,last)
        timing = result["check_timing"]
        self.assertEqual(timing["samples"],2)
        self.assertEqual(timing["latest"],{"signal_ms":(last["slot"]-300)*1000,
            "close_to_issue_us":15000000,"issue_to_check_us":284999999,
            "elapsed_us":299999999,"remaining_us":1})
        self.assertEqual(timing["tightest"],timing["latest"])
        view = self.watch()["readiness"]
        self.assertEqual(view["supervision"]["check_timing"],timing)
        self.assertEqual(view["forecast_timing"]["samples"],3)
        end = self.review_archive(sha256(self.archive.read_bytes()).hexdigest())["at_close"]
        self.assertEqual(end["check_timing"],timing)
        self.assertEqual(end["forecast_timing"],view["forecast_timing"])

    def test_every_historical_prefix_is_reconciled(self):
        second = self.step(1)
        for field in (2,4,6):
            parts = self.first["checkpoint"].split(".")
            parts[field] = ("0" if parts[field][0]!="0" else "1")+parts[field][1:]
            with self.subTest(field=field), self.assertRaisesRegex(ValueError,"PREFIX_MISMATCH"):
                self.check(dict(self.first,checkpoint=".".join(parts)),second)
        with self.assertRaisesRegex(ValueError,"COUNT_MISMATCH"):
            self.check(dict(self.legacy(),attempts=2),second)
        with self.assertRaisesRegex(ValueError,"WRONG_SUPERVISION_BAR"):
            self.check(dict(self.first,decision=second["decision"]),second)
        with self.assertRaisesRegex(ValueError,"NO_CURRENT_INPUTS"):
            self.check(dict(self.first,checked=(NOW+timedelta(seconds=2)).isoformat()),second)

    def test_missing_and_unsuccessful_receipts_reset_clock(self):
        self.poll(1)
        late = self.sample()
        self.assertEqual(late["status"],"UNVERIFIED")
        self.assertNotIn("checkpoint",late)
        self.vote()
        third = self.step(2)
        for rows,missing,failed in [([late],0,1),([],1,0)]:
            result = self.check(self.first,*rows,third)
            self.assertEqual((result["missing_slots"],result["unsuccessful"]),(missing,failed))
            self.assertEqual((result["consecutive_checks"],result["elapsed_seconds"]),(1,0))
        stale = self.check(dict(self.legacy(),stale=True),third)
        self.assertEqual(stale["verified"],1)
        self.now += timedelta(minutes=10)
        result = self.check(self.first,third)
        self.assertEqual(result["missing_slots"],2)
        self.assertFalse(result["current_slot_verified"])
        self.assertIn("current",result["outstanding"])

    def test_failing_poll_and_retry_cannot_be_hidden(self):
        self.now += timedelta(seconds=1)
        with self.log.open("a") as stream:
            stream.write(encode(dict(poll_utc=self.now.isoformat(),error="timeout",
                                     orders_enabled=False,strategy_approved=False))+"\n")
        failed = self.now.isoformat()
        self.assertEqual(self.sample()["status"],"UNVERIFIED")
        self.assertIn("current",self.check(self.first)["outstanding"])
        self.now += timedelta(seconds=1)
        with self.log.open("a") as stream:
            retry = json.loads(self.log.read_text().splitlines()[0])
            stream.write(encode(dict(retry,poll_utc=self.now.isoformat(),inserted=False))+"\n")
        self.assertTrue(self.check(self.first)["current_slot_verified"])
        with self.assertRaisesRegex(ValueError,"NO_CURRENT_INPUTS"):
            self.check(dict(self.first,checked=failed))
        with self.assertRaisesRegex(ValueError,"PREFIX_MISMATCH"):
            self.check(dict(self.first,checked=self.now.isoformat()))

    def test_post_check_retry_waits_for_next_receipt_without_losing_cadence(self):
        self.check(self.legacy(),dict(self.first,session="other"))
        read = self.serve()
        self.assertTrue(read("IN_PROGRESS")["tail_verified"])
        self.now += timedelta(microseconds=1)
        retry = dict(json.loads(self.log.read_text()),inserted=False,poll_utc=self.now.isoformat())
        with self.log.open("a") as stream:
            stream.write(encode(retry)+"\n")
        pending = self.check()
        self.assertTrue(pending["current_slot_verified"])
        self.assertFalse(pending["tail_verified"])
        self.assertIn("tail",pending["outstanding"])
        self.assertEqual(pending["verified"],1)
        self.assertFalse(read("TAIL_CHANGED")["tail_verified"])
        self.assertEqual(self.watch()["readiness"]["checks"]["market"],"CURRENT")
        with self.assertRaisesRegex(ValueError,"UNVERIFIED_SUPERVISION_TAIL"):
            self.review_archive(sha256(self.archive.read_bytes()).hexdigest())
        self.poll(1)
        self.vote()
        self.assertFalse(read("AWAITING_CHECK")["tail_verified"])
        with self.archive.open("a") as stream:
            stream.write(encode(self.sample())+"\n")
        latest = read("IN_PROGRESS")
        self.assertTrue(latest["tail_verified"])
        self.assertEqual(latest["consecutive_checks"],2)
        self.assertNotIn("tail",self.check()["outstanding"])
        self.assertEqual(self.review_archive(sha256(self.archive.read_bytes()).hexdigest())["at_close"]["verified"],2)

    def test_clock_order_and_slot_rollover(self):
        t = self.now.timestamp()
        def crossing():
            return iter([t,t,t+300]).__next__
        self.assertEqual(self.sample(clock=crossing())["status"],"UNVERIFIED")
        report = self.check(self.first,clock=crossing())
        self.assertFalse(report["current_slot_verified"])
        self.assertEqual(report["missing_slots"],0)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.check(self.first,clock=iter([t+1,t+1,t]).__next__)
        second = self.step(1)
        for rows in ((self.first,self.first),(second,self.first),
                     (dict(second,slot=self.first["slot"]),),
                     (dict(second,checked=(self.now+timedelta(seconds=1)).isoformat()),)):
            with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_CLOCK"):
                self.check(*rows)

    def test_sample_cannot_certify_a_poll_prefix_changed_at_check_time(self):
        retry = dict(json.loads(self.log.read_text()),inserted=False)
        failure = dict(error="timeout",orders_enabled=False,strategy_approved=False)
        for event,status in ((failure,"UNVERIFIED"),(retry,"VERIFIED")):
            def ticks():
                yield self.now.timestamp()
                yield self.now.timestamp()
                self.now += timedelta(seconds=1)
                with self.log.open("a") as stream:
                    stream.write(encode(dict(event,poll_utc=self.now.isoformat()))+"\n")
                yield self.now.timestamp()

            with self.assertRaisesRegex(ValueError,"SESSION_INPUT_CHANGED"):
                self.sample(clock=ticks().__next__)
            row = self.sample()
            self.assertEqual(row["status"],status)
            self.assertEqual(self.check(row)["verified"],int(status=="VERIFIED"))

    def test_sample_cannot_certify_a_late_commit_in_either_wal(self):
        for path,code in ((self.db,"SESSION_INPUT_CHANGED"),(self.journal,"VOTE_INPUT_CHANGED")):
            with self.subTest(code=code), closing(sqlite3.connect(path)) as writer:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
                def ticks():
                    yield self.now.timestamp()
                    yield self.now.timestamp()
                    writer.execute("PRAGMA user_version=17")
                    yield self.now.timestamp()

                with self.assertRaisesRegex(ValueError,code):
                    self.sample(clock=ticks().__next__)
                self.assertEqual(self.sample(),self.first)

    def test_submillisecond_rollback_invalidates_receipt_and_rechecks(self):
        self.check(self.first)
        digest = sha256(self.archive.read_bytes()).hexdigest()
        t = self.now.timestamp()
        for read in (self.sample,self.check,lambda **kw:self.review_archive(digest,**kw)):
            ticks = iter((t,t+.0005,t+.0003))
            with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
                read(clock=ticks.__next__)

    def test_private_api_rejects_unusable_session_labels(self):
        for session in (" ","t\nest","x"*129):
            with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_SESSION"):
                supervision.sample(*self.inputs,session=session,clock=self.now.timestamp)
            with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_SESSION"):
                supervision.check(*self.inputs,self.archive,session=session,clock=self.now.timestamp)

    def test_incomplete_or_ambiguous_logs_fail_closed(self):
        for tail in (b'{"session":"other"}',b'{"session":"a","session":"b"}\n',
                     b"x"*receipts.MAX_LINE+b"\n"):
            self.archive.write_bytes(encode(self.first).encode()+b"\n"+tail)
            with self.assertRaises(ValueError):
                self.check()

    def test_changed_log_during_read(self):
        original = receipts._cadence
        def append_after(*args):
            result = original(*args)
            with self.archive.open("a") as stream:
                stream.write("\n")
            return result
        with patch.object(receipts,"_cadence",side_effect=append_after):
            with self.assertRaisesRegex(ValueError,"SUPERVISION_INPUT_CHANGED"):
                self.check(self.first)

    def test_archived_replay_uses_final_receipt_and_separate_scope(self):
        second = self.step(1)
        self.check(self.legacy(),second)
        digest = sha256(self.archive.read_bytes()).hexdigest()
        result = self.review_archive(digest,checkpoint=self.first["checkpoint"])
        self.now += timedelta(days=30)
        self.assertEqual(result,self.review_archive(digest))
        self.assertEqual(result["scope"],"HISTORICAL_ONLY")
        self.assertEqual(result["archive_coverage"],"INCOMPLETE")
        self.assertEqual(result["outstanding"],["cadence","market","news"])
        end = result["at_close"]
        self.assertEqual(end["last_verified_utc"],second["checked"])
        self.assertEqual(end["decision_id"],second["decision"])
        self.assertEqual(end["elapsed_seconds"],300)
        self.assertEqual(end["forecast_counts"]["recorded"],2)
        self.assertEqual(end["risk_checks"]["checked_bars"],2)
        self.assertEqual(end["polls"]["attempts"],2)
        self.assertEqual(self.check()["consecutive_checks"],0)
        self.assertNotIn("coverage",result)
        for key in ("current_slot_verified","supervised_day","sb1.",digest,"checkpoint"):
            self.assertNotIn(key,encode(result))
        for flag in ("orders_enabled","strategy_approved","unattended_approved","live_trading_approved"):
            self.assertIs(result[flag],False)

    def test_archive_digest_includes_other_sessions_and_receipt_times(self):
        second = self.step(1)
        other = dict(self.first,session="other")
        self.check(self.first,other,second)
        digest = sha256(self.archive.read_bytes()).hexdigest()
        self.assertEqual(self.review_archive(digest)["at_close"]["checks"],2)
        for value in (None,"","0"*63):
            with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_DIGEST"):
                self.review_archive(value)
        later = (NOW+timedelta(seconds=12)).isoformat()
        for rows in ((self.first,second),(dict(self.first,checked=later),other,second)):
            self.check(*rows)
            with self.assertRaisesRegex(ValueError,"SUPERVISION_LOG_MISMATCH"):
                self.review_archive(digest)

    def test_later_retry_or_failure_cannot_be_ignored_in_archive(self):
        self.check(self.first)
        digest = sha256(self.archive.read_bytes()).hexdigest()
        retry = json.loads(self.log.read_text())
        for extra in (dict(error="timeout",orders_enabled=False,strategy_approved=False),
                      dict(retry,inserted=False)):
            self.now += timedelta(seconds=1)
            with self.log.open("a") as stream:
                stream.write(encode(dict(extra,poll_utc=self.now.isoformat()))+"\n")
            with self.assertRaisesRegex(ValueError,"UNVERIFIED_SUPERVISION_TAIL"):
                self.review_archive(digest)

    def test_archive_cannot_skip_failed_tail_or_select_an_earlier_bar(self):
        self.check(self.first)
        old = sha256(self.archive.read_bytes()).hexdigest()
        second = self.step(1)
        with self.assertRaisesRegex(ValueError,"UNVERIFIED_SUPERVISION_TAIL"):
            self.review_archive(old)
        self.check(self.first,dict(second,status="UNVERIFIED"))
        with self.assertRaisesRegex(ValueError,"UNVERIFIED_SUPERVISION_TAIL"):
            self.review_archive(sha256(self.archive.read_bytes()).hexdigest())
        self.check(self.first,second)
        with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_CLOCK"):
            self.review_archive(sha256(self.archive.read_bytes()).hexdigest(),
                                clock=(self.now-timedelta(seconds=1)).timestamp)

    def watch(self, **options):
        options.setdefault("clock",self.now.timestamp)
        return monitor.snapshot(self.db,poll_log=self.log,advisory=self.model,vote_journal=self.journal,
                                supervision=(self.archive,"test"),**options)

    def test_capacity_counts_other_sessions_and_uses_the_end_of_verification(self):
        self.check(self.first,dict(self.first,session="other"))
        ticks = iter([self.now.timestamp(),self.now.timestamp()+900])
        report = self.watch(clock=ticks.__next__)["readiness"]
        self.assertEqual(report["supervision"]["checks"],1)
        capacity = report["recovery_capacity"]
        self.assertEqual(capacity["remaining_supervision_rows"],39998)
        self.assertEqual(capacity["backfill_bars"],2)
        self.assertEqual(capacity["poll_slots"],9943)
        self.archive.write_bytes(self.archive.read_bytes()+b'{')
        broken = self.watch()["readiness"]
        self.assertIsNone(broken["recovery_capacity"]["remaining_supervision_rows"])
        self.assertEqual(broken["checks"]["supervision"],"UNVERIFIED")

    def test_one_replay_matches_standalone_and_keeps_checks_independent(self):
        expected = self.check(self.first)
        with patch.object(monitor,"audit",wraps=monitor.audit) as audit:
            report = self.watch()
        self.assertEqual(audit.call_count,1)
        status = report["readiness"]
        self.assertEqual(status["checks"]["supervision"],"IN_PROGRESS")
        self.assertIn("supervision",status["outstanding"])
        self.assertEqual(status["supervision"],{k:expected[k] for k in status["supervision"]})
        self.assertNotIn("sb1.",encode(report))
        self.assertNotIn(str(self.archive),encode(report))
        self.assertFalse(report["orders_enabled"] or status["unattended_approved"])
        baseline = monitor.snapshot(self.db,poll_log=self.log,advisory=self.model,
                                    vote_journal=self.journal,clock=self.now.timestamp)
        self.assertNotIn("supervision",baseline["readiness"])
        status.pop("supervision")
        status["checks"].pop("supervision")
        status["outstanding"].remove("supervision")
        # Only verified supervision supplies a remaining row count. All
        # observer budgets must still match the standalone replay.
        self.assertEqual(status["recovery_capacity"].pop("remaining_supervision_rows"),39999)
        self.assertIsNone(baseline["readiness"]["recovery_capacity"].pop("remaining_supervision_rows"))
        self.assertEqual(report,baseline)

    def test_missing_invalid_or_changing_receipts_cannot_block_the_book(self):
        def unverified():
            result = self.watch()
            self.assertTrue(result["reconciled"])
            self.assertEqual(result["monitor"]["forward_votes"]["status"],"VERIFIED")
            status = result["readiness"]
            self.assertIsNone(status["supervision"])
            self.assertIn("supervision",status["outstanding"])
            self.assertEqual(status["checks"]["supervision"],"UNVERIFIED")
            self.assertEqual(status["evidence_screen"],"BLOCKED")
        unverified()
        self.archive.write_text("partial")
        unverified()
        self.check(self.first)
        assess = monitor.assess
        def change(*args):
            result = assess(*args)
            original = self.archive.read_bytes()
            self.archive.rename(self.archive.with_suffix(".old"))
            self.archive.write_bytes(original)
            return result
        with patch.object(monitor,"assess",change):
            unverified()
        self.assertEqual(self.watch()["readiness"]["checks"]["supervision"],"IN_PROGRESS")

    def test_superseded_journal_invalidates_both_results(self):
        self.check(self.first)
        assess = monitor.assess
        def replace_journal(*args):
            result = assess(*args)
            if not self.journal.with_suffix(".old").exists():
                self.journal.rename(self.journal.with_suffix(".old"))
                self.journal.write_bytes(self.journal.with_suffix(".old").read_bytes())
            return result
        with patch.object(monitor,"assess",replace_journal):
            status = self.watch()["readiness"]
        self.assertEqual(status["checks"]["forecasts"],"UNVERIFIED")
        self.assertEqual(status["checks"]["supervision"],"UNVERIFIED")
        self.assertIsNone(status["supervision"])
        self.assertIsNone(status["forecast_timing"])

    def test_waiting_and_interrupted_slots_never_inherit_a_pass(self):
        self.check(self.first)
        t = self.now.timestamp()
        stale = self.watch(clock=iter([t,t+300]).__next__)
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["readiness"]["checks"]["supervision"],"STALE")
        self.poll(1)
        failed = self.sample()
        self.vote()
        pending = self.watch()["readiness"]
        self.assertEqual(pending["checks"]["supervision"],"AWAITING_CHECK")
        self.assertFalse(pending["supervision"]["current_slot_verified"])
        self.check(self.first,failed)
        broken = self.watch()["readiness"]
        self.assertEqual(broken["checks"]["supervision"],"INTERRUPTED")
        self.assertEqual(broken["supervision"]["consecutive_checks"],0)
        self.assertEqual(broken["supervision"]["unsuccessful"],1)

    def test_rollback_during_receipt_check_cannot_advance_vote_checkpoint(self):
        self.check(self.first)
        t = self.now.timestamp()
        prefix = receipts.ReceiptIndex({})
        ticks = iter([t,t-1,t+1])
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.watch(clock=ticks.__next__,prefix=prefix)
        self.assertIsNone(prefix.vote_head)
        self.assertEqual(next(ticks),t+1)

    def test_supervision_and_journal_use_one_completion_time(self):
        self.check(self.first)
        self.poll(1)
        t = self.now.timestamp()
        result = self.watch(clock=iter([t,t+290]).__next__)
        self.assertTrue(result["stale"])
        status = result["readiness"]
        self.assertEqual(status["checks"]["supervision"],"STALE")
        self.assertEqual(status["checks"]["execution"],"GAPS")
        self.assertEqual(status["delayed"]["missing_records"],1)
        self.assertEqual(status["delayed"]["awaiting_record"],0)

    def serve(self, checkpoint=None):
        httpd,token = monitor.server(self.db,poll_log=self.log,advisory=self.model,
                                     vote_journal=self.journal,clock=lambda:self.now.timestamp(),
                                     supervision=(self.archive,"test"),supervision_checkpoint=checkpoint)
        worker = Thread(target=httpd.serve_forever,daemon=True)
        worker.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(worker.join,5)
        self.addCleanup(httpd.shutdown)
        def read(expected):
            client = HTTPConnection(*httpd.server_address,timeout=5)
            try:
                client.request("GET","/api/room",headers={"Authorization":"Bearer "+token})
                response = client.getresponse()
                body = response.read()
                self.assertEqual(response.status,200)
                self.assertNotIn(b"sb1.",body)
                self.assertNotIn(b"sup1.",body)
                self.assertNotIn(b"checks.jsonl",body)
                result = json.loads(body)
                self.assertTrue(result["reconciled"])
                self.assertEqual(result["readiness"]["checks"]["supervision"],expected)
                return result["readiness"]["supervision"]
            finally:
                client.close()
        return read

    def test_shared_read_crossing_slot_rechecks_age_with_supervision(self):
        self.check(self.first)
        read = self.serve()
        read("IN_PROGRESS")
        replaying, joined = Event(), Event()
        summarize, wait = monitor.summarize, monitor._SharedAudit.wait

        def paused(*args,**kwargs):
            result = summarize(*args,**kwargs)
            replaying.set()
            if not joined.wait(3):
                raise TimeoutError()
            return result

        def waiting(batch):
            self.now += timedelta(minutes=5)
            joined.set()
            return wait(batch)

        with patch.object(monitor,"summarize",side_effect=paused) as replay, \
                patch.object(monitor._SharedAudit,"wait",waiting), ThreadPoolExecutor(2) as pool:
            first = pool.submit(read,"STALE")
            self.assertTrue(replaying.wait(3))
            second = pool.submit(read,"STALE")
            cadence = first.result()
            self.assertEqual(cadence,second.result())
            self.assertFalse(cadence["current_slot_verified"])
            self.assertEqual(replay.call_count,1)
        second = self.step(1)
        self.check(self.first,second)
        self.assertEqual(read("IN_PROGRESS")["consecutive_checks"],2)

    def test_server_remembers_failed_supervision_across_retries(self):
        self.check(self.first)
        read = self.serve()
        read("IN_PROGRESS")
        second = self.step(1)
        self.check(self.first,dict(second,status="UNVERIFIED"))
        read("INTERRUPTED")
        original = self.archive.read_bytes()
        self.check(self.first)
        self.assertIsNone(read("UNVERIFIED"))
        self.check(self.first,second)
        self.assertIsNone(read("UNVERIFIED"))
        third = self.step(2)
        self.archive.write_bytes(original+encode(third).encode()+b"\n")
        self.assertEqual(read("IN_PROGRESS")["consecutive_checks"],1)

    def test_monitor_option_requires_journal_and_valid_label(self):
        with self.assertRaisesRegex(ValueError,"SUPERVISION_REQUIRES_JOURNAL"):
            monitor.server(self.db,supervision=(self.archive,"test"))
        with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_SESSION"):
            monitor.snapshot(self.db,vote_journal=self.journal,supervision=(self.archive,"   "))
        self.check(self.first)
        result = self.monitor_check()
        self.assertEqual(result["supervision"]["verified"],1)
        self.assertEqual(result["checkpoint"],self.first["checkpoint"])
        self.assertNotIn(str(self.archive),encode(result))

    def monitor_check(self, *extra):
        argv = ["monitor",str(self.db),"--poll-log",str(self.log),"--vote-journal",str(self.journal),
                "--training-btc","unused","--check","--supervision",str(self.archive),"test",*extra]
        with patch("sys.argv",argv),patch.object(monitor,"read_history",return_value=[]), \
             patch.object(monitor,"load_advisory",return_value=self.model),patch("builtins.print") as out:
            self.assertEqual(monitor.main(),2)
            result = json.loads(out.call_args.args[0])
        return result

    def test_restart_detects_replaced_failure_and_recovers_after_restore(self):
        second = self.step(1)
        failure = dict(second,status="UNVERIFIED")
        self.check(self.first,failure)
        original = self.monitor_check()
        pin = original["supervision_checkpoint"]
        self.assertEqual(original["supervision"]["unsuccessful"],1)
        self.assertEqual(pin.split(".")[2:],["2",sha256(self.archive.read_bytes()).hexdigest()])
        self.check(self.first,second)
        self.assertEqual(self.monitor_check()["checkpoint"],original["checkpoint"])
        options = ("--expect-supervision-checkpoint",pin)
        changed = self.monitor_check(*options)
        self.assertIsNone(changed["supervision"])
        self.assertNotIn("supervision_checkpoint",changed)
        self.assertEqual(changed["checks"]["supervision"],"UNVERIFIED")
        read = self.serve(pin)
        self.assertIsNone(read("UNVERIFIED"))
        self.check(self.first)
        self.assertIsNone(read("UNVERIFIED"))
        self.check(self.first,failure)
        self.assertEqual(read("INTERRUPTED")["unsuccessful"],1)
        third = self.step(2)
        self.check(self.first,failure,third)
        self.assertEqual(read("IN_PROGRESS")["consecutive_checks"],1)
        self.assertNotEqual(self.monitor_check(*options)["supervision_checkpoint"],pin)
        self.check(self.first,failure)
        self.assertIsNone(read("UNVERIFIED"))

    def test_restart_requires_complete_shared_log(self):
        other = dict(self.first,session="other")
        self.check(self.first,other)
        pin = self.monitor_check()["supervision_checkpoint"]
        options = ("--expect-supervision-checkpoint",pin)
        for rows in ((self.first,),(self.first,dict(other,status="UNVERIFIED"))):
            self.check(*rows)
            result = self.monitor_check(*options)
            self.assertNotIn("supervision_checkpoint",result)
            self.assertIsNone(result["supervision"])
        self.check(self.first,other,self.step(1))
        result = self.monitor_check(*options)
        self.assertEqual(result["supervision"]["verified"],2)
        self.assertEqual(result["supervision_checkpoint"].split(".")[2],"3")

    def test_restart_rejects_bad_pin_or_wrong_session_before_serving(self):
        self.check(self.first)
        pin = self.monitor_check()["supervision_checkpoint"]
        with self.assertRaisesRegex(ValueError,"CHECKPOINT_REQUIRES_SUPERVISION"):
            monitor.server(self.db,supervision_checkpoint=pin)
        with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_CHECKPOINT"):
            monitor.server(self.db,supervision=(self.archive,"other"),vote_journal=self.journal,
                           supervision_checkpoint=pin)
        for bad in ("",self.first["checkpoint"],pin+"\n",pin.upper(),pin.replace(".1.",".0."),
                    pin.replace(".1.",".40001."),pin.replace(".1.",".01.")):
            with self.assertRaisesRegex(ValueError,"INVALID_SUPERVISION_CHECKPOINT"):
                self.serve(bad)
