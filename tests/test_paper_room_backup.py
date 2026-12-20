"""Stop, seal, restore elsewhere and continue one local simulated session."""
from contextlib import closing
import json
import os
import shutil
import sqlite3
import stat
import unittest
from unittest.mock import Mock, patch

from agents import paper_room_backup as transfer
from agents.paper_room_observer import encode, writer_lock
from agents.paper_room_reopen import reopen

if __package__:
    from . import test_paper_room_reopen as handoff
else:
    import test_paper_room_reopen as handoff


@unittest.skipUnless(os.name=="posix","local Unix session locks")
class BackupTests(unittest.TestCase):
    clock = handoff.ReopenTests.clock
    sleep = handoff.ReopenTests.sleep
    collect = handoff.ReopenTests.collect
    read = handoff.ReopenTests.read
    save = handoff.ReopenTests.save
    content = handoff.ReopenTests.content

    def setUp(self):
        handoff.ReopenTests.setUp(self)
        self.saved = self.root.with_name("saved")
        self.replacement = self.root.with_name("new")

    def backup(self,**opts):
        return transfer.backup(self.root,self.saved,self.initial,clock=self.clock,**opts)

    def restore(self,digest,**opts):
        return transfer.restore(self.saved,self.replacement,self.initial,expected=digest,clock=self.clock,**opts)

    def assert_private(self,folder):
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode),0o700)
        self.assertEqual(set(p.name for p in folder.iterdir()),set(transfer.FILES))
        for p in folder.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode),0o600)
            self.assertEqual(p.stat().st_nlink,1)

    def test_stale_restore_after_loss_of_original_and_replay_with_no_approval(self):
        self.save(self.read(cycles=2))
        before = self.content()
        saved = self.backup(latest=self.latest)
        self.assertEqual(saved["status"],"BACKED_UP")
        self.assertEqual(self.content(),before)
        self.assert_private(self.saved/"backup")
        shutil.rmtree(self.root)
        self.sleep(600)
        restored = self.restore(saved["backup_sha256"],latest=self.latest)
        self.assertEqual(restored,dict(saved,status="RESTORED"))
        self.assertEqual(restored["verified_cycle_results"],2)
        for flag in ("orders_enabled","live_trading_approved","unattended_approved","strategy_approved"):
            self.assertFalse(restored[flag])
        for secret in ("sb1.","sup1.","private",str(self.root)):
            self.assertNotIn(secret,encode(restored))
        self.assert_private(self.replacement/"room")
        review, = reopen(self.replacement,self.initial,latest=self.latest,clock=self.clock)
        self.assertEqual(review["checks"]["market"],"STALE")
        self.assertEqual(review["observations"],3)
        self.assertEqual(len(self.requests),2)

    def test_interrupted_poll_restores_exact_tail_and_continues_without_refetch(self):
        self.save(self.read(cycles=1))
        def fail(fd,line):
            os.write(fd,line[:73])
            raise OSError("interrupted")
        with patch("agents.paper_room_resume.append_synced",side_effect=fail),self.assertRaises(OSError):
            self.read(cycles=1,latest=self.latest)
        before = self.content()
        result = self.backup(latest=self.latest)
        self.assertGreater(result["pending_poll_bytes"],0)
        self.restore(result["backup_sha256"],latest=self.latest)
        self.assertEqual((self.replacement/"room"/"polls.jsonl").read_bytes(),before["polls.jsonl"])
        forbidden = Mock(side_effect=AssertionError("duplicate poll"))
        event, = reopen(self.replacement,self.initial,latest=self.latest,clock=self.clock,sleep=self.sleep,
                        cycles=1,collect=forbidden)
        self.assertEqual(event["restored_poll_bytes"],result["pending_poll_bytes"])
        self.assertTrue(event["new_forecast"])
        self.assertEqual(event["new_polls"],0)
        forbidden.assert_not_called()
        self.assertEqual(self.content(),before)
        self.assertEqual(transfer._digest(self.saved/"backup"),result["backup_sha256"])

    def test_wrong_pin_corruption_and_extra_sidecar_never_reach_replay(self):
        pin = self.backup()["backup_sha256"]
        folder = self.saved/"backup"
        with patch.object(transfer,"_review",side_effect=AssertionError("untrusted replay")):
            for bad in (None,"","F"*64,"0"*64):
                with self.assertRaises(ValueError):
                    self.restore(bad)
            for name in transfer.FILES:
                path = folder/name
                raw = path.read_bytes()
                path.write_bytes(raw+b"!")
                with self.assertRaisesRegex(ValueError,"DIGEST_MISMATCH"):
                    self.restore(pin)
                path.write_bytes(raw)
            (folder/"room.sqlite-wal").touch()
            with self.assertRaisesRegex(ValueError,"UNEXPECTED_BACKUP_CONTENT"):
                self.restore(pin)
        self.assertFalse(self.replacement.exists())

    def test_recent_results_block_intact_but_older_backup(self):
        pin = self.backup()["backup_sha256"]
        self.save(self.read(cycles=1))
        with self.assertRaises(ValueError):
            self.restore(pin,latest=self.latest)
        self.assertFalse((self.replacement/"room").exists())
        with self.assertRaises(FileExistsError):
            self.restore(pin)

    def test_conflicting_writer_input_aliases_and_destination_reuse(self):
        for name in transfer.FILES:
            with writer_lock(self.room/name,os.O_RDONLY),self.assertRaisesRegex(ValueError,"WRITER_BUSY"):
                self.backup()
        with self.assertRaises(ValueError):
            self.backup(latest=self.room/"initial.json")
        with self.assertRaises(ValueError):
            transfer.backup(self.root,self.room/"nested",self.initial)
        alias = self.root.with_name("alias")
        os.link(self.room/"polls.jsonl",alias)
        with self.assertRaisesRegex(ValueError,"UNSAFE_SESSION_PATH"):
            self.backup()
        alias.unlink()
        self.assertFalse(self.saved.exists())
        pin = self.backup()["backup_sha256"]
        with self.assertRaises(FileExistsError):
            self.backup()
        self.replacement.mkdir()
        marker = self.replacement/"keep"
        marker.write_text("old")
        with self.assertRaises(FileExistsError):
            self.restore(pin)
        self.assertEqual(marker.read_text(),"old")

    def test_committed_wal_included_and_late_wal_commit_aborts_publication(self):
        path = self.room/"votes.sqlite"
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(),("wal",))
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE probe(id INTEGER)")
            db.execute("INSERT INTO probe VALUES (43)")
            db.commit()
            pin = self.backup()["backup_sha256"]
            self.restore(pin)
            with closing(sqlite3.connect(self.replacement/"room"/"votes.sqlite")) as copy:
                self.assertEqual(copy.execute("SELECT id FROM probe").fetchall(),[(43,)])
                self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone(),("delete",))
            self.saved = self.root.with_name("later")
            original = transfer._copy
            def change(*args):
                original(*args)
                db.execute("DELETE FROM probe")
                db.commit()
            with patch.object(transfer,"_copy",side_effect=change),self.assertRaisesRegex(ValueError,"CHANGED"):
                self.backup()
            self.assertFalse((self.saved/"backup").exists())

    def test_staging_failure_and_changed_handoff_never_publish(self):
        before = self.content()
        with patch.object(transfer,"_copy_database",side_effect=OSError("no space")),self.assertRaises(OSError):
            self.backup()
        self.assertFalse(list(self.saved.iterdir()))
        self.assertEqual(self.content(),before)
        self.saved = self.root.with_name("later")
        original = transfer._review
        def change(root,*args):
            result = original(root,*args)
            if root!=self.root:
                self.initial.write_bytes(b"")
            return result
        with patch.object(transfer,"_review",side_effect=change),self.assertRaisesRegex(ValueError,"INPUT_CHANGED"):
            self.backup()
        self.assertFalse(list(self.saved.iterdir()))
        self.assertEqual(self.content(),before)

    def test_restore_rechecks_staged_bytes_and_refuses_late_additions(self):
        copy = transfer._copy
        def damage(source,folder,restoring):
            copy(source,folder,restoring)
            with (folder/"training.csv").open("ab") as out:
                out.write(b"!")
        with patch.object(transfer,"_copy",side_effect=damage),self.assertRaisesRegex(ValueError,"COPY_MISMATCH"):
            self.backup()
        self.assertFalse(list(self.saved.iterdir()))
        self.saved = self.root.with_name("intact")
        pin = self.backup()["backup_sha256"]
        with patch.object(transfer,"_copy",side_effect=damage), \
                patch.object(transfer,"_review",side_effect=AssertionError("damaged replay")), \
                self.assertRaisesRegex(ValueError,"COPY_MISMATCH"):
            self.restore(pin)
        self.assertFalse(list(self.replacement.iterdir()))
        self.replacement = self.root.with_name("other")
        review = transfer._review
        def change(*args):
            result = review(*args)
            (self.saved/"backup"/"unexpected").touch()
            return result
        with patch.object(transfer,"_review",side_effect=change), \
                self.assertRaisesRegex(ValueError,"UNEXPECTED_BACKUP_CONTENT"):
            self.restore(pin)
        self.assertFalse(list(self.replacement.iterdir()))

    def test_cli_requires_external_pin_and_never_exposes_session_on_failure(self):
        args = ["backup","backup",str(self.root),str(self.saved),"--initial",str(self.initial),"--first"]
        with patch("sys.argv",args),patch("builtins.print") as output:
            self.assertEqual(transfer.main(),0)
        receipt = json.loads(output.call_args.args[0])
        args = ["backup","restore",str(self.saved),str(self.replacement),"--initial",str(self.initial),"--first"]
        for extra,code in (([],2),(["--expect-sha256","f"*64],1)):
            with patch("sys.argv",args+extra),patch("sys.stdout") as stdout,patch("sys.stderr") as stderr, \
                    self.assertRaises(SystemExit) as caught:
                transfer.main()
            self.assertEqual(caught.exception.code,code)
            stdout.write.assert_not_called()
            self.assertNotIn(str(self.root),str(stderr.write.call_args_list))
        with patch("sys.argv",args+["--expect-sha256",receipt["backup_sha256"]]), \
                patch("builtins.print") as output:
            self.assertEqual(transfer.main(),0)
        self.assertEqual(json.loads(output.call_args.args[0]),dict(receipt,status="RESTORED"))
