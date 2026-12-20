"""Verify that two model journals stay independent of the market-only view."""
from contextlib import closing
from datetime import timedelta
import json
import sqlite3
import unittest
from unittest.mock import patch

from agents import paper_room_monitor as monitor
from agents.paper_room import LOOKBACK
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, parse_checkpoint
from agents.paper_room_daily import load_advisory
from agents.paper_room_forward_votes import record
from agents.paper_room_observer import encode

if __package__:
    from . import test_paper_room_venues as venues
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW
else:
    import test_paper_room_venues as venues
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW


def reference_seed():
    rows = seed_data()
    rows[-54:] = completed_bars("BTCUSDT",lambda _:venues.reference_market(0),provider="okx",now=NOW)[-55:-1]
    return rows


class PairedPanelTests(unittest.TestCase):
    poll = venues.VenueTests.poll

    def setUp(self):
        venues.VenueTests.setUp(self)
        self.model = load_advisory(seed_data(),True)
        self.other = load_advisory(reference_seed(),True)
        self.main_votes = self.primary[0].with_name("primary_votes")
        self.peer_votes = self.ref[0].with_name("reference_votes")

    def save(self,peer=False):
        args = (*self.ref,self.peer_votes,self.other) if peer else (*self.primary,self.main_votes,self.model)
        record(*args,clock=lambda:self.now+timedelta(seconds=2 if peer else 1))

    def advance(self,i):
        self.poll(i)
        self.poll(i,peer=True)

    def view(self,*,reverse=False,**options):
        a,b = (self.primary,self.main_votes,self.model),(self.ref,self.peer_votes,self.other)
        if reverse:
            a,b = b,a
        defaults = dict(poll_log=a[0][1],vote_journal=a[1],advisory=a[2],reference=b[0],
                        reference_panel=b[1:],clock=lambda:(self.now+timedelta(seconds=5)).timestamp())
        return monitor.snapshot(a[0][0],**{**defaults,**options})

    def panel(self,**options):
        return self.view(**options)["readiness"]["venue_comparison"]["recorded_panels"]

    def test_only_saved_votes_at_shared_signals_and_no_change_to_other_evidence(self):
        self.save()
        self.save(True)
        self.advance(1)
        self.save()
        self.advance(2)
        self.save(True)
        self.advance(3)
        original = self.view(reference_panel=None)
        with patch("socket.socket",side_effect=AssertionError("no network")):
            report = self.view()
        result = report["readiness"]["venue_comparison"].pop("recorded_panels")
        self.assertEqual(original,report)
        self.assertEqual([result[key] for key in ("paired","primary_only","reference_only","neither")],[1]*4)
        self.assertFalse(result["orders_enabled"] or result["used_for_decisions"])
        detail, = result["rule_disagreements"]
        self.assertEqual(detail["primary"]["recorded_utc"],(NOW+timedelta(seconds=1)).isoformat())
        self.assertEqual(detail["reference"]["recorded_utc"],(NOW+timedelta(seconds=2)).isoformat())
        self.assertEqual(result,self.panel(isolate_traders=True))
        other = self.panel(reverse=True)
        self.assertEqual(other["rule_disagreements"][0]["primary"],detail["reference"])
        self.assertEqual(other["probability_gaps"],result["probability_gaps"])
        self.assertNotIn("sha256",encode(result))
        self.assertNotIn("features",encode(result))
        for name,stats in result["probability_gaps"].items():
            left,right = (detail[side]["votes"][name] for side in ("primary","reference"))
            if all(v["probabilities"] for v in (left,right)):
                gap = max(abs(left["probabilities"][d]-right["probabilities"][d]) for d in ("LONG","SHORT","WAIT"))
                self.assertEqual(stats["samples"],1)
                self.assertAlmostEqual(gap*100,stats["max_pp"])

    def test_no_reconstruction_of_missed_votes_or_backfilled_observations(self):
        self.save()
        self.poll(1)
        self.save()
        self.advance(2)
        self.save(True)
        p = self.panel()
        self.assertEqual([p[k] for k in ("paired","primary_only","reference_only","neither")],[0,1,1,0])
        detail, = p["rule_disagreements"]
        self.assertEqual(detail,dict(bar_open_ms=int(NOW.timestamp()//300-1)*300000,
                                     primary_recorded=True,reference_recorded=False))
        self.assertTrue(all(x["samples"]==0 and x["max_pp"] is None for x in p["probability_gaps"].values()))
        self.poll(3)
        self.assertNotIn("recorded_panels",self.view()["readiness"]["venue_comparison"])
        self.poll(3,peer=True)
        self.now+=timedelta(minutes=5)
        self.assertNotIn("recorded_panels",self.view()["readiness"]["venue_comparison"])

    def test_wrong_model_and_tampered_record_hide_only_the_model_comparison(self):
        self.save()
        self.save(True)
        self.assertEqual(self.panel(reference_panel=(self.peer_votes,self.model))["status"],"UNVERIFIED")
        with closing(sqlite3.connect(self.peer_votes)) as db, db:
            db.execute("UPDATE votes SET recorded=?",(NOW.isoformat(),))
        baseline = self.view(reference_panel=None)
        report = self.view()
        rejected = report["readiness"]["venue_comparison"].pop("recorded_panels")
        self.assertEqual(rejected,dict(status="UNVERIFIED",orders_enabled=False,used_for_decisions=False))
        self.assertEqual(report,baseline)

    def test_late_change_in_either_journal_cannot_leave_paired_opinions_or_pin(self):
        self.save()
        self.save(True)
        original = monitor.recorded_panels
        for path in (self.main_votes,self.peer_votes):
            prefix = SessionPrefix({})
            def change(*args):
                result = original(*args)
                with closing(sqlite3.connect(path)) as db,db:
                    db.execute("CREATE TABLE changed (id INTEGER)")
                return result
            with patch.object(monitor,"recorded_panels",side_effect=change):
                self.assertEqual(self.panel(reference_prefix=prefix)["status"],"UNVERIFIED")
            self.assertIsNone(prefix.vote_head)
            self.assertEqual(self.panel(reference_prefix=prefix)["status"],"VERIFIED")
            self.assertEqual(prefix.vote_head[0],1)

    def test_reference_vote_rollback_and_restoration_with_both_prefixes(self):
        self.save()
        self.save(True)
        old = self.peer_votes.read_bytes()
        self.advance(1)
        self.save()
        self.save(True)
        peer = SessionPrefix({})
        self.assertEqual(self.panel(reference_prefix=peer)["paired"],2)
        pin = encode_checkpoint(peer.checkpoint())
        before = self.peer_votes.read_bytes()
        self.peer_votes.write_bytes(old)
        pinned = SessionPrefix(parse_checkpoint(pin))
        self.assertEqual(self.panel(reference_prefix=pinned)["status"],"UNVERIFIED")
        self.assertEqual(pinned.vote_head,peer.vote_head)
        self.peer_votes.write_bytes(before)
        self.assertEqual(self.panel(reference_prefix=pinned)["paired"],2)

    def test_server_retains_last_good_journal_pin_across_multiple_failures(self):
        self.save()
        self.save(True)
        old = self.peer_votes.read_bytes()
        self.advance(1)
        self.save()
        self.save(True)
        self.now+=timedelta(seconds=5)
        read = venues.VenueTests.reader(self,advisory=self.model,vote_journal=self.main_votes,
                                       reference_panel=(self.peer_votes,self.other))
        original = read()
        self.assertEqual(original["recorded_panels"]["paired"],2)
        valid = self.peer_votes.read_bytes()
        for replacement in (b"bad",old,old):
            self.peer_votes.write_bytes(replacement)
            result = read()
            self.assertEqual(result["status"],"PAIRED")
            self.assertEqual(result["recorded_panels"]["status"],"UNVERIFIED")
        self.peer_votes.write_bytes(valid)
        self.assertEqual(read(),original)

    def test_ballots_decisions_and_probability_gaps_have_separate_denominators(self):
        def review(side,echo):
            probs = {"LONG":.75,"SHORT":.125,"WAIT":.125}
            if side=="SHORT":
                probs = dict(probs,LONG=.125,SHORT=.75)
            votes = [dict(agent=name,decision=side,reason="TEST",probabilities=probs)
                     for name in ("ATLAS","ORBIT")]
            votes.append(dict(agent="ECHO",decision="WAIT",reason="TEST",probabilities=echo))
            return NOW,dict(votes=votes,decision=side,reason="TEST")
        i = LOOKBACK-1
        bars = [None]*i+[dict(timestamp_ms=t,close=1.) for t in (0,300000,600000)]
        report = {"_evidence":(bars,[{}]*3,range(i,i+3))}
        comparison = dict(window_start_ms=300000,bar_open_ms=600000,paired_bars=2,last_disagreement=None)
        neutral = {"LONG":.25,"SHORT":.25,"WAIT":.5}
        left = dict.fromkeys(range(i,i+3),review("LONG",neutral))
        right = dict.fromkeys(range(i,i+3),review("SHORT",None))
        right[i+2] = review("SHORT",dict(neutral,LONG=.125,WAIT=.625))
        result = monitor.recorded_panels(comparison,report,left,report,right)
        self.assertEqual(result["different_decisions"],2)
        self.assertEqual(result["different_votes"],dict(ATLAS=2,ORBIT=2,ECHO=0))
        self.assertEqual(result["probability_gaps"]["ECHO"],
                         dict(samples=1,max_pp=12.5,signal_ms=600000,direction="LONG"))
        self.assertEqual(result["probability_gaps"]["ATLAS"],
                         dict(samples=2,max_pp=62.5,signal_ms=300000,direction="LONG"))

    def test_cli_requires_both_books_and_exports_full_pin_only_after_success(self):
        self.save()
        self.save(True)
        args = ["monitor",str(self.primary[0]),"--check","--poll-log",str(self.primary[1]),
                "--training-btc","main.csv","--daily-refit","--vote-journal",str(self.main_votes),
                "--reference-panel",str(self.peer_votes),"peer.csv"]
        with patch("sys.argv",args),patch("sys.stderr"),self.assertRaises(SystemExit):
            monitor.main()
        args.extend(["--reference",*map(str,self.ref)])
        bad_csv = self.peer_votes.with_name("invalid.csv")
        bad_csv.write_text('"unclosed',encoding="utf8")
        invalid = [str(bad_csv) if x=="peer.csv" else x for x in args]
        history = monitor.read_history
        with patch("sys.argv",invalid),patch("sys.stderr"),self.assertRaises(SystemExit) as error, \
             patch.object(monitor,"read_history",side_effect=lambda path:seed_data() if path.name=="main.csv" else history(path)):
            monitor.main()
        self.assertEqual(error.exception.code,2)
        actual = monitor.snapshot
        def read(*a,**kw):
            return actual(*a,clock=lambda:(self.now+timedelta(seconds=5)).timestamp(),**kw)
        def check():
            with patch("sys.argv",args),patch.object(monitor,"snapshot",read),patch("builtins.print") as out, \
                 patch.object(monitor,"read_history",side_effect=[seed_data(),reference_seed()]):
                self.assertEqual(monitor.main(),2)
                return json.loads(out.call_args.args[0])
        result = check()
        pin = result["reference_checkpoint"]
        self.assertEqual(parse_checkpoint(pin)["votes"][0],1)
        self.assertNotEqual(result["checkpoint"],pin)
        args.extend(["--expect-reference-checkpoint",pin])
        self.assertEqual(result,check())
        self.peer_votes.unlink()
        bad = check()
        self.assertNotIn("reference_checkpoint",bad)
        self.assertEqual(bad["venue_comparison"]["recorded_panels"]["status"],"UNVERIFIED")
