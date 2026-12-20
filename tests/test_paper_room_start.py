"""First paper cycle with the real two venue decoders, workers and supervision replay."""
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents import paper_room_start as startup
from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room_checkpoint import parse_checkpoint, parse_supervision_checkpoint
from agents.paper_room_daily import DailyModels
from agents.paper_room_observer import observe
from agents.paper_room_session import run
from agents.paper_room_supervision import check

if __package__:
    from .test_paper_room_observer import NOW, END, market, rss
    from .test_paper_room_seed import bars, fetch, okx
else:
    from test_paper_room_observer import NOW, END, market, rss
    from test_paper_room_seed import bars, fetch, okx


@unittest.skipUnless(os.name=="posix","local Unix paper sessions")
class StartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"run"
        self.room = self.root/"room"
        self.now = NOW
        self.requests = []
        self.pages = Mock(side_effect=fetch)
        self.enterContext(patch("socket.socket",side_effect=AssertionError("no network")))

    def sleep(self,seconds):
        self.now += timedelta(seconds=seconds)

    def collect(self,path,*,provider,clock,stage_poll=None):
        self.requests.append(clock())
        i = int((clock()-NOW).total_seconds()//300)
        data = market(i) if provider=="bybit" else okx(bars(END+i*300000,219))
        return observe(path,provider=provider,market_fetch=lambda _:data,news_fetch=rss,
                       clock=clock,stage_poll=stage_poll)

    def start(self,**kwargs):
        defaults = dict(provider="bybit",session="local",clock=lambda:self.now,sleep=self.sleep,
                        collect=self.collect,fetch=self.pages)
        return startup.start(self.root,**{**defaults,**kwargs})

    def verify(self,provider):
        result = self.start(provider=provider)
        self.assertEqual(result["status"],"VERIFIED")
        self.assertTrue(result["paper_only"])
        for key in ("orders_enabled","strategy_approved","live_trading_approved","unattended_approved"):
            self.assertFalse(result[key])
        self.assertEqual(self.requests,[NOW+timedelta(seconds=5)])
        self.assertEqual(self.pages.call_count,9)
        self.assertEqual(self.now,NOW+timedelta(seconds=110))
        self.assertEqual(self.root.stat().st_mode&0o777,0o700)
        self.assertEqual(self.room.stat().st_mode&0o777,0o700)
        self.assertEqual(list(self.root.iterdir()),[self.room])
        self.assertEqual(json.loads((self.room/"initial.json").read_bytes()),result)
        book,polls,seed,votes,checks = (self.room/name for name in
                                      ("room.sqlite","polls.jsonl","training.csv","votes.sqlite","checks.jsonl"))
        self.assertEqual(len(list(self.room.iterdir())),6)
        self.assertTrue(all(p.stat().st_mode&0o777==0o600 for p in self.room.iterdir()))
        self.assertEqual(sha256(seed.read_bytes()).hexdigest(),result["training"]["csv_sha256"])
        self.assertEqual(result["training"]["end_exclusive_ms"],END-300000)
        self.assertEqual(result["training"]["overlap"],54)
        self.assertEqual(result["training"]["rows"],2016)
        self.assertEqual({v[0] for v in parse_checkpoint(result["checkpoint"]).values()},{1})
        count,digest = parse_supervision_checkpoint(result["supervision_checkpoint"],"local")["supervision"]
        self.assertEqual((count,digest),(1,sha256(checks.read_bytes()).digest()))
        args = book,polls,votes,DailyModels.from_history(read_history(seed)),checks
        report = check(*args,session="local",checkpoint=result["checkpoint"],clock=self.now.timestamp)
        self.assertEqual(report["coverage"],"INCOMPLETE")
        self.assertTrue(report["current_slot_verified"])
        self.assertEqual(report["check_timing"]["latest"]["close_to_issue_us"],60000000)
        next_cycle, = run(*args,provider=provider,session="local",clock=lambda:self.now,sleep=self.sleep,
                          collect=self.collect,checkpoint=result["checkpoint"],
                          supervision_checkpoint=result["supervision_checkpoint"])
        self.assertEqual(next_cycle["consecutive_checks"],2)
        self.assertEqual(next_cycle["slot"],result["slot"]+300)
        self.assertEqual(len(self.requests),2)

    def test_bybit_first_forecast_is_isolated_and_hands_off_both_pins(self):
        with patch.object(startup,"record",wraps=startup.record) as call:
            self.verify("bybit")
        self.assertTrue(call.call_args.kwargs["isolate_traders"])
        self.assertEqual(call.call_args.kwargs["expected_signal_ms"],END-300000)

    def test_okx_can_resume_without_replacing_any_initial_records(self):
        self.verify("okx")

    def test_bad_arguments_and_reserved_destinations_do_not_fetch(self):
        for opts in (dict(provider="unknown"),dict(session="\n")):
            with self.assertRaises(ValueError):
                self.start(**opts)
        self.assertFalse(self.root.exists())
        self.root.symlink_to(self.root.with_name("missing"))
        with self.assertRaises(FileExistsError):
            self.start()
        self.root.unlink()
        self.root.mkdir()
        self.room.write_text("keep")
        with self.assertRaises(FileExistsError):
            self.start()
        self.assertEqual(self.room.read_text(),"keep")
        self.assertFalse(self.requests)
        self.pages.assert_not_called()

    def test_pause_before_initial_request_cannot_start_in_a_different_slot(self):
        def paused(path,**kw):
            self.sleep(285)
            return self.collect(path,**kw)
        with self.assertRaisesRegex(RuntimeError,"MISSED_POLL_SLOT"):
            self.start(collect=paused)
        self.assertFalse(self.requests)
        self.pages.assert_not_called()
        self.assertEqual(list(self.root.iterdir()),[])

    def test_clock_boundary_and_rollback_abort_before_another_page(self):
        def stall(url):
            self.sleep(300)
            return fetch(url)
        with self.assertRaisesRegex(RuntimeError,"MISSED_SESSION_PHASE"):
            self.start(fetch=stall)
        self.assertFalse(self.room.exists())
        self.assertEqual(len(self.requests),1)
        self.root = self.root.with_name("another")
        self.now = NOW
        def reverse(url):
            self.sleep(-1)
            return fetch(url)
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.start(fetch=reverse)
        self.assertEqual(list(self.root.iterdir()),[])

    def test_missed_first_poll_offset_waits_until_next_slot(self):
        self.sleep(6)
        with self.assertRaises(TimeoutError):
            self.start(fetch=Mock(side_effect=TimeoutError))
        self.assertEqual(self.requests,[NOW+timedelta(seconds=305)])
        self.assertEqual(list(self.root.iterdir()),[])

    def test_no_partial_publication_after_bad_seed_worker_or_receipt(self):
        for key,outcome in (("capture",TimeoutError()),("record",False),("sample",{"slot":END//1000,
                                                                              "status":"UNVERIFIED"})):
            self.now = NOW
            self.root = self.root.with_name(key)
            with self.subTest(key=key),patch.object(startup,key,side_effect=[outcome]):
                with self.assertRaises((TimeoutError,ValueError)):
                    self.start()
                self.assertEqual(list(self.root.iterdir()),[])

    def test_modified_training_and_racing_creator_cannot_be_published(self):
        verify = startup._verify
        def modify(*args):
            result = verify(*args)
            (args[1].parent/"training.csv").write_text("changed")
            return result
        with patch.object(startup,"_verify",side_effect=modify):
            with self.assertRaisesRegex(ValueError,"INVALID_INITIAL_SESSION"):
                self.start()
        self.assertFalse(self.room.exists())
        self.root = self.root.with_name("other")
        self.room = self.root/"room"
        self.now = NOW
        def race(*args):
            self.room.mkdir()
            return verify(*args)
        with patch.object(startup,"_verify",side_effect=race):
            with self.assertRaises(FileExistsError):
                self.start()
        self.assertEqual(list(self.room.iterdir()),[])

    def test_clock_change_or_interrupted_sync_before_rename_keeps_room_private(self):
        sync = startup._sync
        for mode in ("late","partial","failure"):
            self.now = NOW
            self.root = self.root.with_name(mode)
            def interrupt(folder):
                if folder.name=="room":
                    if mode=="late":
                        self.sleep(300)
                    elif mode=="partial":
                        (folder/"checks.jsonl").write_text("")
                    else:
                        raise OSError("interrupted sync")
                sync(folder)
            with self.subTest(mode=mode),patch.object(startup,"_sync",side_effect=interrupt):
                with self.assertRaises((RuntimeError,OSError)):
                    self.start()
                self.assertEqual(list(self.root.iterdir()),[])

    def test_lost_acknowledgement_preserves_published_checkpoint(self):
        sync = startup._sync
        def interrupt(folder):
            if folder==self.root:
                raise OSError("interrupted")
            sync(folder)
        with patch.object(startup,"_sync",side_effect=interrupt):
            with self.assertRaises(OSError):
                self.start()
        initial = json.loads((self.room/"initial.json").read_bytes())
        row = json.loads((self.room/"checks.jsonl").read_bytes())
        self.assertEqual(row["checkpoint"],initial["checkpoint"])
        with self.assertRaises(FileExistsError):
            self.start()
        self.assertEqual(len(self.requests),1)
