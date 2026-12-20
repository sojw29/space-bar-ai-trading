"""Exercise the monitor's second read process with small deterministic books."""
from contextlib import closing
import json
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

from agents import paper_room_peer_read as worker
from agents.paper_room_checkpoint import SessionPrefix
from agents.paper_room_observer import encode

if __package__:
    from . import test_paper_room_paired_panels as panels
else:
    import test_paper_room_paired_panels as panels


class PeerReadTests(unittest.TestCase):
    poll = panels.PairedPanelTests.poll
    save = panels.PairedPanelTests.save
    advance = panels.PairedPanelTests.advance
    view = panels.PairedPanelTests.view

    def setUp(self):
        panels.PairedPanelTests.setUp(self)
        self.save()
        self.save(True)
        self.enterContext(patch.object(worker,"_MIN_LOG",0))

    def compare(self,**opts):
        return self.view(**opts)["readiness"]["venue_comparison"]

    def test_parallel_reports_and_checkpoints_match_serial_in_both_directions(self):
        self.advance(1)
        self.save(True)
        self.advance(3)
        self.save()
        self.save(True)
        for reverse in (False,True):
            left,right = SessionPrefix({}),SessionPrefix({})
            with patch.object(worker,"_MIN_LOG",10**9),patch.object(worker,"_read",side_effect=AssertionError):
                baseline = self.view(prefix=left,reference_prefix=right,reverse=reverse)
            first,second = SessionPrefix(left.checkpoint()),SessionPrefix(right.checkpoint())
            with patch("agents.paper_room_venues.audit",side_effect=AssertionError("unexpected fallback")):
                result = self.view(prefix=first,reference_prefix=second,reverse=reverse,isolate_traders=True)
            self.assertEqual(result["readiness"]["venue_comparison"]["status"],"PAIRED")
            self.assertEqual(encode(result),encode(baseline))
            self.assertEqual(left.checkpoint(),first.checkpoint())
            self.assertEqual(right.checkpoint(),second.checkpoint())

    def test_process_only_gets_book_and_poll_log_with_no_inherited_environment(self):
        launch = subprocess.run
        with patch.object(worker.subprocess,"run",wraps=launch) as call:
            self.assertEqual(self.compare()["recorded_panels"]["status"],"VERIFIED")
        call.assert_called_once()
        args,options = call.call_args
        self.assertEqual(json.loads(options["input"]),[str(p) for p in self.ref])
        self.assertNotIn(str(self.ref[0].parent),str(args))
        self.assertEqual(options["env"],{})
        self.assertTrue(options["close_fds"])
        self.assertGreater(options["timeout"],0)
        self.assertIs(options["stderr"],subprocess.DEVNULL)

    def test_failed_launch_timeout_and_unreadable_reply_reaudit_locally(self):
        expected = self.view()
        for error in (OSError("private"),subprocess.TimeoutExpired("internal",1),ValueError("bad reply")):
            with patch.object(worker,"_read",side_effect=error):
                self.assertEqual(self.view(),expected)
        self.ref[1].write_bytes(b"wrong\n")
        with patch.object(worker,"_read",side_effect=OSError("private")):
            self.assertEqual(self.compare()["status"],"UNVERIFIED")

    def test_parent_rejects_mismatched_result_and_previous_poll_prefix(self):
        original = worker._read
        def mismatch(reference):
            _,report,news = original(reference)
            return "wrong",report,news
        with patch.object(worker,"_read",side_effect=mismatch):
            self.assertEqual(self.compare()["status"],"UNVERIFIED")
        pinned = SessionPrefix({})
        self.assertEqual(self.compare(reference_prefix=pinned)["status"],"PAIRED")
        state = pinned.checkpoint()
        self.advance(1)
        self.save(True)
        self.save()
        prefix = SessionPrefix(state)
        self.assertEqual(self.compare(reference_prefix=prefix)["status"],"PAIRED")
        self.assertEqual(prefix.vote_head[0],2)
        for key in ("observations","polls"):
            bad = SessionPrefix(dict(state,**{key:(1,b"x"*32)}))
            self.assertEqual(self.compare(reference_prefix=bad)["status"],"UNVERIFIED")
            self.assertEqual(bad.vote_head,state["votes"])

    def test_reference_commit_after_child_exit_before_comparison_hides_peer_only(self):
        book = self.ref[0]
        original = worker._read
        with closing(sqlite3.connect(book)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(),("wal",))
            db.execute("PRAGMA wal_autocheckpoint=0")
            def change(reference):
                data = original(reference)
                with closing(sqlite3.connect(book)) as update,update:
                    update.execute("CREATE TABLE changed(id INTEGER)")
                return data
            with patch.object(worker,"_read",side_effect=change):
                result = self.view()
        self.assertTrue(result["reconciled"])
        self.assertEqual(result["monitor"]["forward_votes"]["status"],"VERIFIED")
        self.assertEqual(result["readiness"]["venue_comparison"]["status"],"UNVERIFIED")
        self.assertEqual(self.compare()["status"],"PAIRED")

    def test_changed_log_during_failed_process_cannot_be_accepted_by_fallback(self):
        def change(reference):
            log = reference[1]
            saved = log.with_suffix(".old")
            log.rename(saved)
            log.write_bytes(saved.read_bytes())
            raise subprocess.TimeoutExpired("worker",25)
        with patch.object(worker,"_read",side_effect=change):
            self.assertEqual(self.compare()["status"],"UNVERIFIED")
        self.assertEqual(self.compare()["status"],"PAIRED")

    def test_same_prefix_can_retry_a_failed_panel_after_the_journal_is_restored(self):
        prefix = SessionPrefix({})
        intact = self.peer_votes.read_bytes()
        self.peer_votes.write_bytes(b"bad")
        self.assertEqual(self.compare(reference_prefix=prefix)["recorded_panels"]["status"],"UNVERIFIED")
        self.assertIsNone(prefix.vote_head)
        self.peer_votes.write_bytes(intact)
        self.assertEqual(self.compare(reference_prefix=prefix)["recorded_panels"]["status"],"VERIFIED")
        self.assertEqual(prefix.vote_head[0],1)

    def test_damaged_journal_and_log_fail_at_their_own_boundary(self):
        self.peer_votes.write_bytes(b"not a journal")
        view = self.compare()
        self.assertEqual(view["status"],"PAIRED")
        self.assertEqual(view["recorded_panels"]["status"],"UNVERIFIED")
        with self.ref[1].open("ab") as log:
            log.write(b'{"torn"')
        self.assertEqual(self.compare(),{"status":"UNVERIFIED","orders_enabled":False,
                                         "used_for_decisions":False})
