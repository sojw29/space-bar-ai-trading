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
from agents.paper_room_observer import encode, observe

if __package__:
    from . import test_paper_room_venues as venues
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, rss
else:
    import test_paper_room_venues as venues
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, rss


def reference_seed():
    rows = seed_data()
    rows[-54:] = completed_bars("BTCUSDT",lambda _:venues.reference_market(0),provider="okx",now=NOW)[-55:-1]
    return rows


class SharedDayTests(unittest.TestCase):
    @staticmethod
    def series(n, *, lag=0, issue=45, pad=0):
        times = [NOW+timedelta(minutes=5*i,seconds=lag) for i in range(-pad,n)]
        bars = [dict(timestamp_ms=int(t.timestamp()//300-1)*300000) for t in times]
        receipts = {i:(t,None) for i,t in enumerate(times)}
        runs = {k:{"bars":len(times)} for k in ("market","news")}
        report = {"_evidence":(bars,None,receipts),"poll_health":{"coverage_runs":runs}}
        forecasts = {i:(t+timedelta(seconds=issue),dict(votes=[
            {"probabilities":{}} for _ in range(3)])) for i,t in enumerate(times)}
        return report,forecasts

    def test_intersection_uses_latest_first_issue_and_earliest_last_receipt(self):
        a,b = self.series(289,pad=12),self.series(289,lag=10,issue=50)
        day = monitor.shared_day(*a,*b)
        self.assertEqual(day["bars"],289)
        self.assertEqual(day["elapsed_seconds"],86340)
        self.assertFalse(day["covered"] or day["used_for_screen"])
        self.assertEqual(day["primary"]["forecasts"],301)
        self.assertEqual(day["last_bar_ms"]-day["first_bar_ms"],86400000)
        for report,votes in (a,b):
            i = max(votes)
            receipts = report["_evidence"][2]
            t = NOW+timedelta(days=1,seconds=60)
            receipts[i] = t,None
            votes[i] = t+timedelta(seconds=2),votes[i][1]
        self.assertTrue(monitor.shared_day(*b,*a)["covered"])
        b[0]["_evidence"][2][288] = t-timedelta(microseconds=1),None
        self.assertEqual(monitor.shared_day(*a,*b)["elapsed_seconds"],86399)
        self.assertFalse(monitor.shared_day(*a,*b)["covered"])

    def test_incomplete_probabilities_and_pending_record_are_distinct(self):
        a,b = self.series(291),self.series(291)
        for votes,index in ((a[1],5),(b[1],5),(a[1],7)):
            votes[index][1]["votes"][1]["probabilities"] = None
        day = monitor.shared_day(*a,*b)
        self.assertEqual(day["complete_probability_bars"],289)
        self.assertTrue(day["covered"])
        del b[1][290]
        pending = monitor.shared_day(*a,*b)
        self.assertFalse(pending["covered"] or pending["reference"]["latest_recorded"])
        self.assertTrue(pending["primary"]["latest_recorded"])
        self.assertEqual(pending["last_bar_ms"],day["last_bar_ms"]-300000)
        self.assertEqual(pending["bars"],290)
        self.assertEqual(pending["complete_probability_bars"],288)
        del a[1][289]
        broken = monitor.shared_day(*a,*b)
        self.assertEqual(broken["bars"],0)
        self.assertIsNone(broken["first_bar_ms"])
        self.assertIsNone(broken["last_bar_ms"])

    def test_earlier_missing_vote_limits_coverage_outside_rolling_pairs(self):
        a,b = self.series(305),self.series(305)
        del b[1][16]
        day = monitor.shared_day(*a,*b)
        self.assertEqual(day["reference"]["forecasts"],288)
        self.assertEqual(day["bars"],288)
        self.assertFalse(day["covered"])
        b[0]["_evidence"][0][-1]["timestamp_ms"] += 300000
        with self.assertRaisesRegex(ValueError,"PANEL_WINDOW_MISMATCH"):
            monitor.shared_day(*a,*b)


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

    def test_news_failure_on_same_bar_retry_resets_the_shared_day(self):
        self.save()
        self.save(True)
        self.advance(1)
        self.save()
        self.save(True)
        self.assertEqual(self.panel()["shared_day"]["elapsed_seconds"],298)
        self.now += timedelta(seconds=4)
        event = observe(self.ref[0],provider="okx",clock=lambda:self.now,
                        market_fetch=lambda _:venues.reference_market(1),news_fetch=lambda name:rss(name,count=0))
        self.assertFalse(event["inserted"])
        with self.ref[1].open("a") as log:
            log.write(encode(event)+"\n")
        day = self.panel()["shared_day"]
        self.assertEqual(day["bars"],0)
        self.assertEqual(day["reference"],dict(market=2,news=0,forecasts=2,latest_recorded=True))
        self.assertEqual(self.panel(reverse=True)["shared_day"]["primary"],day["reference"])
        self.advance(2)
        self.save()
        self.save(True)
        self.assertEqual(self.panel()["shared_day"]["bars"],1)

    def test_backfill_and_a_gap_without_a_record_reset_the_shared_run(self):
        self.save()
        self.save(True)
        self.poll(1)
        self.save()
        self.advance(2)
        self.save()
        self.save(True)
        day = self.panel()["shared_day"]
        self.assertEqual(day["primary"]["market"],3)
        self.assertEqual(day["reference"]["market"],1)
        self.assertEqual(day["bars"],1)
        self.advance(3)
        self.save()
        day = self.panel()["shared_day"]
        self.assertFalse(day["reference"]["latest_recorded"])
        self.assertEqual(day["bars"],1)
        self.advance(4)
        self.save()
        self.save(True)
        day = self.panel()["shared_day"]
        self.assertEqual(day["reference"],dict(market=3,news=3,forecasts=1,latest_recorded=True))
        self.assertEqual(day["bars"],1)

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
