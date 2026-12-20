"""Verify fail-closed restart on a single Linux boot using private copies."""
from contextlib import closing, contextmanager
from datetime import timedelta
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from agents import paper_room_monitor as monitor
from agents import paper_room_monitor_state as state
from agents.paper_room_daily import load_advisory
from agents.paper_room_forward_votes import record
from agents.paper_room_observer import encode, observe
from agents.paper_room_supervision import sample
if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


@unittest.skipUnless(hasattr(time,"CLOCK_BOOTTIME") and Path("/proc/sys/kernel/random/boot_id").exists(),
                     "Persistent elapsed time requires Linux boot identity")
class MonitorRestartTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.folder = self.root/"guard"
        self.file = self.folder/"monitor.json"
        self.db = self.root/"book.sqlite"
        self.log = self.root/"polls"
        self.add(0)
        tick = patch.object(monitor,"_elapsed_ns",return_value=0)
        self.tick = tick.start()
        self.addCleanup(tick.stop)

    def add(self,i):
        self.now = NOW+timedelta(minutes=5*i)
        event = observe(self.db,provider="bybit",market_fetch=lambda _:market(i),news_fetch=rss,clock=lambda:self.now)
        with self.log.open("a") as out:
            out.write(encode(event)+"\n")

    @contextmanager
    def running(self,create=False,**kw):
        service,token = monitor.server(self.db,clock=lambda:self.now.timestamp(),monitor_state=self.folder,
                                       init_monitor_state=create,**kw)
        with service:
            thread = Thread(target=service.serve_forever,kwargs={"poll_interval":.01},daemon=True)
            thread.start()
            def request(key=token):
                with closing(HTTPConnection(*service.server_address,timeout=5)) as conn:
                    conn.request("GET","/api/room",headers={"Authorization":"Bearer "+key})
                    response = conn.getresponse()
                    raw = response.read()
                    if response.status!=200:
                        self.assertEqual(raw,b"")
                        return response.status
                    self.assertNotIn(b"monitor.json",raw)
                    self.assertNotIn(b"estimate_ns",raw)
                    return json.loads(raw)
            try:
                yield request,token
            finally:
                service.shutdown()
                thread.join()

    def test_elapsed_downtime_counts_and_old_credentials_never_resume(self):
        original = self.db.read_bytes()
        with self.running(True) as (read,first):
            self.assertEqual(read("wrong"),401)
            self.assertFalse(self.file.exists())
            self.assertFalse(read()["stale"])
        self.assertEqual(self.folder.stat().st_mode & 0o777,0o700)
        self.assertEqual(self.file.stat().st_mode & 0o777,0o600)
        for private in (first,str(self.root),"BTCUSDT","articles"):
            self.assertNotIn(private,self.file.read_text())
        self.tick.return_value = 290_000_000_000
        with self.running() as (read,second):
            self.assertNotEqual(first,second)
            self.assertEqual(read(first),401)
            report = read()
            self.assertTrue(report["stale"])
            self.assertEqual(report["freshness_age_ms"],300000)
        self.assertEqual(self.db.read_bytes(),original)
        self.tick.return_value -= 1
        with self.running() as (read,_):
            self.assertEqual(read(),503)
        self.tick.return_value += 1
        self.add(1)
        with self.running() as (read,_):
            self.assertFalse(read()["stale"])

    def test_primary_prefix_is_preserved_across_restarts_and_failures(self):
        old = self.db.read_bytes()
        self.add(1)
        current = self.db.read_bytes()
        with self.running(True) as (read,_):
            self.assertEqual(read()["observations"],2)
        saved = self.file.read_bytes()
        self.db.write_bytes(old)
        with self.running() as (read,_):
            self.assertEqual(read(),503)
        self.assertEqual(saved,self.file.read_bytes())
        self.db.write_bytes(current)
        with self.running() as (read,_):
            self.assertEqual(read()["observations"],2)

    def test_invalid_state_and_different_boot_or_inputs_never_start_fresh(self):
        with self.running(True) as (read,_):
            read()
        saved = self.file.read_bytes()
        for bad in (b"",saved[:-1],saved+b"\n",saved.replace(b"MONITOR",b"MONITOZ"),b"x"*4097):
            self.file.write_bytes(bad)
            with self.assertRaises(ValueError):
                with self.running():
                    self.fail()
        self.file.write_bytes(saved)
        with patch.object(state,"_boot",return_value="another-boot"),self.assertRaises(ValueError):
            with self.running():
                self.fail()
        with self.assertRaises(ValueError):
            with self.running(poll_log=self.log):
                self.fail()
        with self.assertRaises(FileExistsError):
            with self.running(True):
                self.fail()
        self.file.unlink()
        with self.assertRaises(ValueError):
            with self.running():
                self.fail()

    def test_initialization_cannot_claim_an_input_path(self):
        for path in (self.folder,self.file):
            with self.assertRaisesRegex(ValueError,"OVERLAPS_INPUT"):
                with self.running(True,poll_log=path):
                    self.fail()
            self.assertFalse(self.folder.exists())

    def test_files_must_remain_private_and_not_be_redirected(self):
        with self.running(True) as (read,_):
            read()
            saved = self.file.read_bytes()
            self.file.chmod(0o644)
            self.assertEqual(read(),503)
            self.file.chmod(0o600)
            link = self.root/"other"
            os.link(self.file,link)
            self.assertEqual(read(),503)
            self.file.unlink()
            self.file.symlink_to(link)
            self.assertEqual(read(),503)
            self.assertEqual(link.read_bytes(),saved)
        with self.assertRaises(OSError):
            with self.running():
                self.fail()

    def test_publication_failures_withhold_the_report_until_storage_is_consistent(self):
        with self.running(True) as (read,_):
            read()
            saved = self.file.read_bytes()
            self.now += timedelta(minutes=8)
            for operation in ("replace","fsync"):
                with patch.object(state.os,operation,side_effect=OSError("disk full")):
                    self.assertEqual(read(),503)
                self.assertEqual(self.file.read_bytes(),saved)
                self.assertEqual(list(self.folder.iterdir()),[self.file])
            self.now = NOW
            self.assertFalse(read()["stale"])
            # A directory sync failure follows replacement. Reject the
            # response and require a restart to inspect the newer record.
            self.tick.return_value = 300_000_000_000
            with patch.object(state.os,"fsync",side_effect=[None,OSError("directory sync")]):
                self.assertEqual(read(),503)
            self.assertNotEqual(self.file.read_bytes(),saved)
            self.assertEqual(read(),503)
        with self.running() as (read,_):
            self.assertTrue(read()["stale"])

    def test_second_writer_cannot_overwrite_newer_verified_time(self):
        with self.running(True) as (original,_):
            original()
            with self.running() as (other,_):
                self.tick.return_value = 310_000_000_000
                self.assertTrue(other()["stale"])
                latest = self.file.read_bytes()
            self.assertEqual(original(),503)
            self.assertEqual(self.file.read_bytes(),latest)
        with self.running() as (read,_):
            self.assertTrue(read()["stale"])

    def test_vote_and_supervision_rollback_keep_their_separate_pins(self):
        model = load_advisory(seed_data(),True)
        journal,log = self.root/"votes",self.root/"checks"
        inputs = self.db,self.log,journal,model
        def issue():
            self.now += timedelta(seconds=3)
            record(*inputs,clock=lambda:self.now)
            self.now += timedelta(seconds=3)
            row = sample(*inputs,session="test",clock=self.now.timestamp)
            with log.open("a") as stream:
                stream.write(encode(row)+"\n")
        issue()
        before = journal.read_bytes(),log.read_bytes()
        self.add(1)
        issue()
        latest = journal.read_bytes(),log.read_bytes()
        args = dict(poll_log=self.log,advisory=model,vote_journal=journal,supervision=(log,"test"))
        with self.running(True,**args) as (read,_):
            expected = read()
            self.assertEqual(expected["monitor"]["forward_votes"]["recorded"],2)
            self.assertEqual(expected["readiness"]["checks"]["supervision"],"IN_PROGRESS")
        different = ".".join(["sb1","1","0"*64,"1","0"*64,"1","0"*64])
        with self.assertRaisesRegex(ValueError,"INVALID_MONITOR_STATE"):
            with self.running(**args,checkpoint=different):
                self.fail()
        for i,path in enumerate((journal,log)):
            path.write_bytes(before[i])
            with self.running(**args) as (read,_):
                result = read()
                self.assertEqual(result["readiness"]["checks"]["supervision"],"UNVERIFIED")
                self.assertEqual(result["monitor"]["forward_votes"]["status"],"VERIFIED" if i else "UNVERIFIED")
            path.write_bytes(latest[i])
            with self.running(**args) as (read,_):
                self.assertEqual(read(),expected)
        with self.assertRaises(ValueError):
            with self.running(**dict(args,supervision=(log,"different"))):
                self.fail()

    def test_check_mode_cannot_create_or_advance_server_state(self):
        for mode in ("--init-monitor-state","--monitor-state"):
            argv = ["monitor",str(self.db),"--check",mode,str(self.folder)]
            with patch("sys.argv",argv),patch("sys.stderr"),self.assertRaises(SystemExit) as error:
                monitor.main()
            self.assertEqual(error.exception.code,2)
        self.assertFalse(self.folder.exists())
