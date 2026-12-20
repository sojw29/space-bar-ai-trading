from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def test_incomplete_or_ambiguous_logs_fail_closed(self):
        for tail in (b'{"session":"other"}',b'{"session":"a","session":"b"}\n',
                     b"x"*supervision.MAX_LINE+b"\n"):
            self.archive.write_bytes(encode(self.first).encode()+b"\n"+tail)
            with self.assertRaises(ValueError):
                self.check()

    def test_changed_log_during_read(self):
        original = supervision._cadence
        def append_after(*args):
            result = original(*args)
            with self.archive.open("a") as stream:
                stream.write("\n")
            return result
        with patch.object(supervision,"_cadence",side_effect=append_after):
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
