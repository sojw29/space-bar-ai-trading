from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from http.client import HTTPConnection
from itertools import product
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from agents import paper_room_monitor as cli
from agents.paper_room_checkpoint import parse_checkpoint, parse_reference_checkpoint
from agents.paper_room_monitor import server, snapshot
from agents.paper_room_observer import encode, observe
from agents.paper_room_venues import _indicator_evidence, _minimum_changes, _paired
if __package__:
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import okx
else:
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import okx


def reference_market(i):
    rows = market(i)["result"]["list"]
    for row in rows:
        row[1:5] = [value*1.01 for value in row[1:5]]
        row[5] = 1100
    return okx(rows)


class RuleRecountTests(unittest.TestCase):
    def test_volume_is_required_on_entry_and_all_shortest_ties_survive(self):
        all_up = dict(ATLAS="LONG",ORBIT="LONG",ECHO="LONG",PULSE="LONG",APEX=False)
        flat = dict(ATLAS="WAIT",ORBIT="WAIT",ECHO="WAIT",PULSE="WAIT",APEX=False)
        self.assertEqual(_minimum_changes(all_up,flat,"WAIT"),[["ORBIT"]])
        self.assertEqual(_minimum_changes(flat,all_up,"LONG"),
                         [["ATLAS","ORBIT","ECHO"],["ATLAS","ORBIT","PULSE"],["ORBIT","ECHO","PULSE"]])
        # A bearish verdict needs no separate volume confirmation.
        bearish = dict(ATLAS="SHORT",ORBIT="WAIT",ECHO="SHORT",PULSE="SHORT",APEX=False)
        self.assertEqual(_minimum_changes(dict(bearish,APEX=True,PULSE="WAIT"),bearish,"SHORT"),
                         [["PULSE","APEX"]])

    def test_indicators_stop_at_selected_signal_and_exclude_current_breakout(self):
        from agents.paper_room import LOOKBACK, replay
        rows = [{"timestamp_ms":(i+1)*300000,"open":100.+i,"high":102.+i,"low":99.+i,
                 "close":101.+i,"volume":2000.} for i in range(LOOKBACK+2)]
        rows[33]["high"] = 999.
        rows[54]["high"] = 888.
        rows[55]["low"] = 1.
        step = replay(rows,trace=True)["timeline"][0]
        stamp = rows[54]["timestamp_ms"]
        evidence = _indicator_evidence(stamp,rows,step,{"ATLAS","ORBIT","ECHO","PULSE","APEX"})
        self.assertEqual(evidence["open"],154.)
        self.assertEqual((evidence["low20"],evidence["high20"]),(133.,155.))
        self.assertAlmostEqual(evidence["momentum_pct"],100*(155/150-1))
        self.assertEqual((evidence["sma20"],evidence["sma50"]),(145.5,130.5))
        self.assertGreater(evidence["volatility_pct"],0)
        self.assertEqual(_indicator_evidence(stamp,rows,step,{"PULSE"}),
                         {"momentum_pct":evidence["momentum_pct"]})
        self.assertEqual(_indicator_evidence(stamp,rows[:55],step,{"ECHO"}),{"low20":133.,"high20":155.})

    def test_all_distinct_verdict_pairs_match_independent_recount(self):
        names = ("ATLAS","ORBIT","ECHO","PULSE","APEX")
        states = list(product(*([("LONG","WAIT","SHORT")]*4),[False,True]))
        def result(state):
            if not state[-1]:
                if state.count("SHORT")>=3 and "LONG" not in state:
                    return "SHORT"
                if state.count("LONG")>=3 and "SHORT" not in state and state[1]=="LONG":
                    return "LONG"
            return "WAIT"
        for left in states:
            for right in states:
                goal = result(right)
                if result(left)==goal:
                    continue
                winners = []
                for trial in product(*(set(pair) for pair in zip(left,right,strict=True))):
                    if result(trial)==goal:
                        winners.append(tuple(names[i] for i in range(5) if trial[i]!=left[i]))
                minimum = min(map(len,winners))
                expected = [w for w in winners if len(w)==minimum]
                got = _minimum_changes(dict(zip(names,left)),dict(zip(names,right)),goal)
                self.assertCountEqual([tuple(g) for g in got],expected,(left,right))


class VenueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.primary = (root/"primary.db",root/"primary.log")
        self.ref = (root/"ref.db",root/"ref.log")
        self.poll(0)
        self.poll(0,peer=True)

    def poll(self,i,*,peer=False,news=rss):
        db,log = self.ref if peer else self.primary
        self.now = NOW + timedelta(minutes=5*i)
        event = observe(db,provider="okx" if peer else "bybit",clock=lambda:self.now,news_fetch=news,
                        market_fetch=lambda _:reference_market(i) if peer else market(i))
        with log.open("a") as handle:
            handle.write(encode(event)+"\n")

    def view(self):
        return snapshot(self.primary[0],self.now.timestamp,poll_log=self.primary[1],reference=self.ref)

    def comparison(self):
        return self.view()["readiness"]["venue_comparison"]

    def test_compare_only_same_timestamp_and_keep_primary_identical(self):
        baseline = snapshot(self.primary[0],self.now.timestamp,poll_log=self.primary[1])
        with patch("socket.socket",side_effect=AssertionError("unexpected network request")):
            actual = self.view()
        check = actual["readiness"].pop("venue_comparison")
        self.assertEqual(actual,baseline)
        self.assertEqual(check["status"],"PAIRED")
        self.assertEqual(check["paired_bars"],1)
        self.assertEqual(check["excluded_bars"],0)
        self.assertAlmostEqual(check["difference_bps"],10000*(1/1.01-1))
        self.assertAlmostEqual(check["reference_close"],99.9*1.01)
        self.assertEqual(check["different_verdicts"],1)
        self.assertFalse(check["used_for_decisions"])
        self.assertFalse(check["orders_enabled"])
        self.poll(1)
        unmatched = self.comparison()
        self.assertEqual(unmatched["status"],"DIFFERENT_BARS")
        self.assertNotIn("news_overlap",unmatched)
        self.assertNotIn("paper_positions",unmatched)
        self.assertNotIn("difference_bps",unmatched)
        self.poll(2)
        self.poll(2,peer=True)
        paired = self.comparison()
        self.assertEqual((paired["paired_bars"],paired["excluded_bars"]),(2,1))
        self.assertEqual(paired["paper_positions"]["primary_only"],1)
        self.assertEqual(paired["news_overlap"]["matching_lists"],2)
        self.now += timedelta(minutes=5)
        self.assertEqual(self.comparison()["status"],"PRIMARY_STALE")
        self.assertNotIn("reference_close",self.comparison())
        self.assertNotIn("news_overlap",self.comparison())
        self.assertNotIn("paper_positions",self.comparison())

    def test_pending_entry_is_flat_until_fill_and_earlier_difference_is_retained(self):
        initial = self.comparison()
        book = initial["paper_positions"]
        self.assertEqual(book["both_flat"],1)
        self.assertEqual(book["different_intents"],1)
        self.assertEqual(book["different_intents_on_agreement"],0)
        self.assertEqual(book["last_intent_difference"],dict(bar_open_ms=initial["bar_open_ms"],
                                                            **book["latest"]))
        self.assertEqual(book["latest"]["primary"],dict(holding=False,next_side="BUY",
                         verdict="LONG",reason="CONFIRMED_LONG"))
        self.assertIsNone(book["latest"]["reference"]["next_side"])
        self.poll(1)
        self.poll(1,peer=True)
        later = self.comparison()["paper_positions"]
        self.assertEqual(later["primary_only"],1)
        self.assertEqual(later["last_intent_difference"],book["last_intent_difference"])
        self.assertEqual(later["latest"]["primary"],dict(holding=True,next_side=None,
                         verdict="WAIT",reason="HOLD"))
        self.assertFalse(later["latest"]["reference"]["holding"])

    def test_same_verdict_can_produce_a_time_exit_in_only_one_book(self):
        for i in range(1,14):
            self.poll(i)
            self.poll(i,peer=True)
        data = self.comparison()
        book = data["paper_positions"]
        self.assertEqual((book["both_flat"],book["both_long"],book["primary_only"],
                          book["reference_only"]),(2,0,12,0))
        self.assertEqual((book["different_intents"],book["different_intents_on_agreement"]),(2,1))
        last = book["last_intent_difference"]
        self.assertEqual(last["bar_open_ms"],data["bar_open_ms"]-300000)
        self.assertNotEqual(last["bar_open_ms"],data["last_disagreement"]["bar_open_ms"])
        self.assertEqual(last["primary"],dict(holding=True,next_side="SELL",
                         verdict="WAIT",reason="TIME_LIMIT"))
        self.assertEqual(last["reference"]["verdict"],"WAIT")
        self.assertIsNone(last["reference"]["next_side"])
        self.assertFalse(book["latest"]["primary"]["holding"])
        reverse = snapshot(self.ref[0],self.now.timestamp,poll_log=self.ref[1],reference=self.primary)
        other = reverse["readiness"]["venue_comparison"]["paper_positions"]
        self.assertEqual((other["primary_only"],other["reference_only"]),(0,12))
        self.assertEqual(other["last_intent_difference"],dict(bar_open_ms=last["bar_open_ms"],
                         primary=last["reference"],reference=last["primary"]))

    def test_different_quantities_and_exit_reasons_with_the_same_side_still_agree(self):
        from agents.paper_room import LOOKBACK
        bars = [{"timestamp_ms":i*300000,"close":100.} for i in range(LOOKBACK)]
        def report(name,quantity,reason):
            step = dict(meeting={"verdict":"WAIT"},quantity=quantity,reason=reason,
                        next_intent={"side":"SELL","quantity":quantity})
            return {"source":name,"_evidence":(bars,[step],{LOOKBACK-1:None}),
                    "poll_health":{"last_poll_utc":NOW.isoformat(),"market_status":"OK"}}
        paired = _paired(report("a",1,"STOP"),report("b",2,"TIME_LIMIT"),NOW.timestamp())
        book = paired["paper_positions"]
        self.assertEqual(book["both_long"],1)
        self.assertEqual(book["different_intents"],0)
        self.assertIsNone(book["last_intent_difference"])
        self.assertNotIn("quantity",encode(book))

    def test_compare_committed_headlines_without_order_or_publication_claim(self):
        def changed_time(source):
            offset = 30 if source=="coindesk" else 10
            return rss(source,published=NOW-timedelta(seconds=offset))
        self.poll(1)
        self.poll(1,peer=True,news=changed_time)
        result = self.comparison()["news_overlap"]
        self.assertEqual(result["matching_lists"],2)
        self.assertEqual(result["different_lists"],0)
        self.assertIsNone(result["last_difference_ms"])
        self.assertEqual(result["latest"]["matching_btc"],2)
        self.poll(2)
        self.poll(2,peer=True,news=lambda s:rss(s,title="Private reference title") if s=="coindesk" else rss(s))
        check = self.comparison()
        data = check["news_overlap"]
        self.assertNotIn("Private reference title",encode(check))
        self.assertNotIn("article_id",encode(check))
        self.assertEqual(data["last_difference_ms"],check["bar_open_ms"])
        self.assertEqual((data["matching_lists"],data["different_lists"],data["different_btc_lists"]),(2,1,1))
        self.assertEqual(data["different_healthy_sources"],0)
        self.assertEqual(data["latest"],dict(matching=1,different_titles=1,primary_only=0,reference_only=0,
                                              primary_btc=2,reference_btc=1,matching_btc=1))
        self.poll(3)
        self.poll(3,peer=True)
        later = self.comparison()["news_overlap"]
        self.assertEqual(later["last_difference_ms"],check["bar_open_ms"])
        self.assertEqual(later["latest"]["matching"],2)

    def test_sole_backup_empty_and_asymmetric_coverage(self):
        def backup(source):
            if source!="theblock":
                raise OSError("offline")
            return rss(source,title="Market update").replace(b"theblock.com",b"theblock.co")
        def empty(source):
            return rss(source,count=0)
        for i,feed in ((1,backup),(2,empty)):
            self.poll(i,news=feed)
            self.poll(i,peer=True,news=feed)
        result = self.comparison()["news_overlap"]
        self.assertEqual(result["both_empty"],1)
        self.assertEqual(result["matching_lists"],2)
        self.assertEqual(result["different_lists"],0)
        self.assertEqual(result["both_backup_only"],1)
        self.assertEqual(result["both_covered"],2)
        self.poll(3,news=backup)
        self.poll(3,peer=True)
        report = self.comparison()["news_overlap"]
        self.assertEqual(report["both_covered"],3)
        self.assertEqual(report["different_healthy_sources"],1)
        self.assertEqual(report["different_lists"],1)
        self.assertEqual(report["latest"]["primary_only"],1)
        self.assertEqual(report["latest"]["reference_only"],2)
        reverse = snapshot(self.ref[0],self.now.timestamp,poll_log=self.ref[1],reference=self.primary)
        other = reverse["readiness"]["venue_comparison"]["news_overlap"]
        for key in ("only","btc"):
            self.assertEqual(other["latest"]["primary_"+key],report["latest"]["reference_"+key])
            self.assertEqual(other["latest"]["reference_"+key],report["latest"]["primary_"+key])
        # A same-slot retry can change poll health, never the committed lists.
        self.poll(3,news=empty)
        self.assertEqual(self.comparison()["news_overlap"],report)

    def test_non_btc_difference_and_partial_stories_do_not_imply_coverage(self):
        def partial(source):
            if source!="coindesk":
                raise OSError("offline")
            return rss(source,title="Market update").replace(b"</channel>",b"<item/></channel>")
        self.poll(1,news=partial)
        self.poll(1,peer=True,news=lambda source:rss(source,count=0))
        report = self.comparison()["news_overlap"]
        self.assertEqual(report["both_covered"],1)
        self.assertEqual(report["different_healthy_sources"],0)
        self.assertEqual(report["different_lists"],1)
        self.assertEqual(report["different_btc_lists"],0)
        self.assertEqual(report["latest"]["primary_only"],1)

    def test_last_disagreement_belongs_to_its_original_meeting_in_both_directions(self):
        first = self.comparison()
        detail = first["last_disagreement"]
        self.assertEqual(detail["bar_open_ms"],first["bar_open_ms"])
        self.assertEqual(first["earlier_disagreements"],[])
        self.assertEqual(detail["minimum_changes"],dict(to_reference=[["ORBIT"]],to_primary=[["ORBIT"]]))
        self.assertAlmostEqual(detail["indicators"]["primary"]["open"],99.89)
        self.assertAlmostEqual(detail["indicators"]["reference"]["open"],99.89*1.01)
        self.assertEqual(detail["primary"],dict(close=99.9,verdict="LONG",review="CONSENSUS",
                         long_votes=4,short_votes=0,risk_veto=False,volume_ratio=1.8182))
        self.assertEqual(detail["reference"],dict(close=99.9*1.01,verdict="WAIT",review="VOLUME_UNCONFIRMED",
                         long_votes=3,short_votes=0,risk_veto=False,volume_ratio=1.0))
        self.assertEqual(detail["vote_differences"],[dict(agent="ORBIT",primary="LONG",reference="WAIT")])
        self.poll(1)
        self.assertNotIn("last_disagreement",self.comparison())
        self.poll(1,peer=True)
        later = self.comparison()
        self.assertEqual(later["primary_verdict"],later["reference_verdict"])
        self.assertEqual(later["last_disagreement"],detail)
        reverse = snapshot(self.ref[0],self.now.timestamp,poll_log=self.ref[1],reference=self.primary)
        other = reverse["readiness"]["venue_comparison"]["last_disagreement"]
        self.assertEqual((other["primary"],other["reference"]),(detail["reference"],detail["primary"]))
        self.assertEqual(other["vote_differences"],[dict(agent="ORBIT",primary="WAIT",reference="LONG")])
        self.now += timedelta(minutes=5)
        self.assertNotIn("last_disagreement",self.comparison())

    def test_most_recent_direct_disagreement_can_be_a_veto_with_identical_votes(self):
        from agents.paper_room import LOOKBACK
        from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
        first = LOOKBACK-1
        bars = [{"timestamp_ms":i*INTERVAL_MS,"close":100.} for i in range(first+4)]
        steps = [self.view()["monitor"]["latest"]]*4
        peer = deepcopy(steps[0])
        meeting = peer["meeting"]
        meeting.update(verdict="WAIT",review="VOLATILITY_VETO")
        meeting["analysis"]["agents"].reverse()
        meeting["analysis"]["commander"].update(risk_veto=True,decision="WAIT")
        indices = dict.fromkeys(range(first,first+4))
        direct = dict(indices)
        del direct[first+2]
        report = _paired({"source":"primary","_evidence":(bars,steps,indices)},
                         {"source":"other","_evidence":(bars,[peer,peer,peer,steps[-1]],direct),
                          "poll_health":{"last_poll_utc":NOW.isoformat(),"market_status":"OK"}},NOW.timestamp())
        self.assertEqual((report["different_verdicts"],report["excluded_bars"]),(2,1))
        detail = report["last_disagreement"]
        self.assertEqual(detail["bar_open_ms"],bars[first+1]["timestamp_ms"])
        self.assertEqual(detail["vote_differences"],[])
        self.assertEqual(detail["minimum_changes"],dict(to_reference=[["APEX"]],to_primary=[["APEX"]]))
        earlier, = report["earlier_disagreements"]
        self.assertEqual(earlier,dict(detail,bar_open_ms=bars[first]["timestamp_ms"]))
        self.assertTrue(detail["reference"]["risk_veto"])
        self.assertFalse(detail["primary"]["risk_veto"])

    def test_same_venue_future_time_or_unreadable_reference_cannot_supply_prices(self):
        with self.assertRaisesRegex(ValueError,"REFERENCE_REQUIRES_POLL_LOG"):
            snapshot(self.primary[0],self.now.timestamp,reference=self.ref)
        self.poll(1,peer=True)
        self.now = NOW
        for ref in (self.ref,self.primary,(self.ref[0],self.primary[1]),(self.ref[0].with_suffix(".absent"),self.ref[1])):
            result = snapshot(self.primary[0],self.now.timestamp,poll_log=self.primary[1],reference=ref)
            self.assertTrue(result["reconciled"])
            self.assertEqual(result["readiness"]["venue_comparison"],
                             {"status":"UNVERIFIED","orders_enabled":False,"used_for_decisions":False})

    def test_reference_change_in_flight_hides_only_comparison(self):
        def replace_log(*args):
            log = self.ref[1]
            original = log.read_bytes()
            log.rename(log.with_suffix(".bak"))
            log.write_bytes(original)
            return _paired(*args)
        with patch("agents.paper_room_venues._paired",replace_log):
            report = self.view()
        self.assertTrue(report["reconciled"])
        self.assertEqual(report["readiness"]["venue_comparison"]["status"],"UNVERIFIED")
        self.assertEqual(self.comparison()["status"],"PAIRED")

    def test_reference_failure_after_comparison_discards_only_peer_result(self):
        from agents.paper_room_checks import assess
        self.now += timedelta(seconds=1)

        def fail_after_comparison(*args):
            result = assess(*args)
            with self.ref[1].open("a") as stream:
                stream.write(encode({"poll_utc":self.now.isoformat(),"error":"NETWORK_TIMEOUT",
                                     "orders_enabled":False,"strategy_approved":False})+"\n")
            return result

        with patch("agents.paper_room_monitor.assess",fail_after_comparison):
            report = self.view()
        self.assertTrue(report["reconciled"])
        self.assertFalse(report["stale"])
        self.assertEqual(report["readiness"]["venue_comparison"],
                         {"status":"UNVERIFIED","orders_enabled":False,"used_for_decisions":False})
        self.assertEqual(self.comparison()["status"],"REFERENCE_FAILED")

    def reader(self, pin=None, **options):
        httpd,token = server(self.primary[0],poll_log=self.primary[1],reference=self.ref,
                             clock=lambda:self.now.timestamp(),reference_checkpoint=pin,**options)
        thread = Thread(target=httpd.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join,5)
        self.addCleanup(httpd.shutdown)
        def read():
            client = HTTPConnection(*httpd.server_address,timeout=3)
            try:
                client.request("GET","/api/room",headers={"Authorization":"Bearer "+token})
                response = client.getresponse()
                self.assertEqual(response.status,200)
                raw = response.read()
                self.assertNotIn(b"_evidence",raw)
                self.assertNotIn(b"_poll_timeline",raw)
                self.assertNotIn(b"ref1.",raw)
                self.assertNotIn(b"sb1.",raw)
                self.assertNotIn(b"reference_checkpoint",raw)
                result = json.loads(raw)
                self.assertTrue(result["reconciled"])
                self.assertFalse(result["orders_enabled"])
                return result["readiness"]["venue_comparison"]
            finally:
                client.close()
        return read

    def test_failed_reference_poll_stays_pinned_across_http_retries(self):
        self.now += timedelta(seconds=1)
        read = self.reader()
        self.assertEqual(read()["status"],"PAIRED")
        log = self.ref[1]
        old = log.read_bytes()
        failure = encode({"poll_utc":self.now.isoformat(),"error":"NETWORK_TIMEOUT",
                          "orders_enabled":False,"strategy_approved":False})
        log.write_bytes(old+failure.encode()+b"\n")
        self.assertEqual(read()["status"],"REFERENCE_FAILED")
        log.write_bytes(old)
        self.assertEqual(read()["status"],"UNVERIFIED")
        log.write_bytes(old+failure.encode()+b"\n")
        self.assertEqual(read()["status"],"REFERENCE_FAILED")

    def check(self, pin=None):
        argv = ["monitor",str(self.primary[0]),"--check","--poll-log",str(self.primary[1]),
                "--reference",*map(str,self.ref)]
        if pin is not None:
            argv.extend(["--expect-reference-checkpoint",pin])
        def review(*args,**kwargs):
            return snapshot(*args,clock=self.now.timestamp,**kwargs)
        with patch("sys.argv",argv),patch.object(cli,"snapshot",review),patch("builtins.print") as out:
            self.assertEqual(cli.main(),2)
            return json.loads(out.call_args.args[0])

    def test_reference_pin_covers_only_audited_market_histories(self):
        report = self.check()
        self.assertNotIn("checkpoint",report)
        pin = report.pop("reference_checkpoint")
        self.assertEqual(report,self.view()["readiness"])
        state = parse_reference_checkpoint(pin)
        line = self.ref[1].read_bytes()
        digest = sha256(encode(json.loads(line)["snapshot"]).encode()).hexdigest()
        self.assertEqual(state,{"polls":(1,sha256(line).digest()),
                                "observations":(1,sha256(digest.encode()).digest())})
        self.poll(1)
        different = self.check(pin)
        self.assertEqual(different["venue_comparison"]["status"],"DIFFERENT_BARS")
        self.assertEqual(different["reference_checkpoint"],pin)
        self.poll(1,peer=True)
        extended = self.check(pin)
        self.assertEqual(extended["venue_comparison"]["status"],"PAIRED")
        self.assertNotEqual(extended["reference_checkpoint"],pin)
        self.now += timedelta(minutes=5)
        stale = self.check(pin)
        self.assertEqual(stale["venue_comparison"]["status"],"PRIMARY_STALE")
        self.assertEqual(stale["reference_checkpoint"],extended["reference_checkpoint"])

    def test_reference_restart_withholds_removed_failure_and_recovers(self):
        old = self.ref[1].read_bytes()
        original = self.check()
        self.now += timedelta(seconds=1)
        failed = encode(dict(poll_utc=self.now.isoformat(),error="NETWORK_TIMEOUT",
                             orders_enabled=False,strategy_approved=False))
        full = old+failed.encode()+b"\n"
        self.ref[1].write_bytes(full)
        report = self.check(original["reference_checkpoint"])
        self.assertEqual(report["venue_comparison"]["status"],"REFERENCE_FAILED")
        pin = report["reference_checkpoint"]
        self.assertEqual(parse_reference_checkpoint(pin)["polls"],(2,sha256(full).digest()))
        self.ref[1].write_bytes(old)
        read = self.reader(pin)
        self.assertEqual(read()["status"],"UNVERIFIED")
        self.ref[1].write_bytes(full.replace(b"NETWORK_TIMEOUT",b"CONNECTION_FAILED"))
        rejected = self.check(pin)
        self.assertEqual(rejected.pop("venue_comparison")["status"],"UNVERIFIED")
        self.assertNotIn("reference_checkpoint",rejected)
        self.assertEqual(rejected,snapshot(self.primary[0],self.now.timestamp,poll_log=self.primary[1])["readiness"])
        self.assertEqual(read()["status"],"UNVERIFIED")
        self.ref[1].write_bytes(full)
        self.assertEqual(read()["status"],"REFERENCE_FAILED")
        self.now += timedelta(seconds=1)
        retry = dict(json.loads(old),inserted=False,poll_utc=self.now.isoformat())
        self.ref[1].write_bytes(full+encode(retry).encode()+b"\n")
        self.assertEqual(read()["status"],"PAIRED")
        self.ref[1].write_bytes(full)
        self.assertEqual(read()["status"],"UNVERIFIED")

    def test_changed_reference_root_withholds_only_the_comparison(self):
        baseline = self.check()
        pin = baseline.pop("reference_checkpoint")
        baseline.pop("venue_comparison")
        for field in (2,4):
            parts = pin.split(".")
            parts[field] = ("1" if parts[field][0]=="0" else "0")+parts[field][1:]
            result = self.check(".".join(parts))
            self.assertEqual(result.pop("venue_comparison")["status"],"UNVERIFIED")
            self.assertEqual(result,baseline)

    def test_invalid_reference_pins_never_start_unpinned(self):
        pin = self.check()["reference_checkpoint"]
        with self.assertRaisesRegex(ValueError,"INVALID_SESSION_CHECKPOINT"):
            parse_checkpoint(pin)
        for bad in ("",pin+"\n",pin.upper(),pin.replace("ref1.","sb1."),pin+".1."+"0"*64,
                    pin.replace(".1.",".0.",1),pin.replace(".1.",".2.",1),
                    pin.replace(".1.",".10001."),".40001.".join(pin.rsplit(".1.",1))):
            with self.subTest(length=len(bad)),self.assertRaisesRegex(ValueError,"INVALID_REFERENCE_CHECKPOINT"):
                server(self.primary[0],poll_log=self.primary[1],reference=self.ref,reference_checkpoint=bad)
        with self.assertRaisesRegex(ValueError,"REFERENCE_CHECKPOINT_REQUIRES_REFERENCE"):
            server(self.primary[0],poll_log=self.primary[1],reference_checkpoint=pin)
        with patch("sys.argv",["monitor",str(self.primary[0]),"--expect-reference-checkpoint",pin]), \
             patch("sys.stderr"),patch.object(cli,"server") as start,self.assertRaises(SystemExit):
            cli.main()
        start.assert_not_called()

    def test_failed_final_watch_cannot_export_a_reference_checkpoint(self):
        from agents.paper_room_checks import assess
        pin = self.check()["reference_checkpoint"]
        def change(*args):
            with self.ref[1].open("ab") as out:
                out.write(b"partial")
            return assess(*args)
        with patch.object(cli,"assess",change):
            changed = self.check(pin)
        self.assertEqual(changed["venue_comparison"]["status"],"UNVERIFIED")
        self.assertNotIn("reference_checkpoint",changed)

    def test_last_day_limits_history_and_excludes_unobserved_candles(self):
        from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
        from agents.paper_room import LOOKBACK
        first = LOOKBACK-1
        bars = [{"timestamp_ms":i*INTERVAL_MS,"close":100.} for i in range(first+290)]
        peer = [dict(bar) for bar in bars]
        peer[first]["close"] = peer[first+17]["close"] = 120.
        steps = [{"meeting":{"verdict":"WAIT"},"quantity":0,"next_intent":None,"reason":"NO_CONSENSUS"}]*290
        receipts = dict.fromkeys(range(first,len(bars)))
        direct = dict(receipts)
        del direct[first+17]
        other_steps = steps.copy()
        other_steps[0] = other_steps[17] = dict(steps[0],meeting={"verdict":"SHORT"},
                                              quantity=1,next_intent={"side":"SELL"})
        sample = (frozenset({"coindesk"}),{1:"title"},set())
        left = {bar["timestamp_ms"]:sample for bar in bars[first+2:]}
        right = dict(left)
        del right[bars[first+17]["timestamp_ms"]]
        report = _paired({"source":"primary","_evidence":(bars,steps,receipts)},
                         {"source":"other","_evidence":(peer,other_steps,direct),
                          "poll_health":{"last_poll_utc":NOW.isoformat(),"market_status":"OK"}},
                         NOW.timestamp(),(left,right))
        self.assertEqual(report["news_overlap"]["matching_lists"],287)
        self.assertEqual(report["paired_bars"],287)
        self.assertEqual(report["excluded_bars"],1)
        self.assertEqual(report["max_absolute_bps"],0.)
        self.assertEqual(report["different_verdicts"],0)
        self.assertIsNone(report["last_disagreement"])
        self.assertEqual(report["earlier_disagreements"],[])
        self.assertEqual(report["paper_positions"]["both_flat"],287)
        self.assertIsNone(report["paper_positions"]["last_intent_difference"])
