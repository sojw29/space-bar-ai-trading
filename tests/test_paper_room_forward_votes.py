from contextlib import closing
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import Advisory
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_monitor import _SessionPrefix, snapshot
from agents.paper_room_observer import encode, observe
if __package__:
    from .test_paper_room_advisors import forced_panel
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_advisors import forced_panel
    from test_paper_room_observer import NOW, market, rss


class ForwardVotesTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name)/"room.sqlite"
        self.journal = Path(root.name)/"votes.sqlite"
        self.log = Path(root.name)/"poll.jsonl"
        tail = tuple(completed_bars("BTCUSDT",lambda _:market(),now=NOW)[-56:-1])
        self.advisor = Advisory(forced_panel(0,1,2),tail)
        self.args = (self.db,self.log,self.journal,self.advisor)
        self.poll(0)

    def poll(self,i):
        self.now = NOW + timedelta(minutes=i*5)
        poll = observe(self.db,provider="bybit",market_fetch=lambda _:market(i),
                       news_fetch=rss,clock=lambda:self.now)
        with self.log.open("a",encoding="utf-8") as handle:
            handle.write(encode(poll)+"\n")

    def save(self):
        return record(*self.args,clock=lambda:self.now)

    def read(self):
        return inspect(*self.args,clock=lambda:self.now)

    def test_restart_and_retries_leave_unique_immutable_forecasts(self):
        before = self.db.read_bytes(),self.log.read_bytes()
        self.assertTrue(self.save())
        self.now += timedelta(seconds=20)
        self.assertFalse(self.save())
        payload = self.journal.read_bytes()
        self.assertEqual(self.read()["recorded"],1)
        self.assertEqual(payload,self.journal.read_bytes())
        self.assertEqual(before,(self.db.read_bytes(),self.log.read_bytes()))
        with closing(sqlite3.connect(self.journal)) as db:
            stored = json.loads(db.execute("SELECT payload FROM votes").fetchone()[0])
        self.assertEqual(len(stored["discussion"]["votes"]),3)
        self.assertEqual(len(stored["discussion"]["peer_reviews"]),3)
        self.assertNotIn("outcome",stored)

    def test_monitor_pins_vote_history_across_disconnection_without_blocking_the_book(self):
        prior = {}
        def check():
            nonlocal prior
            prefix = _SessionPrefix(prior)
            report = snapshot(self.db,clock=self.now.timestamp,advisory=self.advisor,
                              poll_log=self.log,vote_journal=self.journal,prefix=prefix)
            prior = prefix.checkpoint()
            self.assertTrue(report["reconciled"])
            return report["monitor"]["forward_votes"]["status"]

        self.save()
        earlier = self.journal.read_bytes()
        self.assertEqual(check(),"VERIFIED")
        self.poll(1)
        self.save()
        current = self.journal.read_bytes()
        self.assertEqual(check(),"VERIFIED")
        self.journal.write_bytes(earlier)
        self.assertEqual(check(),"UNVERIFIED")
        self.now += timedelta(seconds=1)
        self.save()
        self.assertEqual(check(),"UNVERIFIED")
        self.journal.write_bytes(current)
        self.assertEqual(check(),"VERIFIED")

    def test_no_early_scoring_and_fixed_nonoverlapping_grid(self):
        self.save()
        for i in range(1,8):
            self.poll(i)
            self.save()
        report = self.read()
        self.assertEqual((report["pending"],report["matured"]),(2,0))
        self.assertIsNone(report["agents"]["ATLAS"]["brier"])
        self.poll(8)
        report = self.read()
        self.assertEqual((report["pending"],report["matured"]),(1,1))
        self.assertEqual(report["agents"]["ATLAS"]["correct_direction"],1)
        self.assertEqual(report["agents"]["ORBIT"]["correct_direction"],0)
        self.assertEqual(report["agents"]["ECHO"]["directional"],0)
        self.assertIsNone(report["agents"]["ATLAS"]["frequency_brier"])
        self.assertIsNone(report["reference"])
        self.assertEqual(report["last_outcome"]["decisions"],{"ATLAS":"LONG","ORBIT":"SHORT","ECHO":"WAIT"})
        self.assertFalse(report["used_for_book"])
        self.assertFalse(report["orders_enabled"])
        with patch("agents.paper_room_forward_votes.label",return_value="WAIT") as outcome:
            self.read()
        self.assertEqual(outcome.call_args.args[1],55)  # signal index 54 shifted by one
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            inspect(*self.args, clock=lambda:NOW)

    def test_gaps_and_missing_records_cannot_be_retroactively_filled(self):
        self.save()
        self.poll(8)
        self.save()
        report = self.read()
        self.assertEqual((report["gap"],report["missing"],report["matured"]),(1,1,0))
        self.assertEqual(report["recorded"],2)
        self.assertEqual(report["agents"]["ATLAS"]["scored"],0)
        self.assertIsNone(report["last_outcome"])
        self.assertEqual(sum(report["class_counts"].values()),0)

    def test_failed_market_stale_bar_and_clock_rollback_block_writes(self):
        self.now = NOW + timedelta(seconds=290)
        with self.assertRaisesRegex(ValueError,"OUTSIDE_FORECAST_WINDOW"):
            self.save()
        self.now = NOW - timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.save()
        self.now = NOW
        with self.log.open("a",encoding="utf-8") as out:
            out.write(encode({"error":"ValueError","poll_utc":NOW.isoformat(),
                              "orders_enabled":False,"strategy_approved":False})+"\n")
        with self.assertRaisesRegex(ValueError,"FAILED_MARKET"):
            self.save()

    def test_late_write_rolls_back_with_head_and_can_retry(self):
        self.save()
        self.poll(1)
        times = iter([self.now,self.now,self.now+timedelta(minutes=5)])
        with self.assertRaisesRegex(ValueError,"LATE_FORECAST_WRITE"):
            record(*self.args,clock=lambda:next(times))
        self.assertEqual(self.read()["recorded"],1)
        self.assertTrue(self.save())
        self.assertEqual(self.read()["recorded"],2)

    def test_truncated_last_record_or_changed_panel_cannot_advance(self):
        self.save()
        self.poll(1)
        self.save()
        changed = replace(self.advisor,panel=forced_panel(2,2,2))
        with self.assertRaisesRegex(ValueError,"VOTE_MISMATCH"):
            inspect(self.db,self.log,self.journal,changed,clock=lambda:self.now)
        with closing(sqlite3.connect(self.journal)) as db,db:
            db.execute("DELETE FROM votes WHERE stamp=(SELECT MAX(stamp) FROM votes)")
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_VOTE_JOURNAL"):
            self.save()

    def test_recompute_opinion_even_when_modified_payload_and_head_agree(self):
        self.save()
        with closing(sqlite3.connect(self.journal)) as db,db:
            row = json.loads(db.execute("SELECT payload FROM votes").fetchone()[0])
            row["discussion"]["decision"] = "LONG"
            raw = encode(row)
            db.execute("UPDATE votes SET payload=?",(raw,))
            db.execute("UPDATE vote_head SET digest=?",(sha256(raw.encode()).hexdigest(),))
        with self.assertRaisesRegex(ValueError,"VOTE_MISMATCH"):
            self.read()

    def test_monitor_never_serializes_trace_or_uses_unverified_forecasts(self):
        self.save()
        def view():
            return snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        result = view()
        self.assertNotIn("_evidence", result)
        self.assertNotIn("timeline", encode(result))
        self.assertEqual(result["monitor"]["forward_votes"]["status"], "VERIFIED")
        with closing(sqlite3.connect(self.journal)) as db,db:
            db.execute("UPDATE vote_head SET digest='invalid'")
        failed = view()
        self.assertEqual(failed["monitor"]["forward_votes"], {"status":"UNVERIFIED"})
        self.assertEqual(failed["summary"],result["summary"])
        self.assertEqual(failed["monitor"]["latest"],result["monitor"]["latest"])
        with self.assertRaisesRegex(ValueError,"MISSING_VOTE_INPUTS"):
            snapshot(self.db,self.now.timestamp,self.advisor,vote_journal=self.journal)

    def test_scheduled_slot_is_not_missing_while_recording_is_still_possible(self):
        self.save()
        for i in range(1,8):
            self.poll(i)
        status = self.read()
        self.assertEqual(status["awaiting_record"],1)
        self.assertEqual(status["missing"],0)
        self.now += timedelta(minutes=5)
        self.assertEqual(self.read()["missing"],1)

    def test_wrong_training_missing_journal_and_path_collisions(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.read()
        self.assertFalse(self.journal.exists())
        wrong = replace(self.advisor,tail=({**self.advisor.tail[-1],"close":55.},))
        with self.assertRaisesRegex(ValueError,"ADVISORY_NOT_CURRENT"):
            record(self.db,self.log,self.journal,wrong,clock=lambda:self.now)
        for path in (self.db,self.log):
            raw = path.read_bytes()
            with self.assertRaisesRegex(ValueError,"PATH_COLLISION"):
                record(self.db,self.log,path,self.advisor,clock=lambda:self.now)
            self.assertEqual(path.read_bytes(),raw)
