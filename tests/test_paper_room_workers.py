from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agents.paper_room_daily import load_advisory
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode, observe
from agents import paper_room_workers as workers

if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


class LocalWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixed = load_advisory(seed_data(),False)
        cls.daily = load_advisory(seed_data(),True)

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.book,self.log,self.votes = self.paths = tuple(
            Path(root.name)/name for name in ("book.sqlite","poll.jsonl","votes.sqlite"))
        self.poll(0)

    def poll(self,index):
        self.now = NOW + timedelta(minutes=5*index)
        poll = observe(self.book,provider="bybit",market_fetch=lambda _:market(index),
                       news_fetch=lambda name:rss(name,published=self.now),clock=lambda:self.now)
        with self.log.open("a",encoding="utf-8") as out:
            out.write(encode(poll)+"\n")

    def save(self,model):
        return record(*self.paths,model,clock=lambda:self.now,isolate_traders=True)

    def view(self,model,isolated=True):
        return snapshot(self.book,clock=self.now.timestamp,advisory=model,poll_log=self.log,
                        vote_journal=self.votes,isolate_traders=isolated)

    def test_one_private_batch_per_trader_matches_inline_across_refit(self):
        self.assertTrue(self.save(self.fixed))
        self.assertFalse(record(*self.paths,self.daily,clock=lambda:self.now))
        for i in (140,281,287,288):
            self.poll(i)
        self.assertTrue(inspect(*self.paths,self.fixed,clock=lambda:self.now,isolate_traders=True)["expired"])
        with self.assertRaisesRegex(ValueError,"ADVISORY_NOT_CURRENT"):
            self.save(self.fixed)
        self.assertTrue(self.save(self.daily))
        original = [path.read_bytes() for path in self.paths]
        direct = self.view(self.daily,False)
        with patch.object(workers.subprocess,"run",wraps=subprocess.run) as run:
            isolated = self.view(self.daily)
        self.assertEqual(encode(direct),encode(isolated))
        self.assertEqual(isolated["monitor"]["forward_votes"]["daily_fits"],2)
        self.assertEqual(run.call_count,3)
        names = []
        for call in run.call_args_list:
            args = call.kwargs
            self.assertEqual(args["env"],{})
            self.assertTrue(args["close_fds"])
            self.assertEqual(args["timeout"],workers.TIMEOUT_SECONDS)
            data = json.loads(args["input"])
            self.assertEqual(set(data),{"daily","models","bars"})
            self.assertEqual(len(data["models"]),2)
            first,second = data["models"]
            self.assertEqual(first["name"],second["name"])
            names.append(first["name"])
            self.assertTrue(all(set(bar)=={"timestamp_ms","open","close","high","low","volume"}
                                for bar in data["bars"]))
        self.assertCountEqual(names,["ATLAS","ORBIT","ECHO"])
        self.assertEqual(inspect(*self.paths,self.daily,clock=lambda:self.now,isolate_traders=True),
                         inspect(*self.paths,self.daily,clock=lambda:self.now))
        self.assertEqual(original,[path.read_bytes() for path in self.paths])

    def test_real_timeout_crash_and_corrupt_response_do_not_create_a_quorum(self):
        self.save(self.fixed)
        self.poll(1)
        original = [path.read_bytes() for path in self.paths]
        run = subprocess.run
        def fault(command,**options):
            if json.loads(options["input"])["models"][0]["name"] != "ORBIT":
                return run(command,**options)
            return run([sys.executable,"-I","-c",code],**dict(options,timeout=deadline))

        for expected,code,deadline in (("TIMEOUT","import time; time.sleep(30)",.15),
                                       ("UNAVAILABLE","raise SystemExit('private error')",5),
                                       ("INVALID","print('{}')",5)):
            with self.subTest(expected=expected),patch.object(workers.subprocess,"run",side_effect=fault):
                data = self.view(self.fixed)
                self.assertTrue(data["reconciled"])
                self.assertFalse(data["orders_enabled"])
                opinion = data["monitor"]["advisory"]
                self.assertEqual(opinion["status"],"MODEL_UNAVAILABLE")
                self.assertNotIn("discussion",opinion)
                self.assertNotIn("private error",encode(data))
                self.assertEqual({item["agent"]:item["status"] for item in opinion["diagnostics"]},
                                 {"ATLAS":"CHECKED","ORBIT":expected,"ECHO":"CHECKED"})
                self.assertEqual(data["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
                with self.assertRaisesRegex(ValueError,"INVALID_MODEL_REVIEW"):
                    self.save(self.fixed)
                self.assertEqual(original,[path.read_bytes() for path in self.paths])
        self.assertTrue(self.save(self.fixed))
        self.assertEqual(self.view(self.fixed)["monitor"]["forward_votes"]["recorded"],2)

    def test_parent_rechecks_correctly_addressed_but_forged_prediction(self):
        run = subprocess.run
        def forged(command,**options):
            child = run(command,**options)
            rows = json.loads(child.stdout)
            vote = rows[-1][1]
            if vote["agent"] == "ATLAS":
                vote.update(probabilities={"LONG":.8,"SHORT":.1,"WAIT":.1},
                            decision="LONG",reason="DIRECTIONAL")
                child.stdout = json.dumps(rows).encode()
            return child
        with patch.object(workers.subprocess,"run",side_effect=forged):
            with self.assertRaises(ValueError):
                self.save(self.daily)
            self.assertFalse(self.votes.exists())
            report = snapshot(self.book,clock=self.now.timestamp,advisory=self.daily,isolate_traders=True)
        self.assertNotIn("_evidence",report)
        self.assertEqual(report["monitor"]["advisory"]["diagnostics"][0]["status"],"INVALID")

    def test_bad_daily_seed_does_not_disable_book_or_reuse_prior_fit(self):
        self.save(self.daily)
        seed = seed_data()
        seed[-1]["volume"] += 1
        view = self.view(load_advisory(seed,True))
        self.assertTrue(view["reconciled"])
        self.assertEqual(view["monitor"]["advisory"]["status"],"MODEL_UNAVAILABLE")
        self.assertEqual(view["monitor"]["forward_votes"]["status"],"UNVERIFIED")
        with self.assertRaisesRegex(ValueError,"MISSING_TRADER_MODELS"):
            snapshot(self.book,clock=self.now.timestamp,isolate_traders=True)

    def test_delayed_batch_cannot_commit_after_input_change_or_entry_open(self):
        self.save(self.daily)
        original = self.votes.read_bytes()
        self.poll(1)
        def changed(model,history):
            result = workers.isolated(model,history)
            self.poll(2)
            return result
        with patch("agents.paper_room_forward_votes.isolated",changed):
            with self.assertRaisesRegex(ValueError,"FORECAST_INPUT_CHANGED"):
                self.save(self.daily)
        self.assertEqual(self.votes.read_bytes(),original)
        def late(model,history):
            result = workers.isolated(model,history)
            self.now += timedelta(minutes=5)
            return result
        with patch("agents.paper_room_forward_votes.isolated",late):
            with self.assertRaisesRegex(ValueError,"OUTSIDE_FORECAST_WINDOW"):
                self.save(self.daily)
        self.assertEqual(self.votes.read_bytes(),original)
