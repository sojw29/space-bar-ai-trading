from contextlib import closing, contextmanager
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

    def test_timing_uses_all_original_issues_without_inventing_missing_records(self):
        self.save()
        start = self.read()["latest_bar_open_ms"]
        self.poll(1)
        self.now += timedelta(seconds=289,microseconds=999999)
        self.save()
        self.poll(2)  # Observed but skipped, then two backfilled candles.
        self.poll(5)
        self.now += timedelta(seconds=12,microseconds=345678)
        self.save()
        self.now += timedelta(seconds=3)
        self.assertFalse(self.save())
        self.poll(6)  # Still awaiting a forecast.
        result = self.read()
        timing = result["forecast_timing"]
        self.assertEqual(timing["samples"],3)
        self.assertEqual(timing["latest"],{"signal_ms":start+5*300000,
            "close_to_observation_us":10000000,"observation_to_issue_us":12345678,
            "elapsed_us":22345678,"remaining_us":277654322})
        self.assertEqual(timing["tightest"],{"signal_ms":start+300000,
            "close_to_observation_us":10000000,"observation_to_issue_us":289999999,
            "elapsed_us":299999999,"remaining_us":1})
        self.assertEqual(timing["p95_elapsed_us"],299999999)
        delayed = result["delayed"]
        self.assertEqual([delayed[k] for k in ("market_gaps","missing_records","awaiting_record")],[2,1,1])
        view = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        self.assertEqual(view["readiness"]["forecast_timing"],timing)

    def test_timing_percentile_and_earliest_equal_margin(self):
        for i in range(21):
            if i:
                self.poll(i)
            self.now += timedelta(seconds=min(i,19))
            self.save()
            if i==19:
                timing = self.read()["forecast_timing"]
                self.assertEqual(timing["p95_elapsed_us"],28000000)
        final = self.read()["forecast_timing"]
        self.assertEqual(final["p95_elapsed_us"],29000000)
        self.assertEqual(final["tightest"],timing["latest"])
        self.assertEqual(final["latest"]["signal_ms"],timing["latest"]["signal_ms"]+300000)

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
        self.assertEqual(report["contributions"]["decisions"],{"DISAGREEMENT":8})
        self.assertIsNone(report["contributions"]["mean_probability_brier"])
        self.assertIsNone(report["agents"]["ATLAS"]["brier"])
        self.poll(8)
        report = self.read()
        self.assertEqual((report["pending"],report["matured"]),(1,1))
        self.assertEqual(report["agents"]["ATLAS"]["correct_direction"],1)
        self.assertEqual(report["agents"]["ORBIT"]["correct_direction"],0)
        self.assertEqual(report["agents"]["ECHO"]["directional"],0)
        self.assertIsNone(report["agents"]["ATLAS"]["frequency_brier"])
        self.assertIsNone(report["reference"])
        fit, = report["fit_scores"]
        self.assertEqual(fit["training_sha256"],report["training_sha256"])
        self.assertEqual(report["contributions"]["scored"],1)
        self.assertEqual(report["gain_uncertainty"]["status"],"NO_REFERENCE")
        self.assertIsNone(report["contributions"]["frequency_brier"])
        for key in ("agents","matured","recorded","class_counts","pending","contributions"):
            self.assertEqual(fit[key],report[key])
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
        self.assertEqual(report["contributions"]["scored"],0)
        self.assertEqual(report["gain_uncertainty"]["status"],"MISSING_WINDOWS")
        self.assertEqual(sum(report["contributions"]["decisions"].values()),2)
        fit, = report["fit_scores"]
        self.assertEqual((fit["gap"],fit["missing"],fit["matured"]),(1,1,0))
        self.assertIsNone(fit["agents"]["ATLAS"]["brier"])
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
        self.assertEqual(status["fit_scores"][0]["awaiting_record"],1)
        self.assertEqual(status["missing"],0)
        self.now += timedelta(minutes=5)
        self.assertEqual(self.read()["missing"],1)

    def test_deadline_during_replay_matches_fresh_read_on_and_off_score_grid(self):
        from agents.paper_room_forward_votes import _verify
        self.save()
        for i in range(1,8):
            self.poll(i)
            if i in (1,7):
                end = self.now + timedelta(seconds=290)
                before = end - timedelta(microseconds=1)
                early = inspect(*self.args,clock=lambda:before)
                self.assertEqual(early["delayed"]["awaiting_record"],1)
                self.assertEqual(early["awaiting_record"],int(i==7))
                expected = inspect(*self.args,clock=lambda:end)
                journal = self.journal.read_bytes()
                with patch("agents.paper_room_forward_votes._verify",wraps=_verify) as verify:
                    late = inspect(*self.args,clock=iter([before,end]).__next__)
                    self.assertEqual(verify.call_count,1)
                self.assertEqual(late,expected)
                self.assertEqual(late["checkpoint"],early["checkpoint"])
                self.assertEqual(late["delayed"]["missing_records"],1)
                self.assertEqual(late["missing"],int(i==7))
                self.assertEqual(late["fit_scores"][0]["missing"],late["missing"])
                self.assertEqual(late["pending"],early["pending"])
                self.assertEqual(late["agents"],early["agents"])
                with patch("agents.paper_room_forward_votes._verify",wraps=_verify) as verify:
                    ticks = iter([before.timestamp(),end.timestamp()])
                    report = snapshot(self.db,ticks.__next__,self.advisor,self.log,self.journal)
                    self.assertEqual(verify.call_count,1)
                self.assertTrue(report["stale"])
                self.assertEqual(report["readiness"]["checks"]["execution"],"GAPS")
                self.assertEqual(report["readiness"]["forecast_counts"]["missing"],late["missing"])
                self.assertEqual(report["monitor"]["forward_votes"],
                                 {k:v for k,v in expected.items() if k!="checkpoint"})
                self.assertEqual(self.journal.read_bytes(),journal)
            self.save()

    def test_final_inspection_clock_cannot_hide_a_new_record_or_move_backwards(self):
        self.save()
        self.poll(1)
        with self.assertRaisesRegex(ValueError,"FORECAST_CLOCK_ROLLBACK"):
            inspect(*self.args,clock=iter([self.now,self.now-timedelta(seconds=1)]).__next__)
        readings = 0
        def clock():
            nonlocal readings
            readings += 1
            if readings==2:
                self.assertTrue(self.save())
            return self.now
        with self.assertRaisesRegex(ValueError,"VOTE_INPUT_CHANGED"):
            inspect(*self.args,clock=clock)
        self.assertEqual(self.read()["recorded"],2)

    def test_poll_failure_before_deadline_does_not_close_the_recording_window(self):
        self.save()
        self.poll(1)
        self.now += timedelta(seconds=1)
        self.failure(self.now)
        result = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        self.assertTrue(result["stale"])
        self.assertEqual(result["readiness"]["checks"]["execution"],"AWAITING_RECORD")
        self.assertEqual(result["readiness"]["delayed"]["missing_records"],0)
        self.now += timedelta(seconds=1)
        self.duplicate(self.now,1)
        self.assertTrue(self.save())
        self.assertEqual(self.read()["delayed"]["missing_records"],0)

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

    def test_checkpoint_allows_only_extension_and_duplicate_after_restart(self):
        from agents.paper_room_checkpoint import SessionPrefix,encode_checkpoint,parse_checkpoint
        self.save()
        pin=self.read()["checkpoint"]
        prefix=SessionPrefix(parse_checkpoint(pin))
        self.assertFalse(record(*self.args,clock=lambda:self.now,prefix=prefix))
        self.assertEqual(encode_checkpoint(prefix.checkpoint()),pin)
        self.poll(1)
        prefix=SessionPrefix(parse_checkpoint(pin))
        self.assertTrue(record(*self.args,clock=lambda:self.now,prefix=prefix))
        verified=inspect(*self.args,clock=lambda:self.now,checkpoint=pin)
        self.assertEqual(verified["recorded"],2)
        self.assertEqual(encode_checkpoint(prefix.checkpoint()),verified["checkpoint"])
        self.assertNotEqual(pin,verified["checkpoint"])

    def test_consistent_older_backup_cannot_replace_the_entire_session(self):
        from agents.paper_room_checkpoint import SessionPrefix,parse_checkpoint
        self.save()
        paths=(self.db,self.log,self.journal)
        initial=[p.read_bytes() for p in paths]
        self.poll(1)
        self.save()
        pin=self.read()["checkpoint"]
        for p,data in zip(paths,initial):
            p.write_bytes(data)
        self.assertEqual(self.read()["recorded"],1)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            record(*self.args,clock=lambda:self.now,prefix=SessionPrefix(parse_checkpoint(pin)))
        with self.assertRaisesRegex(ValueError,"HISTORY_SHORTENED"):
            inspect(*self.args,clock=lambda:self.now,checkpoint=pin)
        self.assertEqual(initial,[p.read_bytes() for p in paths])

    def test_pin_rejects_valid_log_reformat_and_missing_or_reissued_journal(self):
        from agents.paper_room_checkpoint import SessionPrefix,parse_checkpoint
        self.save()
        pin=self.read()["checkpoint"]
        def resume():
            return record(*self.args,clock=lambda:self.now,prefix=SessionPrefix(parse_checkpoint(pin)))
        raw=self.log.read_bytes()
        self.log.write_bytes(b" "+raw)
        self.assertEqual(self.read()["recorded"],1)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
            resume()
        self.log.write_bytes(raw)
        self.journal.unlink()
        with self.assertRaises(sqlite3.OperationalError):
            resume()
        self.assertFalse(self.journal.exists())
        self.now+=timedelta(seconds=1)
        self.save()
        self.poll(1)
        with self.assertRaisesRegex(ValueError,"VOTE_HISTORY_CHANGED"):
            resume()
        self.assertEqual(self.read()["recorded"],1)

    def test_malformed_checkpoint_never_defaults_to_unpinned(self):
        from agents.paper_room_checkpoint import parse_checkpoint
        self.save()
        pin=self.read()["checkpoint"]
        for bad in ("",pin+"\n",pin.upper(),pin[1:],pin.replace("sb1.1.","sb1.0."),
                    pin.replace("sb1.1.","sb1.2."),pin.replace("sb1.1.","sb1.10001.")):
            with self.assertRaisesRegex(ValueError,"INVALID_SESSION_CHECKPOINT"):
                parse_checkpoint(bad)

    def run_recorder(self, sleep, *flags, emit=None):
        from agents import paper_room_forward_votes as cli
        events=[]
        def output(value,**kwargs):
            events.append(json.loads(value))
            if emit:
                emit(len(events))
        argv=["cli","record",str(self.db),str(self.log),str(self.journal),"unused",*flags]
        with patch("sys.argv",argv),patch.object(cli,"read_history",return_value=[]), \
             patch.object(cli,"load_advisory",return_value=self.advisor),patch.object(cli,"utc_now",lambda:self.now), \
             patch.object(cli.time,"sleep",sleep),patch("builtins.print",output), \
             patch("socket.socket",side_effect=AssertionError("network")):
            return cli.main(),events

    def test_delayed_output_and_late_observation_do_not_skip_a_sample(self):
        waits=[]
        def emit(n):
            if n==1:
                self.now=NOW+timedelta(seconds=320)  # Next slot, 30s past its open.
        def advance(seconds):
            waits.append(seconds)
            target=self.now+timedelta(seconds=seconds)
            if len(waits)==2:
                self.now=target-timedelta(seconds=1)
                item=observe(self.db,provider="bybit",market_fetch=lambda _:market(1),
                             news_fetch=rss,clock=lambda:self.now)
                with self.log.open("a") as out:
                    out.write(encode(item)+"\n")
            elif len(waits)==3:
                self.poll(2)
            self.now=target
        status,events=self.run_recorder(advance,"--samples","3","--wait-for-poll",emit=emit)
        self.assertEqual(waits,[30,10,290])
        self.assertEqual(status,0)
        self.assertEqual([e["status"] for e in events],["RECORDED"]*3)
        self.assertEqual([e.get("waited_for_poll",False) for e in events],[False,True,False])
        report=self.read()
        self.assertEqual(report["recorded"],3)
        self.assertEqual(report["delayed"]["missing_records"],0)
        self.assertEqual(report["checkpoint"],events[-1]["checkpoint"])
        self.assertEqual(report["forecast_timing"]["tightest"]["elapsed_us"],70000000)

    def test_wait_is_opt_in_bounded_and_never_retries_a_failed_market(self):
        self.now=NOW+timedelta(minutes=5)
        def reject(_):
            self.fail("unexpected second read")
        def advance(seconds):
            self.now+=timedelta(seconds=seconds)
        original=self.now
        self.assertEqual(self.run_recorder(reject)[0],1)
        status,events=self.run_recorder(advance,"--wait-for-poll")
        self.assertEqual(self.now,original+timedelta(seconds=10))
        self.assertEqual((status,events[0]["status"]),(1,"UNVERIFIED"))
        self.assertTrue(events[0]["waited_for_poll"])
        self.assertNotIn("checkpoint",events[0])
        self.now=original+timedelta(seconds=300)
        self.assertEqual(self.run_recorder(reject,"--wait-for-poll")[0],1)
        self.now=original
        self.failure(self.now)
        self.assertEqual(self.run_recorder(reject,"--wait-for-poll")[0],1)
        self.assertFalse(self.journal.exists())

    def test_no_forecast_after_wait_crosses_boundary_or_clock_rolls_back(self):
        from agents import paper_room_forward_votes as cli
        self.now=NOW+timedelta(seconds=580)  # Exactly ten seconds remain.
        with patch.object(cli,"record",wraps=record) as reads:
            self.assertEqual(self.run_recorder(lambda _:self.fail("late"),"--wait-for-poll")[0],1)
            for seconds in (-1,9,290,300):
                self.now=NOW+timedelta(minutes=5)
                def jump(_):
                    self.now+=timedelta(seconds=seconds)
                self.assertEqual(self.run_recorder(jump,"--wait-for-poll")[0],1)
            self.assertEqual(reads.call_count,5)
        self.assertFalse(self.journal.exists())

    def test_wait_rejects_rewritten_prefix_even_without_an_initial_pin(self):
        self.now=NOW+timedelta(minutes=5)
        def rewrite(seconds):
            target=self.now+timedelta(seconds=seconds)
            self.poll(1)
            self.log.write_bytes(b" "+self.log.read_bytes())
            self.now=target
        status,events=self.run_recorder(rewrite,"--wait-for-poll")
        self.assertEqual((status,events[0]["status"]),(1,"UNVERIFIED"))
        self.assertNotIn("checkpoint",events[0])
        self.assertFalse(self.journal.exists())

    def test_scheduled_record_never_adopts_a_different_signal(self):
        self.poll(1)
        with self.assertRaisesRegex(ValueError,"OUTSIDE_FORECAST_WINDOW"):
            record(*self.args,clock=lambda:self.now,expected_signal_ms=int(NOW.timestamp()//300-1)*300000)
        self.assertFalse(self.journal.exists())

    def test_recorder_preserves_prior_pin_after_failure_until_true_history_returns(self):
        earlier=None
        def advance(seconds):
            nonlocal earlier
            target=self.now+timedelta(seconds=seconds)
            if earlier is None:
                earlier=self.journal.read_bytes()
                self.journal.unlink()
                self.now+=timedelta(seconds=1)
                self.save()
                self.poll(1)
            else:
                self.journal.write_bytes(earlier)
                self.poll(2)
            self.now=target
        status,events=self.run_recorder(advance,"--samples","3")
        self.assertEqual(status,1)
        self.assertEqual([e["status"] for e in events],["RECORDED","UNVERIFIED","RECORDED"])
        self.assertNotIn("checkpoint",events[1])
        self.assertEqual(events[-1]["checkpoint"],self.read()["checkpoint"])

    def test_check_only_exports_a_new_checkpoint_for_verified_history(self):
        from agents import paper_room_monitor as cli
        self.save()
        original=self.journal.read_bytes()
        self.poll(1)
        self.save()
        pin=self.read()["checkpoint"]
        argv=["cli",str(self.db),"--check","--poll-log",str(self.log),"--training-btc","unused",
              "--vote-journal",str(self.journal),"--expect-checkpoint",pin]
        def check():
            with patch("sys.argv",argv),patch.object(cli,"read_history",return_value=[]), \
                 patch.object(cli,"load_advisory",return_value=self.advisor),patch("builtins.print") as out:
                self.assertEqual(cli.main(),2)
                return json.loads(out.call_args.args[0])
        self.assertEqual(check()["checkpoint"],pin)
        self.journal.write_bytes(original)
        blocked=check()
        self.assertEqual(blocked["checks"]["forecasts"],"UNVERIFIED")
        self.assertNotIn("checkpoint",blocked)

    def test_restarted_monitor_rejects_old_first_request_and_recovers(self):
        from threading import Thread
        from urllib.request import Request,urlopen
        from urllib.error import HTTPError
        from agents.paper_room_monitor import server
        self.save()
        paths=(self.db,self.log,self.journal)
        old=[p.read_bytes() for p in paths]
        self.poll(1)
        self.save()
        pin=self.read()["checkpoint"]
        current=[p.read_bytes() for p in paths]
        for p,data in zip(paths,old):
            p.write_bytes(data)
        httpd,token=server(self.db,clock=self.now.timestamp,advisory=self.advisor,poll_log=self.log,
                           vote_journal=self.journal,checkpoint=pin)
        with httpd:
            worker=Thread(target=httpd.serve_forever,daemon=True)
            worker.start()
            request=Request(f"http://127.0.0.1:{httpd.server_port}/api/room",
                            headers={"Authorization":"Bearer "+token})
            try:
                with self.assertRaises(HTTPError) as error:
                    urlopen(request,timeout=5)
                self.assertEqual(error.exception.code,503)
                error.exception.close()
                for p,data in zip(paths,current):
                    p.write_bytes(data)
                with urlopen(request,timeout=5) as response:
                    result=json.load(response)
                self.assertEqual(result["monitor"]["forward_votes"]["status"],"VERIFIED")
                self.assertNotIn(pin,encode(result))
            finally:
                httpd.shutdown()
                worker.join(5)

    def test_last_proposal_ignores_wait_and_unrecorded_meetings(self):
        self.poll(1)
        self.save()
        report = self.read()
        self.assertEqual(report["last_meeting"]["proposal"],"WAIT")
        self.assertIsNone(report["last_proposal"])
        self.assertIsNone(report["fit_scores"][0]["last_proposal"])

    def test_persisted_minutes_stay_attached_to_recorded_bar(self):
        self.save()
        first=self.read()["last_meeting"]
        proposal=self.read()["last_proposal"]
        for key in ("signal_ms","recorded_utc","proposal","decision","reason","orders_enabled","used_for_book"):
            self.assertEqual(proposal[key],first[key])
        self.assertFalse(proposal["used_for_screen"])
        self.assertEqual([row["contrast"]["log_ratio"] for row in proposal["traders"]],[10.,-10.,-10.])
        self.assertEqual((first["proposal"],first["reason"],first["decision"]),("LONG","DISAGREEMENT","WAIT"))
        self.assertEqual(first["participants"][0]["opposition"],["ORBIT"])
        self.assertFalse(first["orders_enabled"])
        self.assertFalse(first["used_for_book"])
        self.poll(1)
        self.assertEqual(self.read()["last_meeting"],first)
        self.save()
        report = self.read()
        self.assertGreater(report["last_meeting"]["signal_ms"],first["signal_ms"])
        self.assertEqual(report["last_meeting"]["proposal"],"WAIT")
        self.assertEqual(report["last_proposal"],proposal)
        self.assertEqual(report["fit_scores"][0]["last_proposal"],proposal)

    def test_disagreement_survives_misreported_consensus_before_journal_write(self):
        from agents.paper_room_advisors import Panel
        original=Panel.discuss
        def misreport(panel,*args):
            result=original(panel,*args)
            result.update(decision="LONG",reason="CONFIRMED")
            return result
        with patch.object(Panel,"discuss",misreport):
            with self.assertRaisesRegex(ValueError,"INVALID_PANEL_VERDICT"):
                self.save()
            self.assertFalse(self.journal.exists())
            view=snapshot(self.db,self.now.timestamp,self.advisor,self.log)
            self.assertEqual(view["monitor"]["advisory"]["status"],"MODEL_UNAVAILABLE")
            self.assertTrue(view["reconciled"])

    def test_failed_trader_does_not_edit_prices_or_hide_individual_health(self):
        from agents.paper_room_advisors import Advisor
        self.save()
        self.poll(1)
        baseline = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        paths = (self.db,self.log,self.journal)
        saved = [path.read_bytes() for path in paths]
        predict = Advisor.predict
        for name in ("ATLAS","ORBIT","ECHO"):
            def mutate(model,window):
                if model.name == name:
                    window[-1]["volume"] = 0.
                return predict(model,window)
            with self.subTest(name=name), patch.object(Advisor,"predict",mutate):
                with self.assertRaisesRegex(ValueError,"INVALID_MODEL_REVIEW"):
                    self.save()
                report = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
                for key in ("latest","candles","executions","decision_id"):
                    self.assertEqual(report["monitor"][key],baseline["monitor"][key])
                self.assertEqual(report["summary"],baseline["summary"])
                self.assertEqual(report["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
                self.assertIsNone(report["readiness"]["delayed"])
                view = report["monitor"]["advisory"]
                self.assertNotIn("discussion",view)
                self.assertNotIn("history",view)
                self.assertEqual(view["diagnostics"],[
                    {"agent":trader,"status":"UNAVAILABLE" if trader==name else "CHECKED"}
                    for trader in ("ATLAS","ORBIT","ECHO")])
                self.assertEqual(saved,[path.read_bytes() for path in paths])
        self.assertTrue(self.save())
        self.assertEqual(self.read()["recorded"],2)

    def test_self_consistent_fabricated_probability_cannot_turn_opposition_into_support(self):
        from agents.paper_room_advisors import Advisor
        self.advisor = replace(self.advisor,panel=forced_panel(0,1,0))
        predict = Advisor.predict
        def forged(model,window):
            vote = predict(model,window)
            if model.name == "ORBIT":
                vote.update(decision="LONG",reason="DIRECTIONAL",probabilities=dict(LONG=.90,SHORT=.05,WAIT=.05))
            return vote
        with patch.object(Advisor,"predict",forged):
            with self.assertRaisesRegex(ValueError,"MODEL_PROBABILITY_MISMATCH"):
                self.save()
            self.assertFalse(self.journal.exists())
            report = snapshot(self.db,self.now.timestamp,self.advisor,self.log)
            advisory = report["monitor"]["advisory"]
            self.assertEqual(advisory["diagnostics"][1],{"agent":"ORBIT","status":"INVALID"})
            self.assertEqual(advisory["status"],"MODEL_UNAVAILABLE")
            self.assertNotIn("discussion",advisory)
        self.assertTrue(self.save())
        self.assertEqual(self.read()["last_meeting"]["reason"],"DISAGREEMENT")

    def test_invalid_vote_on_an_earlier_bar_blocks_history_without_misattributing_failure(self):
        from agents.paper_room_advisors import Advisor
        self.save()
        self.poll(1)
        first = int(NOW.timestamp()//300-1)*300000
        prior = self.journal.read_bytes()
        predict = Advisor.predict
        def corrupt(model,window):
            vote = predict(model,window)
            if model.name=="ECHO" and window[-1]["timestamp_ms"]==first:
                vote.update(training_samples=799)
            return vote
        with patch.object(Advisor,"predict",corrupt):
            with self.assertRaisesRegex(ValueError,"MODEL_IDENTITY_MISMATCH"):
                self.save()
            report = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
            opinion = report["monitor"]["advisory"]
            self.assertEqual(opinion["status"],"MODEL_UNAVAILABLE")
            self.assertEqual([x["status"] for x in opinion["diagnostics"]],["CHECKED"]*3)
            self.assertEqual(report["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
            self.assertEqual(self.journal.read_bytes(),prior)

    def test_trader_specific_exception_does_not_interrupt_the_observer_or_leak_text(self):
        from agents.paper_room_advisors import Advisor
        class TraderFault(Exception):
            pass

        predict = Advisor.predict
        def fail(model,window):
            if model.name == "ATLAS":
                raise TraderFault("private trader detail")
            return predict(model,window)

        with patch.object(Advisor,"predict",fail):
            with self.assertRaisesRegex(ValueError,"INVALID_MODEL_REVIEW"):
                self.save()
            report = snapshot(self.db,self.now.timestamp,self.advisor,self.log)
            self.assertTrue(report["reconciled"])
            self.assertNotIn("private trader detail",encode(report))
            diagnostics = report["monitor"]["advisory"]["diagnostics"]
            self.assertEqual([x["status"] for x in diagnostics],["UNAVAILABLE","CHECKED","CHECKED"])
            self.assertFalse(self.journal.exists())
        self.assertTrue(self.save())

    def test_failed_local_model_cannot_change_rule_book_or_advance_journal(self):
        from agents.paper_room_advisors import Advisor
        self.save()
        self.poll(1)
        raw=self.journal.read_bytes()
        baseline=snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        predict=Advisor.predict
        def outage(model,window):
            if model.name=="ORBIT":
                raise RuntimeError("private diagnostic")
            return predict(model,window)
        with patch.object(Advisor,"predict",outage):
            with self.assertRaisesRegex(ValueError,"INVALID_MODEL_REVIEW"):
                self.save()
            blocked=snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
            self.assertEqual(blocked["monitor"]["advisory"]["status"],"MODEL_UNAVAILABLE")
            self.assertEqual(blocked["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
            self.assertEqual(blocked["readiness"]["evidence_screen"],"BLOCKED")
            self.assertNotIn("private diagnostic",encode(blocked))
            self.assertEqual(blocked["monitor"]["latest"],baseline["monitor"]["latest"])
            self.assertEqual(blocked["summary"],baseline["summary"])
        self.assertEqual(raw,self.journal.read_bytes())
        self.assertTrue(self.save())
        self.assertEqual(self.read()["recorded"],2)

    def failure(self,at):
        with self.log.open("a",encoding="utf-8") as stream:
            stream.write(encode({"error":"NETWORK_TIMEOUT","poll_utc":at.isoformat(),
                                 "orders_enabled":False,"strategy_approved":False})+"\n")

    def duplicate(self,at,index=0):
        item=observe(self.db,provider="bybit",market_fetch=lambda _:market(index),news_fetch=rss,clock=lambda:at)
        self.assertFalse(item["inserted"])
        with self.log.open("a",encoding="utf-8") as stream:
            stream.write(encode(item)+"\n")

    def test_failure_before_commit_rolls_back_vote_and_head(self):
        self.save()
        self.poll(1)
        raw=self.journal.read_bytes()
        calls=[]
        def clock():
            calls.append(True)
            if len(calls)==3:
                self.failure(self.now+timedelta(seconds=1))
            return self.now+timedelta(seconds=len(calls))
        with self.assertRaisesRegex(ValueError,"FORECAST_INPUT_CHANGED"):
            record(*self.args,clock=clock)
        self.assertEqual(self.journal.read_bytes(),raw)
        self.now+=timedelta(seconds=4)
        self.assertEqual(self.read()["recorded"],1)
        with self.assertRaisesRegex(ValueError,"FAILED_MARKET_POLL"):
            self.save()

    def test_new_failure_during_duplicate_check_is_never_a_verified_duplicate(self):
        self.save()
        def clock():
            if self.now==NOW:
                self.now+=timedelta(seconds=1)
                self.failure(self.now)
            return self.now
        with self.assertRaisesRegex(ValueError,"FORECAST_INPUT_CHANGED"):
            record(*self.args,clock=clock)
        self.assertEqual(self.read()["recorded"],1)

    def test_later_recovery_does_not_validate_a_vote_during_an_outage(self):
        self.now=NOW+timedelta(seconds=10)
        self.save()
        self.failure(NOW+timedelta(seconds=5))
        self.now+=timedelta(seconds=5)
        self.duplicate(self.now)
        with self.assertRaisesRegex(ValueError,"FAILED_POLL_AT_ISSUANCE"):
            self.read()
        report=snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        self.assertNotIn("_poll_timeline",report)
        self.assertEqual(report["poll_health"]["market_status"],"OK")
        self.assertEqual(report["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
        self.assertTrue(report["reconciled"])
        self.poll(1)
        with self.assertRaisesRegex(ValueError,"FAILED_POLL_AT_ISSUANCE"):
            self.save()

    def test_retry_before_issuance_recovers_and_subsequent_outage_preserves_valid_vote(self):
        self.now+=timedelta(seconds=5)
        self.failure(self.now)
        self.duplicate(self.now)
        self.assertTrue(self.save())
        self.now+=timedelta(seconds=1)
        self.failure(self.now)
        self.assertEqual(self.read()["recorded"],1)
        report=snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        self.assertNotIn("_poll_timeline",report)
        self.assertTrue(report["stale"])
        self.assertEqual(report["monitor"]["forward_votes"]["status"],"VERIFIED")

    def test_read_only_guard_does_not_block_observer_wal_commit(self):
        self.save()
        self.poll(1)
        raw=self.journal.read_bytes()
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            def clock():
                if not conn.execute("PRAGMA user_version").fetchone()[0]:
                    conn.execute("PRAGMA user_version=1")
                return self.now
            with self.assertRaisesRegex(ValueError,"FORECAST_INPUT_CHANGED"):
                record(*self.args,clock=clock)
        self.assertEqual(self.journal.read_bytes(),raw)
        self.assertTrue(self.save())

    def test_same_bytes_on_replaced_log_during_inference_abort_before_opening_journal(self):
        from agents.paper_room_advisors import Panel
        original=Panel.discuss
        def replace_log(panel,*args):
            source=self.log.with_suffix(".old")
            self.log.rename(source)
            self.log.write_bytes(source.read_bytes())
            return original(panel,*args)
        with patch.object(Panel,"discuss",replace_log):
            with self.assertRaisesRegex(ValueError,"FORECAST_INPUT_CHANGED"):
                self.save()
        self.assertFalse(self.journal.exists())

    def test_final_input_check_cannot_cross_forecast_deadline(self):
        self.save()
        self.poll(1)
        raw=self.journal.read_bytes()
        times=iter([self.now,self.now,self.now,self.now+timedelta(minutes=5)])
        with self.assertRaisesRegex(ValueError,"LATE_FORECAST_WRITE"):
            record(*self.args,clock=lambda:next(times))
        self.assertEqual(self.journal.read_bytes(),raw)
        self.assertTrue(self.save())

    def test_issue_cannot_predate_verification_even_after_last_poll(self):
        self.save()
        self.poll(1)
        ticks = iter([self.now+timedelta(microseconds=1),self.now])
        with self.assertRaisesRegex(ValueError,"FORECAST_CLOCK_ROLLBACK"):
            record(*self.args,clock=ticks.__next__)
        self.assertEqual(self.read()["recorded"],1)

    def test_duplicate_must_finish_before_entry_to_publish_checkpoint(self):
        self.save()
        prefix = _SessionPrefix({})
        times = iter([self.now,self.now,self.now+timedelta(seconds=290)])
        with self.assertRaisesRegex(ValueError,"LATE_FORECAST_WRITE"):
            record(*self.args,clock=times.__next__,prefix=prefix)
        self.assertIsNone(prefix.vote_head)
        self.assertEqual(self.read()["recorded"],1)

    @contextmanager
    def held_reader(self,mode="DELETE"):
        self.save()
        self.poll(1)
        with closing(sqlite3.connect(self.journal)) as reader:
            self.assertEqual(reader.execute(f"PRAGMA journal_mode={mode}").fetchone()[0],mode.lower())
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT n FROM vote_head").fetchone(),(1,))
            yield reader

    def test_commit_wait_rechecks_inputs_and_time_before_retry(self):
        with self.held_reader() as reader:
            before = self.journal.read_bytes()
            for reason in ("expired","rollback","poll"):
                with self.subTest(reason=reason):
                    prefix = _SessionPrefix({})
                    self.now = NOW + timedelta(minutes=5)
                    def while_busy(delay):
                        if reason == "poll":
                            self.failure(self.now)
                        elif reason == "expired":
                            self.now += timedelta(seconds=290)
                        else:
                            self.now -= timedelta(microseconds=1)
                    message = "FORECAST_INPUT_CHANGED" if reason=="poll" else "LATE_FORECAST_WRITE"
                    with patch("agents.paper_room_forward_votes.time.sleep",side_effect=while_busy) as wait:
                        with self.assertRaisesRegex(ValueError,message):
                            record(*self.args,clock=lambda:self.now,prefix=prefix)
                    wait.assert_called_once()
                    self.assertIsNone(prefix.vote_head)
                    self.assertEqual(self.journal.read_bytes(),before)
        self.assertEqual(self.read()["recorded"],1)

    def test_commit_resumes_same_issue_after_reader_releases(self):
        prefix = _SessionPrefix({})
        with self.held_reader() as reader:
            issued = self.now
            def release(delay):
                self.now += timedelta(seconds=1)
                reader.rollback()
            with patch("agents.paper_room_forward_votes.time.sleep",side_effect=release) as wait:
                self.assertTrue(record(*self.args,clock=lambda:self.now,prefix=prefix))
            wait.assert_called_once()
            recorded = reader.execute("SELECT recorded FROM votes ORDER BY stamp DESC LIMIT 1").fetchone()
            self.assertEqual(recorded,(issued.isoformat(),))
        self.assertFalse(self.save())
        self.assertEqual(prefix.vote_head,(2,self.read()["head_sha256"]))

    def test_busy_commit_has_bounded_wait_and_rolls_back(self):
        with self.held_reader():
            before = self.journal.read_bytes()
            with patch("agents.paper_room_forward_votes.time") as timer:
                timer.monotonic.side_effect = [100,101,103]
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    self.save()
                self.assertEqual(busy.exception.sqlite_errorcode,sqlite3.SQLITE_BUSY)
                timer.sleep.assert_called_once()
            self.assertEqual(self.journal.read_bytes(),before)
        self.assertTrue(self.save())
        self.assertEqual(self.read()["recorded"],2)

    def test_wal_reader_keeps_its_snapshot_without_blocking_new_vote(self):
        with self.held_reader("WAL") as reader:
            with patch("agents.paper_room_forward_votes.time.sleep") as wait:
                self.assertTrue(self.save())
            wait.assert_not_called()
            self.assertEqual(reader.execute("SELECT n FROM vote_head").fetchone(),(1,))
        self.assertEqual(self.read()["recorded"],2)

    def test_inspection_aborts_if_poll_fails_after_audit(self):
        self.save()
        def clock():
            self.now += timedelta(seconds=1)
            self.failure(self.now)
            return self.now
        with self.assertRaisesRegex(ValueError,"SESSION_INPUT_CHANGED"):
            inspect(*self.args,clock=clock)
        self.assertEqual(self.read()["recorded"],1)
        retry = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal)
        self.assertTrue(retry["stale"])
        self.assertEqual(retry["monitor"]["forward_votes"]["status"],"VERIFIED")

    def test_new_vote_during_scoring_hides_only_advisory_until_retry(self):
        from agents.paper_room_delayed import compare
        self.save()
        self.poll(1)
        prefix = _SessionPrefix({})
        def append_vote(*args):
            self.assertTrue(self.save())
            return compare(*args)
        with patch("agents.paper_room_forward_votes.compare",append_vote):
            result = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal,prefix=prefix)
        self.assertEqual(result["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
        self.assertEqual(result["readiness"]["checks"]["forecasts"],"UNVERIFIED")
        self.assertIsNone(result["readiness"]["delayed"])
        self.assertTrue(result["reconciled"])
        self.assertIsNone(prefix.vote_head)
        self.assertEqual(self.read()["recorded"],2)

    def test_journal_wal_commit_during_scoring_invalidates_inspection(self):
        from agents.paper_room_delayed import compare
        self.save()
        with closing(sqlite3.connect(self.journal,timeout=0)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            def write_metadata(*args):
                writer.execute("PRAGMA user_version=1")
                return compare(*args)
            with patch("agents.paper_room_forward_votes.compare",write_metadata):
                with self.assertRaisesRegex(ValueError,"VOTE_INPUT_CHANGED"):
                    self.read()
        self.assertEqual(self.read()["recorded"],1)

    def test_new_forecast_during_reference_check_withholds_old_scores_until_retry(self):
        from agents.paper_room_venues import cross_check
        if __package__:
            from .test_paper_room_venues import reference_market
        else:
            from test_paper_room_venues import reference_market

        self.save()
        self.poll(1)
        peer = self.db.with_name("peer.sqlite")
        log = peer.with_suffix(".jsonl")
        event = observe(peer,provider="okx",market_fetch=lambda _:reference_market(1),
                        clock=lambda:self.now,news_fetch=rss)
        log.write_text(encode(event)+"\n")
        prefix = _SessionPrefix({})
        def view(prefix):
            return snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal,
                            prefix=prefix,reference=(peer,log))
        def during_comparison(*args):
            self.assertTrue(self.save())
            return cross_check(*args)

        with patch("agents.paper_room_monitor.cross_check",during_comparison):
            report = view(prefix)
        self.assertTrue(report["reconciled"])
        self.assertEqual(report["readiness"]["venue_comparison"]["status"],"PAIRED")
        self.assertEqual(report["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
        self.assertEqual(report["readiness"]["checks"]["execution"],"UNVERIFIED")
        self.assertIsNone(report["readiness"]["delayed"])
        self.assertIsNone(prefix.vote_head)
        retry = _SessionPrefix(prefix.checkpoint())
        self.assertEqual(view(retry)["monitor"]["forward_votes"]["recorded"],2)
        self.assertEqual(retry.vote_head[0],2)

    def test_late_wal_change_never_pins_new_forecast(self):
        from agents.paper_room_checks import assess
        self.save()
        previous = _SessionPrefix({})
        snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal,prefix=previous)
        self.poll(1)
        self.save()
        current = _SessionPrefix(previous.checkpoint())
        with closing(sqlite3.connect(self.journal)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            def commit_after_score(*args):
                result = assess(*args)
                writer.execute("PRAGMA user_version=3")
                return result
            with patch("agents.paper_room_monitor.assess",commit_after_score):
                report = snapshot(self.db,self.now.timestamp,self.advisor,self.log,self.journal,prefix=current)
        self.assertEqual(report["monitor"]["forward_votes"],{"status":"UNVERIFIED"})
        self.assertEqual(current.vote_head,previous.vote_head)
        self.assertEqual(self.read()["recorded"],2)

    def test_replay_crossing_expiry_or_clock_rollback(self):
        self.save()
        def read_after(seconds):
            times = iter([self.now.timestamp(),self.now.timestamp()+seconds])
            return snapshot(self.db,lambda:next(times),self.advisor,self.log,self.journal)
        self.assertFalse(read_after(289)["stale"])
        expired = read_after(290)
        self.assertTrue(expired["stale"])
        self.assertEqual(expired["readiness"]["checks"]["market"],"STALE")
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            read_after(-1)
