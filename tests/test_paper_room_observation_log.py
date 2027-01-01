"""Private web observer views use real locally generated books, never exchange accounts."""
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from agents.analysis_app import Research, restore_history, _analysis_response
from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room_daily import DailyModels
from agents.paper_room_vote_bounds import joint_vote_limits
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_signal_skill import signal_skill
from agents.analysis_observers import (ObservationLog, observation_status, _attempt_timing,
                                       _delayed_pair, _recent_proposals, _consensus_audit, _entry_reviews,
                                       _proposal_windows)
from agents.paper_room_observer import encode, observe
from agents.paper_room_audit import audit
from agents.paper_room_poll_health import reconcile_polls

if __package__:
    from .test_paper_room_workspace import workspace_seed
    from .test_paper_room_daily import seed_data
    from .test_paper_room_advisors import history
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import okx
else:
    from test_paper_room_workspace import workspace_seed
    from test_paper_room_daily import seed_data
    from test_paper_room_advisors import history
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import okx


def append(paths, record):
    with paths[1].open("a",encoding="utf-8") as log:
        log.write(encode(record)+"\n")


def observation(folder, venue, step=0):
    paths = (folder/(venue+".sqlite"), folder/(venue+".jsonl"))
    now = NOW+timedelta(minutes=step*5)
    raw = market(step)
    if venue == "okx":
        raw = okx(raw["result"]["list"][1:])
    event = observe(paths[0],provider=venue,market_fetch=lambda _:raw,
                    clock=lambda:now,news_fetch=lambda name:rss(name,published=now))
    append(paths,event)
    return paths


def journal_fixture(folder, paths, *, rows=None):
    training = folder/"training.csv"
    if rows is None:
        rows = seed_data()
    with training.open("w",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    journal = folder/"votes.sqlite"
    model = DailyModels.from_history(read_history(training))
    record(*paths,journal,model,clock=lambda:NOW)
    return journal,training


def failure(when, code="MARKET_RATE_LIMITED"):
    return dict(error=code,poll_utc=when.isoformat(),orders_enabled=False,strategy_approved=False)


class ObservationLogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = observation(self.root,"bybit")
        self.reader = ObservationLog("bybit",*self.paths)

    def read(self, now=NOW):
        return observation_status(self.reader.read(lambda:now),now)

    def restart(self, step=288, *, audited=True):
        observation(self.root,"bybit",145)
        observation(self.root,"bybit",step)
        now = NOW+timedelta(minutes=5*step)
        app = Research(history(2016),training=workspace_seed(),daily=True,public=True,
                       observers=dict(bybit=self.paths),clock=lambda:now)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        if audited:
            app.update("bybit")
        return app

    def test_chart_only_ledger_can_grade_but_cannot_supply_training_or_order_history(self):
        # A real replayed observer. No daily model, HTTP fetch or later
        # committee is needed to prove the two intersections.
        observation(self.root, "bybit", 145)
        observation(self.root, "bybit", 288)
        now = NOW + timedelta(minutes=5*288)
        app = Research(history(2016), public=True, observers=dict(bybit=self.paths), clock=lambda: now)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        seed = app.training
        before = [p.read_bytes() for p in self.paths]
        app.update("bybit")
        with patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
            app.update("market", local_only=True)
        book = app.observations["bybit"]
        self.assertNotIn("_daily_rows", book)
        rows = book["_audit_rows"][1]
        public = app.report()
        self.assertNotIn("_audit_rows", json.dumps(public))
        self.assertEqual(public["observations"]["bybit"]["chart_check"]["status"], "MATCHED")
        prior, chart = rows[:55], public["market"]["bars"]
        self.assertEqual(len(chart), 200)
        self.assertEqual(app.audit_bridge(prior, chart), (rows[55:-200], 88))
        self.assertIsNone(app.paper_history(prior, chart))
        self.assertNotIn("_daily_rows", book)
        self.assertIs(app.training, seed)
        self.assertEqual(before, [p.read_bytes() for p in self.paths])
        for changes in (dict(orders_enabled=True), dict(paper_only=False), dict(used_for_decisions=True),
                        dict(incident={"recovery":"PENDING"}), dict(_audit_rows=("OKX", rows, {})),
                        dict(_chart=("OKX", *book["_chart"][1:]))):
            app.observations["bybit"] = dict(book, **changes)
            self.assertIsNone(app.audit_bridge(prior, chart))
        app.observations["bybit"] = book
        self.assertIsNone(app.audit_bridge([*prior[:-1], dict(prior[-1], volume=0)], chart))
        self.assertIsNone(app.audit_bridge(prior, [dict(chart[0], volume=0), *chart[1:]]))
        app.clock = lambda: now + timedelta(minutes=5)
        self.assertIsNone(app.audit_bridge(prior, chart))

    def test_late_book_recovers_once_without_replacing_chart_inputs_or_first_report(self):
        app = self.restart(audited=False)
        now = app.clock()
        with patch("agents.analysis_app.fetch_public",return_value=market(288)) as fetch:
            app.update("market")
            prior = app.report()
            self.assertEqual(prior["market"]["model_check"]["status"],"EXPIRED")
            encoded = json.dumps(prior)
            self.assertNotIn("_review_rows",encoded)
            later = now+timedelta(seconds=9)
            app.clock = lambda:later
            app.update("bybit")
            result = app.latest
            check = result["model_check"]
            self.assertEqual(check["status"],"VERIFIED")
            self.assertEqual(check["overlap"],218)
            self.assertEqual(check["recovery"]["chart_checked_utc"],now.isoformat())
            self.assertEqual(check["target"]["checked_utc"],later.isoformat())
            self.assertEqual(result["checked"],later.isoformat())
            self.assertNotIn("observed_utc",result)
            for key in ("bars","meeting","technical","studies","metrics"):
                self.assertIs(result[key],prior["market"][key])
            self.assertEqual(encoded,json.dumps(prior))
            self.assertIsNone(app.review_rows)
            app.update("bybit")
            self.assertIs(app.latest,result)
            fetch.assert_called_once_with("BTCUSDT","bybit")

    def test_audit_completing_during_public_fetch_also_triggers_review(self):
        app = self.restart(219,audited=False)
        app.pending.add("market")
        def public(*args):
            app.update("bybit")
            self.assertIsNone(app.latest)
            return market(219)
        with patch("agents.analysis_app.fetch_public",side_effect=public) as fetch:
            app.update("market")
            fetch.assert_called_once()
        self.assertEqual(app.latest["model_check"]["status"],"VERIFIED")
        self.assertEqual(app.latest["model_check"]["recovery"]["bars"],219)
        self.assertFalse(app.pending)

    def test_late_audit_checks_candles_before_the_displayed_200(self):
        app = self.restart(audited=False)
        raw = market(288)
        raw["result"]["list"][-1][5] += 1
        with patch("agents.analysis_app.fetch_public",return_value=raw) as fetch:
            app.update("market")
            prior = app.latest
            fit = app.training
            with patch("agents.analysis_app.isolated") as workers:
                app.update("bybit")
                app.update("bybit")
                workers.assert_not_called()
            fetch.assert_called_once()
        self.assertIs(app.latest,prior)
        self.assertIs(app.training,fit)
        self.assertFalse(app.pending)
        self.assertFalse(app.chart_incidents)

    def test_late_review_discards_expired_rolled_back_and_superseded_results(self):
        from agents.analysis_app import model_review
        app = self.restart(audited=False)
        start = app.clock()
        initial = app.training
        for race in ("expiry","rollback","audit","chart","inference"):
            app.clock = lambda:start
            app.observations.clear()
            with patch("agents.analysis_app.fetch_public",return_value=market(288)) as fetch:
                app.update("market")
                prior = app.latest
                def finish(*args):
                    self.assertIn("review",app.report()["pending"])
                    if race=="expiry":
                        app.clock = lambda:start+timedelta(minutes=5)
                    elif race=="rollback":
                        app.clock = lambda:start-timedelta(seconds=1)
                    elif race=="audit":
                        app.observations["bybit"] = dict(app.observations["bybit"])
                    elif race=="chart":
                        app.latest = dict(prior)
                    elif race=="inference":
                        return None,dict(status="UNVERIFIED")
                    return model_review(*args)
                with patch("agents.analysis_app.model_review",side_effect=finish) as review:
                    app.update("bybit")
                    app.clock = lambda:start
                    app.update("bybit")
                    review.assert_called_once()
                fetch.assert_called_once()
            self.assertEqual(app.latest,prior)
            self.assertIs(app.training,initial)
            self.assertFalse(app.pending or app.failed or app.chart_incidents)

    def test_restart_recreates_the_journal_fit_and_never_trains_on_the_signal(self):
        app = self.restart()
        prior = [p.read_bytes() for p in self.paths]
        with patch("agents.analysis_app.fetch_public") as fetch:
            app.update("market")
            fetch.assert_not_called()
        self.assertFalse(app.failed)
        check = app.latest["model_check"]
        self.assertEqual(check["status"],"VERIFIED")
        seed = workspace_seed()
        rows = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True)["_evidence"][0]
        journal = DailyModels.from_history(seed).bind(rows)
        self.assertEqual(app.advisory.panel,journal.active)
        self.assertEqual(list(app.training.values()),(seed+rows[54:])[-2017:])
        self.assertEqual(check["trained_through_ms"],rows[-2]["timestamp_ms"])
        self.assertEqual(app.latest["quality"],220)
        self.assertEqual(check["overlap"],app.latest["quality"]-1)
        self.assertEqual(check["recovery"],dict(previous_ms=seed[-1]["timestamp_ms"],
            through_ms=rows[-2]["timestamp_ms"],bars=288,indirect=286,history_overlap=54))
        self.assertNotIn("_daily_rows",json.dumps(app.report()))
        self.assertEqual(prior,[p.read_bytes() for p in self.paths])
        # The next direct chart continues the rolling state without reimport.
        app.clock = lambda:NOW+timedelta(minutes=5*289)
        with patch("agents.analysis_app.fetch_public",return_value=market(289)):
            app.update("market")
        self.assertEqual(app.latest["model_check"]["status"],"VERIFIED")
        self.assertNotIn("recovery",app.latest["model_check"])

    def test_prior_book_bridges_direct_chart_only_when_both_ends_match(self):
        app = self.restart(219)
        before = app.clock()
        app.clock = lambda:before+timedelta(minutes=5)
        book = app.observations["bybit"]
        seed, fit = app.training,app.advisory
        with patch("agents.analysis_app.fetch_public",return_value=market(220)):
            app.update("market")
        check = app.latest["model_check"]
        self.assertEqual(check["status"],"VERIFIED")
        self.assertEqual(check["recovery"]["bars"],220)
        self.assertIs(app.advisory,fit)
        self.assertNotIn("observed_utc",app.latest)
        chart = app.latest["bars"]
        source,rows,direct = book["_daily_rows"]
        def refused(view, training=seed, archive=app.history, now=None):
            result, details = restore_history(view,now or app.clock(),training,archive,chart)
            self.assertIs(result,training)
            self.assertIsNone(details)
        refused(dict(book,_daily_rows=("OKX",rows,direct)))
        refused(dict(book,incident=dict(recovery="PENDING")))
        refused(book,now=before-timedelta(seconds=1))
        refused(book,training=app.training)
        refused(book,archive={rows[56]["timestamp_ms"]:dict(rows[56],volume=0)})
        for index in (0,-1):
            revised = list(rows)
            revised[index] = dict(rows[index],volume=0)
            refused(dict(book,_daily_rows=(source,revised,direct)))
        refused(dict(book,_daily_rows=(source,rows[54:],direct)))
        with self.assertRaises(ValueError):
            restore_history(dict(book,_daily_rows=(source,rows[:70]+rows[71:],direct)),
                            app.clock(),seed,app.history,chart)

    def test_recovery_is_atomic_on_failed_inference_or_replaced_audit(self):
        app = self.restart()
        initial = app.training
        fit = app.advisory
        with patch("agents.analysis_app.isolated",side_effect=RuntimeError):
            app.update("market")
        self.assertEqual(app.latest["model_check"]["status"],"UNVERIFIED")
        self.assertIsNone(app.latest["models"])
        self.assertIs(app.training,initial)
        self.assertIs(app.advisory,fit)
        real = app.read_market
        def invalidate(*args,**kwargs):
            view, staged = real(*args,**kwargs)
            self.assertIn("recovery",view["model_check"])
            app.observations.pop("bybit")
            return view, staged
        with patch.object(app,"read_market",side_effect=invalidate):
            app.update("market")
        self.assertFalse(app.failed)
        self.assertEqual(app.latest["model_check"]["status"],"UNVERIFIED")
        self.assertIsNone(app.latest["models"])
        self.assertIs(app.training,initial)
        self.assertIs(app.advisory,fit)

    def test_current_audits_replace_public_reads_without_changing_the_chart_or_votes(self):
        other = observation(self.root,"okx")
        for venue in ("bybit","okx"):
            observation(self.root,venue,164)
        now = NOW+timedelta(minutes=820)
        app = Research(history(2016),training=workspace_seed(),public=True,compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        raw = market(164)
        with patch("agents.analysis_app.fetch_public",side_effect=[raw,okx(raw["result"]["list"][1:])]):
            expected,_ = app.read_market()
            reference,_ = app.read_market("okx")
        app.publish_market("market",expected)
        app.publish_market("reference",reference)
        self.assertEqual(expected["model_check"]["status"],"VERIFIED")
        with patch("agents.analysis_app.fetch_public") as fetch:
            for key in ("bybit","okx","market","reference"):
                app.update(key)
            fetch.assert_not_called()
        report = app.report()
        self.assertEqual(report["failed"],[])
        for view in report["observations"].values():
            self.assertEqual(view["chart_check"],dict(bars=200, direct=2, backfilled=163, warmup=35,
                                                      source="LEDGER", status="MATCHED", differences=0))
        self.assertNotIn("_price_window",json.dumps(report))
        coverage = report["observations"]["bybit"]["chart_coverage"]
        self.assertEqual(coverage["bars"],144)
        self.assertEqual(coverage["recovered_close_ms"],
                         [b["timestamp_ms"]+300000 for b in expected["bars"][-144:-1]])
        gaps = report["observations"]["bybit"]["chart_gaps"]
        self.assertEqual([r["close_ms"] for r in gaps],coverage["recovered_close_ms"])
        self.assertTrue(all(r["received_utc"]==now.isoformat() and r["failures"]==0 for r in gaps))
        self.assertNotIn("chart_gaps",report["observations"]["okx"])
        self.assertNotIn("chart_coverage",report["observations"]["okx"])
        self.assertNotIn("_receipt_window",json.dumps(report))
        self.assertNotIn("_chart",json.dumps(report))
        self.assertNotIn("market_time_ms",json.dumps(report))
        self.assertEqual(report["comparison"]["observed_utc"],now.isoformat())
        for actual,direct in ((app.latest,expected),(app.reference,reference)):
            self.assertEqual(actual["observed_utc"],now.isoformat())
            for key in direct:
                self.assertEqual(actual[key],direct[key],key)
        self.assertIsNone(app.observed_window("bybit",now-timedelta(seconds=1)))
        self.assertIsNone(app.observed_window("okx",now+timedelta(minutes=5)))
        append(self.paths,failure(now,"NETWORK_TIMEOUT"))
        app.update("bybit")
        self.assertIsNone(app.observed_window("bybit",now))
        self.assertIsNotNone(app.observed_window("okx",now))
        other[1].write_bytes(b"partial")
        with self.assertLogs(level="WARNING"):
            app.update("okx")
        self.assertIsNone(app.observed_window("okx",now))

    def test_late_audits_recover_both_charts_before_the_network_retry(self):
        other = observation(self.root,"okx")
        for venue in ("bybit","okx"):
            observation(self.root,venue,164)
        now = NOW+timedelta(minutes=820,seconds=20)
        app = Research(history(2016),training=workspace_seed(),public=True,compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        app.next_attempt["news"] = float("inf")
        errors = [TimeoutError(),HTTPError("private",429,"private",{"Retry-After":"720"},None)]
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker, \
                patch("agents.analysis_app.fetch_public",side_effect=errors) as fetch:
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            tick.return_value = 105
            self.assertEqual(app.report()["pending"],["bybit","market","okx","reference"])
            with self.assertLogs(level="WARNING"):
                app.update("market")
                app.update("reference")
            self.assertEqual(app.report()["status"],"HISTORY")
            deadlines = app.next_attempt.copy()
            worker.reset_mock()
            tick.return_value = 107
            app.update("bybit")
            self.assertEqual(app.report()["pending"],["market","okx"])
            app.update("okx")
            for _ in range(10):
                self.assertEqual(app.report()["pending"],["market","reference"])
            self.assertEqual(app.next_attempt,deadlines)
            self.assertEqual(worker.call_count,2)
            for call in worker.call_args_list:
                job = call.kwargs
                job["target"](*job["args"],**job["kwargs"])
            view = app.report()
            self.assertEqual(view["status"],"CURRENT")
            self.assertEqual(view["comparison"]["status"],"PAIRED")
            self.assertEqual(view["market"]["model_check"]["status"],"VERIFIED")
            self.assertEqual(view["market_waits"]["okx"]["remaining_seconds"],718)
            self.assertFalse(view["pending"] or view["failed"])
            for venue,field in (("bybit","market"),("okx","comparison")):
                self.assertEqual(view[field]["observed_utc"],(now-timedelta(seconds=20)).isoformat())
                self.assertEqual(view["chart_incidents"][venue]["status"],"RECOVERED")
                self.assertEqual(view["chart_incidents"][venue]["attempts"],1)
            self.assertEqual(fetch.call_count,2)

    def test_early_local_job_is_single_use_and_bound_to_its_current_audit(self):
        app = self.restart(audited=False)
        now = app.clock()+timedelta(seconds=20)
        app.clock = lambda:now
        app.next_attempt["market"] = 0
        app.next_attempt["bybit"] = 0
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker, \
                patch("agents.analysis_app.fetch_public",side_effect=TimeoutError) as fetch:
            self.assertEqual(app.report()["pending"],["bybit"])
            tick.return_value = 105
            self.assertEqual(app.report()["pending"],["bybit","market"])
            # The local audit wins the race against the network timeout.
            def finish_audit(*args):
                app.update("bybit")
                raise TimeoutError()
            fetch.side_effect = finish_audit
            with self.assertLogs(level="WARNING"):
                app.update("market")
            audit = app.observations["bybit"]
            app.observations["bybit"] = dict(audit,incident=dict(recovery="PENDING"))
            self.assertFalse(app.report()["pending"])
            app.observations["bybit"] = audit
            self.assertEqual(app.report()["pending"],["market"])
            job = worker.call_args.kwargs
            app.observations["bybit"] = dict(audit)
            with patch.object(app,"read_market") as read:
                job["target"](*job["args"],**job["kwargs"])
                read.assert_not_called()
            self.assertIsNone(app.latest)
            self.assertEqual(app.failed,{"market"})
            app.next_attempt["bybit"] = float("inf")
            for moment in (107,120,134.999):
                tick.return_value = moment
                self.assertFalse(app.report()["pending"])
            tick.return_value = 135
            self.assertEqual(app.report()["pending"],["market"])
            app.update("market")
            self.assertEqual(app.report()["status"],"CURRENT")
            self.assertEqual(fetch.call_count,1)

    def test_invalid_public_data_never_accelerates_a_local_attempt(self):
        app = self.restart(audited=False)
        now = app.clock()+timedelta(seconds=20)
        app.clock = lambda:now
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread"), \
                patch("agents.analysis_app.fetch_public",return_value={"retCode":False}) as fetch:
            app.next_attempt["market"] = 0
            self.assertEqual(app.report()["pending"],["market"])
            with self.assertLogs(level="WARNING"):
                app.update("market")
            app.update("bybit")
            tick.return_value = 129.999
            view = app.report()
            self.assertEqual(view["chart_incidents"]["bybit"]["reason"],"INVALID_RESPONSE")
            self.assertEqual(view["status"],"HISTORY")
            self.assertFalse(view["pending"])
            tick.return_value = 130
            self.assertEqual(app.report()["pending"],["market"])
            fetch.assert_called_once()

    def test_chart_recovers_from_late_receipts_while_public_requests_remain_blocked(self):
        other = observation(self.root,"okx")
        now = NOW+timedelta(minutes=820,seconds=20)
        app = Research(history(2016),training=workspace_seed(),public=True,compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        app.next_attempt["news"] = float("inf")
        errors = [HTTPError("private",429,"private",{"Retry-After":"720"},None),
                  HTTPError("private",503,"private",{"Retry-After":"9"*16},None)]
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker, \
                patch("agents.analysis_app.fetch_public",side_effect=errors) as fetch:
            with self.assertLogs(level="WARNING"):
                app.update("market")
                app.update("reference")
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            for venue in ("bybit","okx"):
                observation(self.root,venue,164)
                app.update(venue)
            worker.reset_mock()
            tick.return_value = 105
            for _ in range(5):
                self.assertEqual(app.report()["pending"],["market","reference"])
            self.assertEqual(worker.call_count,2)
            for call in worker.call_args_list:
                job = call.kwargs
                job["target"](*job["args"],**job.get("kwargs",{}))
            report = app.report()
            self.assertEqual(report["status"],"CURRENT")
            self.assertEqual(report["comparison"]["status"],"PAIRED")
            self.assertFalse(report["pending"] or report["failed"])
            self.assertEqual(report["market_waits"]["bybit"]["remaining_seconds"],715)
            self.assertIsNone(report["market_waits"]["okx"]["remaining_seconds"])
            for venue,key in (("bybit","market"),("okx","comparison")):
                self.assertEqual(report[key]["observed_utc"],(NOW+timedelta(minutes=820)).isoformat())
                self.assertEqual(report["chart_incidents"][venue]["status"],"RECOVERED")
                self.assertEqual(report["chart_incidents"][venue]["attempts"],1)
            # A new close without a receipt must not inherit a network permit.
            now += timedelta(minutes=5)
            tick.return_value = 405
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            tick.return_value = 411
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            for key in ("market","reference"):
                app.update(key)
            self.assertEqual(app.report()["status"],"DELAYED")
            self.assertEqual(fetch.call_count,2)

    def test_local_recovery_cannot_fall_back_after_timer_expiry_or_publish_replaced_evidence(self):
        app = self.restart()
        app.next_attempt["market"] = 0
        app.clock = lambda:NOW+timedelta(minutes=1440,seconds=20)
        initial = app.training
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker, patch("agents.analysis_app.fetch_public") as fetch:
            app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),app.clock,100)
            self.assertEqual(app.report()["pending"],["market"])
            queued = worker.call_args.kwargs
            view = app.observations.pop("bybit")
            tick.return_value = 401
            queued["target"](*queued["args"],**queued["kwargs"])
            self.assertFalse(app.pending or app.failed or app.chart_incidents)
            self.assertIsNone(app.latest)
            app.observations["bybit"] = view
            app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),app.clock,401)
            read = app.read_market
            def replace_audit(*args,**kwargs):
                result = read(*args,**kwargs)
                self.assertIsNotNone(result[0])
                app.observations.pop("bybit")
                return result
            with patch.object(app,"read_market",side_effect=replace_audit):
                app.update("market")
            fetch.assert_not_called()
            self.assertIs(app.training,initial)
            self.assertIsNone(app.latest)
            self.assertFalse(app.pending or app.failed or app.chart_incidents)
            self.assertEqual(app.report()["market_waits"]["bybit"]["remaining_seconds"],300)

    def test_close_schedule_reads_new_receipts_before_any_exchange_request(self):
        other = observation(self.root,"okx")
        now = NOW + timedelta(minutes=820, seconds=-8)
        app = Research(history(2016),training=workspace_seed(),public=True,compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        app.next_attempt["news"] = float("inf")
        with patch("agents.analysis_app.monotonic",return_value=10) as tick, \
                patch("agents.analysis_app.Thread"), patch("agents.analysis_app.fetch_public") as fetch:
            waiting = app.report()
            self.assertFalse(waiting["pending"])
            self.assertEqual(set(waiting["market_waits"]),{"bybit","okx"})
            for venue in ("bybit","okx"):
                observation(self.root,venue,164)
            now += timedelta(seconds=20)
            tick.return_value = 30
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            for venue in ("bybit","okx"):
                app.update(venue)
            self.assertEqual(app.report()["pending"],["market","reference"])
            app.update("market")
            app.update("reference")
            current = app.report()
            self.assertEqual(current["status"],"CURRENT")
            self.assertEqual(current["comparison"]["status"],"PAIRED")
            self.assertEqual(current["market"]["observed_utc"],current["comparison"]["observed_utc"])
            self.assertFalse(current["market_waits"] or current["failed"])
            # A quota receipt in the next slot must take precedence over
            # the schedule and leave the prior chart at its original close.
            now += timedelta(seconds=280)
            tick.return_value = 310
            self.assertEqual(app.report()["market_waits"]["bybit"]["source"],"SCHEDULE")
            append(self.paths,failure(now+timedelta(seconds=14)))
            now += timedelta(seconds=20)
            tick.return_value = 330
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            app.update("bybit")
            limited = app.report()
            self.assertEqual(limited["market_waits"]["bybit"],dict(
                source="OBSERVER",reason="MARKET_RATE_LIMITED",remaining_seconds=294))
            self.assertEqual(limited["status"],"DELAYED")
            self.assertIs(limited["market"],current["market"])
            self.assertNotIn("market",limited["pending"])
            fetch.assert_not_called()

    def test_resume_after_scheduled_window_reconciles_quota_and_peer_before_chart_jobs(self):
        other = observation(self.root,"okx")
        now = NOW + timedelta(minutes=820,seconds=-8)  # First page poll at close +2.
        app = Research(history(2016),public=True,compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        app.next_attempt["news"] = float("inf")
        with patch("agents.analysis_app.monotonic",return_value=10) as tick, \
                patch("agents.analysis_app.Thread"), patch("agents.analysis_app.fetch_public") as fetch:
            self.assertEqual(set(app.report()["market_waits"]),{"bybit","okx"})
            append(self.paths,failure(now+timedelta(seconds=14)))
            observation(self.root,"okx",164)
            # No client is polling at +22. The next request arrives at +62.
            now += timedelta(seconds=60)
            tick.return_value = 70
            self.assertEqual(app.report()["pending"],["bybit","okx"])
            app.update("okx")
            self.assertEqual(app.report()["pending"],["bybit","reference"])
            app.update("reference")
            app.update("bybit")
            tick.return_value = 75
            report = app.report()
            self.assertEqual(report["market_waits"],{"bybit":dict(
                source="OBSERVER",reason="MARKET_RATE_LIMITED",remaining_seconds=249)})
            self.assertEqual(report["status"],"HISTORY")
            self.assertEqual(app.reference["observed_utc"],(NOW+timedelta(minutes=820)).isoformat())
            self.assertFalse(report["pending"] or report["chart_incidents"])
            fetch.assert_not_called()

    def test_legacy_clock_and_short_books_still_fetch_public_data(self):
        app = Research(history(2016),public=True,observers=dict(bybit=self.paths),clock=lambda:NOW)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        def check_blocked(reason):
            with patch("agents.analysis_app.monotonic",return_value=10), \
                    patch("agents.analysis_app.fetch_public") as fetch:
                app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),app.clock,10)
                app.update("market")
                report = app.report()
                self.assertEqual(report["market_waits"]["bybit"]["local_blocker"],reason)
                self.assertNotIn("_chart_blocker",json.dumps(report))
                self.assertEqual(report["status"],"HISTORY")
                fetch.assert_not_called()
            app.market_waits.deadlines.clear()

        app.update("bybit")
        self.assertIsNone(app.observed_window("bybit",NOW))
        check_blocked("SHORT_HISTORY")
        # Reproduce the old receipt format without changing any real session.
        from agents import paper_room_observer
        original = paper_room_observer._append
        def legacy(db,source,bars,news,observed,market_time_ms):
            return original(db,source,bars,news,observed,None)
        with patch.object(paper_room_observer,"_append",side_effect=legacy):
            observation(self.root,"bybit",165)
        app.clock = lambda:NOW+timedelta(minutes=825)
        app.update("bybit")
        self.assertEqual(app.failed,set())
        check_blocked("MISSING_MARKET_CLOCK")
        with patch("agents.analysis_app.fetch_public",return_value=market(165)) as fetch:
            app.update("market")
            fetch.assert_called_once_with("BTCUSDT","bybit")
        self.assertNotIn("observed_utc",app.latest)
        audited = app.report()["observations"]["bybit"]
        self.assertEqual(audited["chart_reuse_blocker"],"MISSING_MARKET_CLOCK")
        self.assertEqual(audited["chart_check"],dict(bars=200, direct=2, backfilled=164, warmup=34,
                                                    source="PUBLIC", status="MATCHED", differences=0))

    def test_chart_check_covers_old_candles_and_isolates_reference_revisions(self):
        other = observation(self.root,"okx")
        for venue in ("bybit","okx"):
            observation(self.root,venue,164)
        now = NOW+timedelta(minutes=820)
        app = Research(history(2016), public=True, compare_okx=True,
                       observers=dict(bybit=self.paths,okx=other),clock=lambda:now)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        raw = market(164)
        with patch("agents.analysis_app.fetch_public",side_effect=[raw,okx(raw["result"]["list"][1:])]):
            app.update("market")
            app.update("reference")
        for venue in ("bybit","okx"):
            app.update(venue)
        first = app.reference["bars"][0]
        first["high"] += 1
        first["volume"] += 1
        app.reference["bars"][48]["low"] -= 1
        views = app.report()["observations"]
        self.assertEqual(views["bybit"]["chart_check"]["status"],"MATCHED")
        self.assertEqual(views["okx"]["chart_check"],dict(bars=200, direct=2, backfilled=163, warmup=35,
                         source="PUBLIC", status="DIFFERENT", differences=2, fields=["high","volume"],
                         first_close_ms=first["timestamp_ms"]+300000))
        app.reference["close_ms"] -= 300000
        self.assertNotIn("chart_check",app.report()["observations"]["okx"])
        app.clock = lambda:now+timedelta(minutes=5)
        expired = app.report()["observations"]
        for view in expired.values():
            self.assertNotIn("chart_check",view)
            self.assertNotIn("_price_window",view)

    def test_chart_review_requires_a_verified_current_bybit_ballot_and_its_exact_window(self):
        seed = workspace_seed()
        journal, training = journal_fixture(self.root, self.paths, rows=seed)
        app = Research(history(2016), public=True, training=read_history(training), daily=True,
                       observers=dict(bybit=(*self.paths,journal,training)), clock=lambda:NOW)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        app.update("bybit")
        view = app.observations["bybit"]
        before = json.dumps(view)
        self.assertNotIn("chart_review",app.report()["observations"]["bybit"])
        with patch("agents.analysis_app.fetch_public",return_value=market()):
            app.update("market")
        primary = app.latest
        short = app.report()["observations"]["bybit"]
        self.assertEqual(short["chart_reuse_blocker"],"SHORT_HISTORY")
        self.assertEqual(short["chart_check"],dict(bars=55, direct=1, backfilled=0, warmup=54,
                                                 source="PUBLIC", status="MATCHED", differences=0))
        with patch("agents.analysis_observers.summarize",side_effect=AssertionError("replay")):
            report = app.report()
        self.assertEqual(report["observations"]["bybit"]["chart_review"],"MATCHED")
        ballot, = report["observations"]["bybit"]["chart_ballots"]
        self.assertEqual(ballot,dict(close_ms=primary["close_ms"],recorded_utc=NOW.isoformat(),
            proposal=primary["meeting"]["verdict"],review=primary["meeting"]["review"],
            decision=primary["models"]["decision"],reason=primary["models"]["reason"],
            votes={v["agent"]:dict(decision=v["decision"],reason=v["reason"],probabilities=v["probabilities"])
                   for v in primary["models"]["votes"]}))
        # A verified publication should only encode the large ballot window
        # during the audit. Repeated conditional reads still get fresh health.
        key = json.dumps([primary["close_ms"],[ballot]],allow_nan=False,separators=(",",":")).encode()
        expected = sha256(key).hexdigest()
        with patch("agents.analysis_app.ballot_version",side_effect=AssertionError("rehash")):
            for seconds in (0,5,20):
                app.clock = lambda:NOW+timedelta(seconds=seconds)
                fresh = app.report()
                payload,version = _analysis_response(fresh,[expected])
                self.assertEqual(version,expected)
                result = json.loads(payload)
                self.assertEqual(result["asof"],app.clock().isoformat())
                self.assertTrue(result["observations"]["bybit"]["chart_ballots_unchanged"])
                self.assertNotIn("chart_ballots",result["observations"]["bybit"])
                self.assertNotIn("chart_ballot_version",result["observations"]["bybit"])
                self.assertEqual(fresh["observations"]["bybit"]["chart_ballots"],[ballot])
            app.clock = lambda:NOW+timedelta(minutes=5)
            stale,version = _analysis_response(app.report(),[expected])
            self.assertIsNone(version)
            self.assertNotIn("chart_ballots_unchanged",json.loads(stale)["observations"]["bybit"])
        app.clock = lambda:NOW
        self.assertNotIn("_ballot_window",json.dumps(report))
        self.assertNotIn("_meeting_key",json.dumps(report))
        self.assertNotIn("chart_review",report["market"])
        self.assertFalse(report["orders_enabled"])
        def compare(chart, now=NOW, **changes):
            result = observation_status(dict(view,**changes),now,primary=chart)
            self.assertNotIn("_meeting_key",json.dumps(result))
            return result.get("chart_review")
        # Hold the decision and inputs constant while changing the exact evidence.
        for change in ("training_sha256","peer_reviews"):
            altered = dict(primary["models"], **{change:None})
            self.assertEqual(compare(dict(primary,models=altered)),"DIFFERENT")
        rows = list(primary["bars"])
        rows[-55] = dict(rows[-55],volume=0.)
        self.assertEqual(compare(dict(primary,bars=rows)),"DIFFERENT")
        changed = observation_status(view,NOW,primary=dict(primary,bars=rows))
        self.assertIn("chart_coverage",changed)
        self.assertNotIn("chart_ballots",changed)
        self.assertNotIn("chart_ballots",observation_status(view,NOW+timedelta(minutes=5),primary=primary))
        self.assertNotIn("chart_ballots",observation_status(dict(view,forecasts=dict(status="UNVERIFIED")),NOW,primary=primary))
        self.assertIsNone(compare(dict(primary,close_ms=primary["close_ms"]-300000)))
        self.assertIsNone(compare(dict(primary,models=None)))
        self.assertIsNone(compare(primary,NOW+timedelta(minutes=5)))
        self.assertIsNone(compare(primary,incident=dict(recovery="PENDING")))
        self.assertIsNone(compare(primary,forecasts=dict(status="UNVERIFIED")))
        self.assertEqual(json.dumps(view),before)
        app.observations["okx"] = view
        app.observers["okx"] = app.observers["bybit"]
        app.next_attempt["okx"] = float("inf")
        self.assertNotIn("chart_review",app.report()["observations"]["okx"])
        self.assertNotIn("chart_ballots",app.report()["observations"]["okx"])
        app.public = False
        self.assertNotIn("chart_review",app.report()["observations"]["bybit"])

    def test_chart_ballots_exclude_gaps_unrecorded_and_pending_closes(self):
        journal,seed = journal_fixture(self.root,self.paths)
        model = DailyModels.from_history(read_history(seed))
        observation(self.root,"bybit",2)
        observation(self.root,"bybit",3)
        issued = NOW+timedelta(minutes=15,seconds=27)
        record(*self.paths,journal,model,clock=lambda:issued)
        observation(self.root,"bybit",4)
        now = NOW+timedelta(minutes=20)
        raw = ObservationLog("bybit",*self.paths,journal,seed).read(lambda:now,with_chart=True)
        bars = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True)["_evidence"][0]
        primary = dict(bars=bars,close_ms=raw["close_ms"],models=None)
        report = observation_status(raw,now,primary=primary)
        self.assertEqual(report["chart_coverage"]["recovered_close_ms"],[raw["close_ms"]-900000])
        self.assertEqual([(b["close_ms"],b["recorded_utc"]) for b in report["chart_ballots"]],
                         [(raw["close_ms"]-1200000,NOW.isoformat()),(raw["close_ms"]-300000,issued.isoformat())])
        self.assertNotIn("_ballot_window",report)
        mismatch = observation_status(raw,now,primary=dict(primary,bars=bars[1:]))
        self.assertNotIn("chart_ballots",mismatch)
        self.assertNotIn("chart_ballot_version",mismatch)
        # A delayed journal append changes the representation but not the
        # close. Prior clients must receive the complete updated list.
        _,old = _analysis_response(dict(observations=dict(bybit=report)),None)
        now += timedelta(seconds=4)
        record(*self.paths,journal,model,clock=lambda:now)
        updated = ObservationLog("bybit",*self.paths,journal,seed).read(lambda:now,with_chart=True)
        current = observation_status(updated,now,primary=primary)
        full,version = _analysis_response(dict(observations=dict(bybit=current)),[old])
        self.assertNotEqual(old,version)
        refreshed = json.loads(full)["observations"]["bybit"]
        self.assertNotIn("chart_ballot_version",refreshed)
        self.assertEqual(refreshed["chart_ballots"][-1]["recorded_utc"],now.isoformat())
        self.assertEqual(len(report["chart_ballots"]),2)
        self.assertEqual(len(current["chart_ballots"]),3)

    def test_journal_refresh_rechecks_the_same_market_after_forecast_commit(self):
        journal,seed = journal_fixture(self.root,self.paths,rows=workspace_seed())
        model = DailyModels.from_history(read_history(seed))
        observation(self.root,"bybit",1)
        close = NOW + timedelta(minutes=5,seconds=-10)
        now = close + timedelta(seconds=54)
        app = Research(history(2016),public=True,daily=True,training=read_history(seed),
                       observers=dict(bybit=(*self.paths,journal,seed)),clock=lambda:now)
        app.next_attempt["news"] = float("inf")
        with patch("agents.analysis_app.fetch_public",return_value=market(1)) as fetch, \
                patch("agents.analysis_app.monotonic",return_value=54) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            app.update("market")
            self.assertEqual(app.report()["pending"],["bybit"])
            app.update("bybit")
            frozen = app.report()
            old = frozen["observations"]["bybit"]
            self.assertEqual(old["delayed"]["awaiting_record"],1)
            self.assertNotIn("chart_review",old)
            self.assertEqual(frozen["journal_refresh_ms"],14000)
            now = close + timedelta(seconds=61)
            tick.return_value = 61
            record(*self.paths,journal,model,clock=lambda:now)
            stored = journal.read_bytes()
            self.assertEqual(app.report()["journal_refresh_ms"],7000)
            now = close + timedelta(seconds=68)
            tick.return_value = 68
            self.assertEqual(app.report()["pending"],["bybit"])
            app.update("bybit")
            refreshed = app.report()
            new = refreshed["observations"]["bybit"]
            self.assertIsNone(refreshed["journal_refresh_ms"])
            self.assertEqual(new["chart_review"],"MATCHED")
            self.assertEqual(new["delayed"]["awaiting_record"],0)
            self.assertEqual(new["chart_check"],old["chart_check"])
            self.assertIs(refreshed["market"],frozen["market"])
            self.assertNotIn("chart_review",old)
            self.assertEqual(journal.read_bytes(),stored)
            fetch.assert_called_once_with("BTCUSDT","bybit")
            self.assertEqual(worker.call_count,2)

    def test_forecast_clock_counts_only_recorded_votes_even_after_a_new_direct_close(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        model = DailyModels.from_history(read_history(seed))
        observation(self.root,"bybit",1)
        issued = NOW+timedelta(minutes=5,seconds=21,microseconds=4321)
        record(*self.paths,journal,model,clock=lambda:issued)
        observation(self.root,"bybit",2)
        now = NOW+timedelta(minutes=10)
        view = reader.read(lambda:now)
        self.assertNotIn("_meeting_key",view)
        timing = view["forecasts"]["forecast_timing"]
        self.assertEqual(timing,inspect(*self.paths,journal,model,clock=lambda:now)["forecast_timing"])
        self.assertEqual((view["observations"],timing["samples"]),(3,2))
        self.assertEqual(timing["latest"]["signal_ms"]+600000,view["close_ms"])
        self.assertEqual(timing["latest"]["close_to_observation_us"],10_000_000)
        self.assertEqual(timing["latest"]["observation_to_issue_us"],21_004_321)
        self.assertEqual(timing["p95_elapsed_us"],31_004_321)
        self.assertEqual(timing["tightest"]["remaining_us"],268_995_679)

    def test_delayed_projection_reuses_receipts_and_keeps_the_book_separate(self):
        before = self.read()
        self.assertNotIn("delayed",before)
        self.assertNotIn("forecasts",before)
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        model = DailyModels.from_history(read_history(seed))
        first = reader.read(lambda:NOW)
        self.assertEqual(first["ledger"],before["ledger"])
        self.assertEqual(first["delayed"]["recorded"],1)
        self.assertTrue(first["delayed"]["scenarios"]["base"]["rules"]["pending"])
        observation(self.root,"bybit",1)
        second = reader.read(lambda:NOW+timedelta(minutes=5))
        self.assertEqual(second["delayed"]["awaiting_record"],1)
        self.assertIsNotNone(second["ledger"]["entry"])
        self.assertFalse(second["delayed"]["scenarios"]["base"]["rules"]["open"])
        observation(self.root,"bybit",3)
        now = NOW+timedelta(minutes=15)
        record(*self.paths,journal,model,clock=lambda:now)
        files = [*self.paths,journal,seed]
        saved = [p.read_bytes() for p in files]
        with patch("socket.socket",side_effect=AssertionError("network")):
            delayed = reader.read(lambda:now)["delayed"]
        self.assertEqual([p.read_bytes() for p in files],saved)
        expected = inspect(*self.paths,journal,model,clock=lambda:now)["delayed"]
        self.assertEqual(delayed["status"],"VERIFIED")
        self.assertEqual(delayed["screen"],"BLOCKED")
        self.assertEqual((delayed["market_gaps"],delayed["missing_records"],delayed["awaiting_record"]),(1,1,0))
        self.assertFalse(delayed["used_for_book"] or delayed["orders_enabled"] or delayed["validated_edge"])
        self.assertEqual(delayed["closed_cost_change"],{"rules":None,"reviewed":None})
        for cost in ("base","double_cost"):
            pair = delayed["scenarios"][cost]
            self.assertEqual(pair["realized_increment_usdt"],expected["scenarios"][cost]["realized_increment_usdt"])
            self.assertEqual(pair["increment_pct_points"],expected["scenarios"][cost]["increment_pct_points"])
            self.assertEqual(pair["realized_increment_usdt"],0)
            self.assertNotEqual(pair["increment_pct_points"],0)
            self.assertTrue(pair["rules"]["open"])
            self.assertGreater(pair["rules"]["costs"],0)
            self.assertFalse(any(pair["rules"]["closed_parts"].values()))
            for name in ("rules","reviewed"):
                item = delayed["scenarios"][cost][name]
                ref = expected["scenarios"][cost][name]
                self.assertEqual(item["costs"],ref["settlement"]["total"])
                self.assertEqual(item["unrealized"],ref["settlement"]["unrealized"])
                self.assertEqual(item["closed"],ref["summary"]["closed_trades"])
                self.assertEqual(item["failures"],ref["failures"])
                self.assertEqual(item["recovered"],ref["reconstructed_attempts"])
        self.assertGreater(delayed["scenarios"]["double_cost"]["rules"]["costs"],
                           delayed["scenarios"]["base"]["rules"]["costs"])
        for token in ("sha256","discussion","votes.sqlite",str(self.root),"articles","weights",
                      "closed_reviews","last_execution","veto_votes","open_positions","quantity"):
            self.assertNotIn(token,json.dumps(delayed))

    def test_closed_cost_change_uses_only_settled_legs_and_allows_different_paths(self):
        from agents.analysis_observers import _closed_cost_change
        base = dict(closed=2,realized=2.,costs=5.,open=True,closed_parts=dict(
            signal_move=4.,entry_wait=-1.,exit_wait=1.,retry_move=1.,fees=1.,spread=.5,slippage=1.5))
        stress = dict(closed=1,realized=-1.,costs=9.,open=True,closed_parts=dict(
            signal_move=6.,entry_wait=-2.,exit_wait=2.,retry_move=-1.,fees=2.,spread=1.,slippage=3.))
        self.assertEqual(_closed_cost_change(base,stress),dict(gross=0.,costs=3.,realized=-3.))
        changed = dict(stress,realized=-2.,closed_parts=dict(stress["closed_parts"],exit_wait=1.))
        self.assertEqual(_closed_cost_change(base,changed),dict(gross=-1.,costs=3.,realized=-4.))
        for a,b in ((dict(closed=0),stress),(base,dict(closed=0))):
            self.assertIsNone(_closed_cost_change(a,b))
        with self.assertRaisesRegex(ValueError,"CLOSED_COST_MISMATCH"):
            _closed_cost_change(base,dict(stress,realized=-.99))

    def test_delayed_comparison_reconciles_retry_gap_and_veto_without_position_details(self):
        from agents.paper_room_delayed import compare
        if __package__:
            from .test_paper_room import candles
            from .test_paper_room_delayed import sample
        else:
            from test_paper_room import candles
            from test_paper_room_delayed import sample
        rows = candles(64)
        rows[56].update(low=103.,close=103.,volume=0.)
        for gaps,decision,group in (((),"WAIT","vetoed"),((),"LONG","confirmed"),((58,),"WAIT","gap")):
            report = compare(*sample(rows,gaps=gaps,decision=decision))
            for raw in report["scenarios"].values():
                pair = _delayed_pair(raw)
                control = pair["rules"]
                parts = control["closed_parts"]
                self.assertNotEqual(parts["retry_move"],0)
                self.assertAlmostEqual(sum(parts[k] for k in ("signal_move","entry_wait","exit_wait","retry_move"))
                                       - parts["fees"]-parts["spread"]-parts["slippage"],control["realized"])
                self.assertEqual(control["closed_with_gaps"],int(bool(gaps)))
                for run in (control,pair["reviewed"]):
                    groups = run["closed_coverage"]
                    self.assertEqual(set(groups),{"direct","other_gap","recovered_fill"})
                    self.assertEqual(sum(g["closed"] for g in groups.values()),run["closed"])
                    self.assertAlmostEqual(sum(g["realized_pnl"] for g in groups.values()),run["realized"])
                outcomes = pair["control_outcomes"]
                self.assertEqual(sum(g["closed"] for g in outcomes.values()),control["closed"])
                self.assertEqual(outcomes[group]["closed"],1)
                self.assertAlmostEqual(outcomes[group]["realized_pnl"],control["realized"],delta=1e-8)
                self.assertAlmostEqual(pair["realized_increment_usdt"],
                                       pair["reviewed"]["realized"]-control["realized"],delta=1e-8)
                self.assertNotIn("latest",json.dumps(pair))
                self.assertNotIn("veto_votes",json.dumps(pair))
                raw["control_outcomes"]["gap"]["realized_pnl"] += .01
                with self.assertRaisesRegex(ValueError,"DELAYED_CONTROL_GAP_MISMATCH"):
                    _delayed_pair(raw)

    def test_recorded_proposal_keeps_rule_ballots_and_only_public_contrasts(self):
        journal,seed = journal_fixture(self.root,self.paths)
        model = DailyModels.from_history(read_history(seed))
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        f = reader.read(lambda:NOW)["forecasts"]
        self.assertEqual(f["consensus"]["LONG"], dict(proposed=1, excluded=0, CONFIRMED=0,
            DISAGREEMENT=1, NO_CONFIRMATION=0, INCOMPLETE_EVIDENCE=0))
        self.assertFalse(any(f["consensus"]["SHORT"].values()))
        self.assertFalse(any(f["consensus"]["WAIT"].values()))
        proposal, = f["proposals"]
        reference = inspect(*self.paths,journal,model,clock=lambda:NOW)
        last = reference["last_proposal"]
        self.assertEqual(proposal["close_ms"],last["signal_ms"]+300000)
        self.assertEqual(proposal["observed_utc"],NOW.isoformat())
        self.assertEqual(proposal["recorded_utc"],last["recorded_utc"])
        self.assertEqual(proposal["proposal"],"LONG")
        self.assertEqual(proposal["reason"],"DISAGREEMENT")
        self.assertEqual(proposal["decision"],"WAIT")
        self.assertEqual(len(proposal["rules"]),6)
        limits = reference["fit_scores"][0]["joint_vote_limits"]
        for row,expected in zip(proposal["traders"],last["traders"],strict=True):
            self.assertEqual(row["decision"],expected["decision"])
            self.assertEqual(row["bound"],limits["bounds"][expected["agent"]]["LONG"])
            self.assertEqual(row["contrast"],{k:v for k,v in expected["contrast"].items()
                                               if k not in ("terms","log_ratio")})
        observation(self.root,"bybit",1)
        self.assertEqual(reader.read(lambda:NOW+timedelta(minutes=5))["forecasts"]["proposals"],[proposal])
        for token in ("terms","training_sha256","features","weights","log_ratio"):
            self.assertNotIn(token,json.dumps(proposal))

    def test_entry_keeps_the_signal_vote_from_pending_to_closed_without_newer_votes(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        pending = reader.read(lambda:NOW)
        review, = pending["forecasts"]["entry_reviews"]
        signal, = pending["forecasts"]["proposals"]
        with closing(sqlite3.connect(journal)) as db:
            payload, = db.execute("SELECT payload FROM votes WHERE stamp=?", (review["close_ms"]-300000,)).fetchone()
        votes = json.loads(payload)["discussion"]["votes"]
        details = {v["agent"]:dict(reason=v["reason"],probabilities=v["probabilities"]) for v in votes}
        self.assertEqual(review,dict(close_ms=pending["close_ms"], status="VERIFIED",
            decision="WAIT", reason="DISAGREEMENT", excluded=False, lag_us=10_000_000,
            vote_details=details,
            recorded_utc=NOW.isoformat(), votes={v["agent"]:v["decision"] for v in signal["traders"]}))
        self.assertEqual(pending["forecasts"]["entry_assessments"],[
            dict(close_ms=review["close_ms"], proposal="LONG", assessment=signal["assessment"])])
        for step in (1,13):
            observation(self.root,"bybit",step)
            view = reader.read(lambda:NOW+timedelta(minutes=5*step))
            self.assertEqual(view["forecasts"]["entry_reviews"],[review])
            outcome, = view["forecasts"]["entry_assessments"]
            self.assertEqual(outcome["assessment"]["status"],"pending" if step==1 else "gap")
            book = view["ledger"]
            stamp = book["entry"]["open_ms"] if step==1 else book["closed"]["recent"][0]["entry_ms"]
            self.assertEqual(stamp,review["close_ms"])
        self.assertNotIn("training_sha256",json.dumps(review))

    def test_entry_reviews_skip_neighbors_and_distinguish_recovery_delay_and_missing(self):
        start = int(NOW.timestamp()*1000)-10_000
        history = [dict(timestamp_ms=start+(i-55)*300000) for i in range(69)]
        steps = [dict(next_intent=dict(side="BUY")) for _ in range(15)]
        receipts = {i:() for i in range(54,69) if i!=55}
        stamps = [start+i*300000 for i in range(15)]
        ledger = dict(pending="BUY",entry=None,
                      recent=[dict(open_ms=stamps[i],side="BUY") for i in (0,1,2,3)]+
                             [dict(open_ms=stamps[4],side="SELL")],
                      closed=dict(recent=[dict(entry_ms=stamps[0])]))
        fits = [dict(training_sha256=k,joint_vote_limits=dict(excluded_consensus=excluded))
                for k,excluded in (("old",["LONG"]),("new",[]))]
        records = {i:(NOW+timedelta(minutes=(i-54)*5),
                      dict(training_sha256="new",decision="LONG",reason="CONFIRMED",votes=[]))
                   for i in range(57,68)}
        records[54] = NOW,dict(training_sha256="old",decision="WAIT",reason="INCOMPLETE_EVIDENCE",votes=[
            dict(agent="ORBIT",decision="WAIT",reason="MISSING_FEATURE",probabilities=None,features=None)])
        def reviews(now):
            return _entry_reviews((history,steps,receipts),ledger,records,fits,now)
        rows = reviews(NOW+timedelta(minutes=70))
        self.assertEqual([row["close_ms"] for row in rows],[stamps[i] for i in (14,3,2,1,0)])
        self.assertEqual([row["status"] for row in rows],
                         ["AWAITING_RECORD","VERIFIED","MISSING","RECOVERED","VERIFIED"])
        for i in (0,2,3):
            self.assertEqual(set(rows[i]),{"close_ms","status"})
        self.assertTrue(rows[-1]["excluded"])
        self.assertEqual(rows[-1]["vote_details"],{"ORBIT":dict(reason="MISSING_FEATURE",probabilities=None)})
        self.assertFalse(rows[1]["excluded"])
        self.assertEqual(rows[1]["decision"],"LONG")
        self.assertEqual(reviews(NOW+timedelta(minutes=75))[0]["status"],"MISSING")
        steps[0]["next_intent"] = None
        with self.assertRaisesRegex(ValueError,"MISALIGNED_ENTRY_SIGNAL"):
            reviews(NOW+timedelta(minutes=75))

    def test_consensus_audit_separates_rule_holds_and_overlapping_fit_limits(self):
        fits = [dict(training_sha256=name, joint_vote_limits=dict(excluded_consensus=excluded))
                for name,excluded in (("first",["LONG"]),("next",["SHORT"]))]
        steps,records = [],{}
        evidence = [],steps,{}
        def add(fit,side,reason,review="CONSENSUS"):
            records[len(steps)+54] = NOW,dict(training_sha256=fit,reason=reason)
            steps.append(dict(meeting=dict(verdict=side,review=review)))
        add("first","WAIT","RISK_VETO","VOLATILITY_VETO")
        add("first","WAIT","DISAGREEMENT","NO_CONSENSUS")
        add("first","WAIT","NO_CONFIRMATION","VOLUME_UNCONFIRMED")
        missing = _consensus_audit(evidence,records,fits)
        self.assertFalse(any(missing["LONG"].values()))
        self.assertEqual(missing["WAIT"],dict(VOLATILITY_VETO=1,NO_CONSENSUS=1,VOLUME_UNCONFIRMED=1))
        for _ in range(9):
            add("first","LONG","NO_CONFIRMATION")
        add("first","SHORT","CONFIRMED")
        add("next","SHORT","INCOMPLETE_EVIDENCE")
        add("next","LONG","DISAGREEMENT")
        add("next","LONG","CONFIRMED")
        result = _consensus_audit(evidence,records,fits)
        self.assertEqual(result["LONG"],dict(proposed=11,excluded=9,CONFIRMED=1,
                         DISAGREEMENT=1,NO_CONFIRMATION=9,INCOMPLETE_EVIDENCE=0))
        self.assertEqual(result["SHORT"],dict(proposed=2,excluded=1,CONFIRMED=1,
                         DISAGREEMENT=0,NO_CONFIRMATION=0,INCOMPLETE_EVIDENCE=1))
        add("next","SHORT","CONFIRMED")
        with self.assertRaisesRegex(ValueError,"EXCLUDED_CONSENSUS_CONFIRMED"):
            _consensus_audit(evidence,records,fits)

    def test_proposal_selection_uses_its_own_fit_and_only_recorded_directions(self):
        rows = history(2016+293)
        bars = rows[2016-54:]
        models = DailyModels.from_history(rows[:2016]).bind(bars)
        self.assertEqual(len(models.panels),2)
        fits = [dict(training_sha256=p.training_sha256,joint_vote_limits=joint_vote_limits(p))
                for p in models.panels]
        steps = [None]*(len(bars)-54)
        receipts,records = {},{}
        evidence = bars,steps,receipts
        self.assertEqual(_recent_proposals(evidence,records,models,fits),[])
        for i in range(len(bars)-14,len(bars)):
            side = "WAIT" if i==len(bars)-2 else "SHORT" if i%2 else "LONG"
            steps[i-54] = dict(meeting=dict(verdict=side,analysis=dict(agents=[])))
            if i==len(bars)-3:
                continue
            t = bars[i]["timestamp_ms"]
            when = NOW+timedelta(minutes=i*5)
            receipts[i] = (when,None)
            window = bars[i-54:i+1]
            if i==len(bars)-1:
                window[-1] = dict(window[-1],volume=0.)
            records[i] = when,models.discuss(window,side,False)
        recent = _recent_proposals(evidence,records,models,fits)
        selected = [i for i in reversed(records) if steps[i-54]["meeting"]["verdict"]!="WAIT"][:8]
        self.assertEqual([x["close_ms"] for x in recent],[bars[i]["timestamp_ms"]+300000 for i in selected])
        self.assertEqual(len(set(x["trained_close_ms"] for x in recent)),2)
        self.assertIsNone(recent[0]["traders"][1]["contrast"])
        for item in recent:
            panel = models.panel_for(item["close_ms"]-300000)
            self.assertEqual(item["trained_close_ms"],panel.models[0].trained_through_ms+300000)
            limits = joint_vote_limits(panel)
            self.assertEqual(item["excluded"],item["proposal"] in limits["excluded_consensus"])
            for row in item["traders"]:
                self.assertEqual(row["bound"],limits["bounds"][row["agent"]][item["proposal"]])

    def test_proposal_windows_reserve_both_sides_even_without_a_vote_or_complete_outcome(self):
        bars = history(54+48)
        for bar in bars:
            bar["open"] = 100.
        bars[54+8]["open"] = 101.
        sides = {0:"LONG",8:"SHORT",9:"SHORT",10:"LONG",11:"LONG",19:"SHORT",
                 20:"LONG",28:"LONG",37:"SHORT",46:"SHORT"}
        steps = [dict(meeting=dict(verdict=sides.get(j,"WAIT"))) for j in range(48)]
        receipts = {54+j:(NOW+timedelta(minutes=5*j),None) for j in range(48) if j not in (9,25,47)}
        records = {i:(stamp,dict(training_sha256="a" if i<62 else "b",votes=[
            dict(agent=name,probabilities=dict(LONG=.4,SHORT=.3,WAIT=.3))
            for name in ("ATLAS","ORBIT","ECHO")])) for i,(stamp,_) in receipts.items() if i!=64}
        records[54+28][1]["votes"][1]["probabilities"] = None
        evidence = bars,steps,receipts
        study = signal_skill(evidence,records,len(bars)-1,{"a":(.3,.2,.5),"b":(.2,.4,.4)})
        def close(j):
            return bars[54+j]["timestamp_ms"]+300000
        recent = {j:dict(close_ms=close(j),proposal=s) for j,s in sides.items() if j+54 in records}
        _proposal_windows(evidence,records,study,list(recent.values()))
        results = {j:r["assessment"] for j,r in recent.items()}
        self.assertEqual({j:r["status"] for j,r in results.items()},
            {0:"scored",8:"overlap",11:"overlap",19:"gap",20:"overlap",28:"incomplete",37:"scored",46:"pending"})
        self.assertEqual(results[8],dict(status="overlap",anchor_ms=close(0),through_ms=close(8)))
        self.assertEqual(results[11]["anchor_ms"],close(10))
        self.assertEqual(results[20]["anchor_ms"],close(19))
        self.assertEqual(results[46],dict(status="pending",available_after_ms=close(46)+8*300000))
        self.assertEqual(results[0]["window"]["target"],"LONG")
        self.assertEqual(results[37]["window"]["target"],"WAIT")
        self.assertEqual(results[0]["observed_utc"],receipts[62][0].isoformat())
        for j in (8,11,19,20,28,46):
            self.assertNotIn("window",results[j])
        entries = [dict(close_ms=close(j),status="VERIFIED") for j in (28,11,0)]
        entries.extend([dict(close_ms=close(10),status="MISSING"),dict(close_ms=close(9),status="RECOVERED")])
        latest = [dict(close_ms=close(j),proposal=sides[j]) for j in (46,37,28)]
        assessments = _proposal_windows(evidence,records,study,latest,entries)
        self.assertEqual(assessments,[recent[j] for j in (28,11,0)])
        self.assertEqual(latest,[recent[j] for j in (46,37,28)])
        for proposals in (latest,[]):
            with self.assertRaisesRegex(ValueError,"PROPOSAL_WINDOW_MISMATCH"):
                _proposal_windows(evidence,records,study,proposals,[dict(close_ms=close(37),status="VERIFIED")])
        with self.assertRaisesRegex(ValueError,"PROPOSAL_WINDOW_MISMATCH"):
            _proposal_windows(evidence,records,study,[recent[0],recent[0]])
        with patch.dict(study["sides"]["LONG"],hits=0), self.assertRaisesRegex(ValueError,"PROPOSAL_STUDY"):
            _proposal_windows(evidence,records,study,[])
        with patch.dict(study["sides"]["SHORT"]["excluded"],gap=0), self.assertRaisesRegex(ValueError,"PROPOSAL_STUDY"):
            _proposal_windows(evidence,records,study,[])

    def test_forward_scores_wait_for_exit_and_reconcile_each_forecast(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        model = DailyModels.from_history(read_history(seed))
        first = reader.read(lambda:NOW)["forecasts"]
        stamp = int(NOW.timestamp()//300)*300000
        self.assertEqual(first["next_available_ms"],stamp+8*300000)
        self.assertEqual(first["proposals"][0]["assessment"],
                         dict(status="pending",available_after_ms=stamp+8*300000))
        self.assertEqual(first["window_comparison"],dict(changed=0,reversals=0,recent=[]))
        for step in range(1,9):
            observation(self.root,"bybit",step)
            now = NOW+timedelta(minutes=step*5)
            record(*self.paths,journal,model,clock=lambda:now)
            if step==7:
                early = reader.read(lambda:now)["forecasts"]
                self.assertEqual((early["pending"],early["matured"],early["last"]),(2,0,None))
                self.assertFalse(early["window_comparison"]["recent"])
                self.assertTrue(all(a["brier"] is None for a in early["agents"].values()))
                self.assertEqual(early["uncertainty"]["status"],"AWAITING_OUTCOME")
                self.assertTrue(all(a["class_errors"] is None and a["loss_interval"] is None
                                    for a in early["agents"].values()))
        result = reader.read(lambda:now)["forecasts"]
        ref = inspect(*self.paths,journal,model,clock=lambda:now)
        self.assertEqual((result["recorded"],result["matured"],result["pending"]),(9,1,1))
        self.assertEqual(result["signal_skill"],ref["signal_skill"])
        self.assertEqual(result["signal_skill"]["sides"]["LONG"]["scored"],1)
        outcome, = result["entry_assessments"]
        self.assertEqual(outcome["assessment"]["status"],"scored")
        self.assertEqual(outcome["assessment"]["window"]["start_ms"],stamp+300000)
        self.assertEqual(result["next_available_ms"],stamp+15*300000)
        self.assertEqual(result["last"]["start_ms"],stamp+300000)
        self.assertEqual(result["last"]["end_ms"],stamp+7*300000)
        self.assertEqual(result["last"]["observed_utc"],now.isoformat())
        self.assertEqual(result["class_counts"][result["last"]["target"]],1)
        self.assertEqual(result["last"]["decisions"],ref["last_outcome"]["decisions"])
        self.assertEqual(set(result["agents"]),{"ATLAS","ORBIT","ECHO"})
        for name,a in result["agents"].items():
            self.assertEqual(sum(a["ballots"].values()),9)
            self.assertEqual(a["scored"],1)
            self.assertEqual(result["uncertainty"]["status"],"AVAILABLE")
            bounds = ref["gain_uncertainty"]["bounds"][name]
            self.assertEqual(a["loss_interval"],dict(lower=-bounds["upper"],upper=-bounds["lower"]))
            self.assertAlmostEqual(a["brier"]-a["frequency_brier"],-bounds["observed"])
            profile = ref["agents"][name]["forecast_profile"]
            for side, details in a["class_errors"].items():
                outcome = int(side==result["last"]["target"])
                self.assertEqual(details["observed_frequency"],outcome)
                self.assertEqual(details["mean_probability"],profile["mean_probabilities"][side])
                self.assertEqual(details["mean_reference"],profile["mean_reference"][side])
                self.assertAlmostEqual(details["brier"],(details["mean_probability"]-outcome)**2)
                self.assertAlmostEqual(details["frequency_brier"],(details["mean_reference"]-outcome)**2)
            for key in ("brier","frequency_brier"):
                self.assertIsNotNone(a[key])
                self.assertEqual(a[key],ref["agents"][name][key])
        self.assertFalse(result["validated_edge"] or result["orders_enabled"] or result["used_for_book"])
        for token in ("sha256","discussion","votes.sqlite",str(self.root),"articles","weights","features"):
            self.assertNotIn(token,json.dumps(result))

    def test_training_and_forward_labels_can_reverse_without_changing_the_scored_target(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        anchor = int(NOW.timestamp()//300)*300000
        # The last comparison open falls below the delayed starting price.
        for step in range(1,9):
            raw = market(step)
            for row in raw["result"]["list"]:
                if int(row[0]) == anchor+7*300000:
                    row[1:5] = [99.,99.1,98.9,99.]
            with patch(__name__+".market",return_value=raw):
                observation(self.root,"bybit",step)
        now = NOW+timedelta(minutes=40)
        scores = reader.read(lambda:now)["forecasts"]
        comparison = scores["window_comparison"]
        self.assertEqual((comparison["changed"],comparison["reversals"]),(1,1))
        row, = comparison["recent"]
        self.assertEqual(row["close_ms"],anchor)
        self.assertEqual(row["recorded_utc"],NOW.isoformat())
        self.assertEqual(row["observed_utc"],now.isoformat())
        self.assertEqual(row["decisions"],scores["last"]["decisions"])
        for key,offset,a,b,target in (("training",0,99.99,100.59,"LONG"),("scored",1,100.09,99.,"SHORT")):
            window = row[key]
            self.assertEqual(window["start_ms"],anchor+offset*300000)
            self.assertEqual(window["end_ms"],anchor+(offset+6)*300000)
            self.assertAlmostEqual(window["start_open"],a)
            self.assertAlmostEqual(window["end_open"],b)
            self.assertAlmostEqual(window["move_pct"],100*(b/a-1))
            self.assertEqual(window["target"],target)
        self.assertEqual(scores["class_counts"],dict(LONG=0,WAIT=0,SHORT=1))
        self.assertEqual(scores["last"]["move_pct"],row["scored"]["move_pct"])
        for agent in scores["agents"].values():
            self.assertEqual(agent["class_errors"]["SHORT"]["observed_frequency"],1)

    def test_forward_grid_keeps_gaps_and_missing_records_out_of_scores(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        model = DailyModels.from_history(read_history(seed))
        for step in (2,7,8,14,15):
            observation(self.root,"bybit",step)
            now = NOW+timedelta(minutes=step*5)
            if step==7:
                scores = reader.read(lambda:now)["forecasts"]
                self.assertEqual((scores["awaiting_record"],scores["missing"]),(1,0))
                self.assertEqual(scores["exclusions"]["total"],0)
                expired = reader.read(lambda:now+timedelta(minutes=5))["forecasts"]
                self.assertEqual(expired["exclusions"]["early_missing"],1)
                self.assertEqual(expired["exclusions"]["total"],0)
            if step!=7:
                record(*self.paths,journal,model,clock=lambda:now)
        view = reader.read(lambda:now)
        scores = view["forecasts"]
        self.assertEqual((scores["gap"],scores["missing"],scores["pending"]),(1,1,1))
        excluded = scores["exclusions"]
        self.assertEqual(excluded["reasons"],dict(RECOVERED_SIGNAL=0,UNRECORDED_SIGNAL=1,INTERRUPTED=1))
        self.assertEqual((excluded["total"],excluded["early_missing"],excluded["recovered_bars"]),(2,0,10))
        last,first = excluded["recent"]
        close = int(NOW.timestamp()//300)*300000
        self.assertEqual(last,dict(close_ms=close+7*300000,reason="UNRECORDED_SIGNAL",recorded_utc=None,
                                   recovered_closes_ms=[close+i*300000 for i in range(9,14)]))
        self.assertEqual(first,dict(close_ms=close,reason="INTERRUPTED",recorded_utc=NOW.isoformat(),
                                    recovered_closes_ms=[close+i*300000 for i in (1,3,4,5,6)]))
        self.assertEqual((scores["matured"],scores["last"]),(0,None))
        self.assertEqual(scores["window_comparison"]["recent"],[])
        self.assertEqual(scores["recorded"],view["delayed"]["recorded"])
        self.assertGreater(view["delayed"]["market_gaps"],scores["gap"])
        self.assertTrue(all(a["frequency_brier"] is None for a in scores["agents"].values()))
        self.assertEqual(scores["uncertainty"]["status"],"MISSING_WINDOWS")
        # A later complete interval can supply descriptive losses. It cannot
        # restore a full-grid comparison or reset the seven-bar schedule.
        for step in range(16,23):
            observation(self.root,"bybit",step)
            now = NOW+timedelta(minutes=step*5)
            record(*self.paths,journal,model,clock=lambda:now)
        partial = reader.read(lambda:now)["forecasts"]
        self.assertEqual(partial["uncertainty"]["status"],"MISSING_WINDOWS")
        self.assertEqual(partial["uncertainty"]["elapsed_windows"],3)
        self.assertEqual(partial["matured"],1)
        self.assertEqual(partial["exclusions"],excluded)
        only, = partial["window_comparison"]["recent"]
        self.assertEqual(only["close_ms"],close+14*300000)
        for agent in partial["agents"].values():
            self.assertEqual(agent["scored"],1)
            self.assertIsNone(agent["loss_interval"])
            self.assertAlmostEqual(sum(r["brier"] for r in agent["class_errors"].values()),agent["brier"])

    def test_one_recovered_signal_can_exclude_two_elapsed_windows(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        for step in (*range(1,7),*range(8,16)):
            observation(self.root,"bybit",step)
        now = NOW+timedelta(minutes=75)
        scores = reader.read(lambda:now)["forecasts"]
        detail = scores["exclusions"]
        self.assertEqual((detail["total"],detail["recovered_bars"],detail["early_missing"]),(2,1,1))
        self.assertEqual(detail["reasons"],dict(RECOVERED_SIGNAL=1,UNRECORDED_SIGNAL=0,INTERRUPTED=1))
        last,previous = detail["recent"]
        self.assertEqual(last["reason"],"RECOVERED_SIGNAL")
        self.assertEqual(last["recovered_closes_ms"],[last["close_ms"]])
        self.assertEqual(previous["recovered_closes_ms"],last["recovered_closes_ms"])
        self.assertEqual(scores["uncertainty"]["elapsed_windows"],2)
        raw = reader.read(lambda:now,with_chart=True)
        rows = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True)["_evidence"][0]
        primary = dict(close_ms=raw["close_ms"],bars=rows,models=None)
        gap, = observation_status(raw,now,primary=primary)["chart_gaps"]
        self.assertEqual(gap["excluded_signals_ms"],[previous["close_ms"],last["close_ms"]])
        # Prices still match when only a training input predating this chart is missing.
        short = dict(primary,bars=rows[1:])
        gap, = observation_status(raw,now,primary=short)["chart_gaps"]
        self.assertNotIn("excluded_signals_ms",gap)
        self.assertNotIn("excluded_signals_ms",raw["_receipt_window"][1][0])

    def test_score_history_is_bounded_without_truncating_the_exclusion_counts(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        observation(self.root,"bybit",71)
        scores = reader.read(lambda:NOW+timedelta(minutes=355))["forecasts"]
        detail = scores["exclusions"]
        self.assertEqual((detail["total"],detail["recovered_bars"]),(10,70))
        self.assertEqual(detail["reasons"],dict(RECOVERED_SIGNAL=9,UNRECORDED_SIGNAL=0,INTERRUPTED=1))
        close = int(NOW.timestamp()//300)*300000
        self.assertEqual([r["close_ms"] for r in detail["recent"]],
                         [close+i*300000 for i in range(63,7,-7)])

    def test_invalid_forward_score_projection_cannot_replace_verified_history(self):
        from agents.analysis_observers import summarize
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        model = DailyModels.from_history(read_history(seed))
        for step in range(1,9):
            observation(self.root,"bybit",step)
            now = NOW+timedelta(minutes=step*5)
            record(*self.paths,journal,model,clock=lambda:now)
        valid = reader.read(lambda:now)
        pin = reader.prefix["votes"]
        for key in ("proposal_loss","proposal_span","class_counts","gain_uncertainty","gap","missing","pending","awaiting_record",
                    "elapsed_windows","last_outcome","start_ms","target","move_pct","decisions","observed_utc"):
            def corrupt(*args,**kwargs):
                result = summarize(*args,**kwargs)
                if key=="proposal_loss":
                    result["signal_skill"]["sides"]["LONG"]["scores"]["forecasts"]["mean"]["brier"] += .1
                elif key=="proposal_span":
                    result["signal_skill"]["span_bars"] -= 1
                elif key=="class_counts":
                    result[key]["WAIT"] += 1
                elif key=="gain_uncertainty":
                    result[key]["bounds"]["ORBIT"]["observed"] += .1
                elif key=="elapsed_windows":
                    result["gain_uncertainty"][key] += 1
                elif key=="last_outcome":
                    result[key] = None
                elif key in result["last_outcome"]:
                    result["last_outcome"][key] = None
                else:
                    result[key] += 1
                return result
            with patch("agents.analysis_observers.summarize",side_effect=corrupt), self.assertLogs(level="WARNING"):
                invalid = reader.read(lambda:now)
            self.assertEqual(invalid["forecasts"],{"status":"UNVERIFIED"})
            self.assertEqual(invalid["ledger"],valid["ledger"])
            self.assertEqual(reader.prefix["votes"],pin)
        self.assertEqual(reader.read(lambda:now)["forecasts"],valid["forecasts"])

    def pending_journal(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        reader.read(lambda:NOW)
        observation(self.root,"bybit",1)
        return reader,journal,seed,DailyModels.from_history(read_history(seed))

    def test_concurrent_vote_during_scoring_replays_only_the_verified_append(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5,seconds=48)
        def race(*args,**kwargs):
            nonlocal now
            result = summarize(*args,**kwargs)
            if result["recorded"]==1:
                now += timedelta(seconds=4)
                record(*self.paths,journal,model,clock=lambda:now)
            return result
        with patch("agents.analysis_observers.summarize",side_effect=race) as check, \
                patch("socket.socket",side_effect=AssertionError("network")):
            refreshed = reader.read(lambda:now,with_chart=True,retry_poll_append=True)
        self.assertEqual(check.call_count,2)
        self.assertEqual(refreshed["delayed"]["recorded"],2)
        self.assertEqual(refreshed["forecasts"]["latest_record_utc"],now.isoformat())
        self.assertEqual(reader.prefix["votes"][0],2)
        self.assertEqual(refreshed,reader.read(lambda:now,with_chart=True))

    def test_concurrent_vote_committed_before_snapshot_gets_a_fresh_clock(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5)
        def race(*args,**kwargs):
            nonlocal now
            if check.call_count==1:
                now += timedelta(seconds=1)
                record(*self.paths,journal,model,clock=lambda:now)
            return summarize(*args,**kwargs)
        with patch("agents.analysis_observers.summarize",side_effect=race) as check:
            view = reader.read(lambda:now,retry_poll_append=True)
        self.assertEqual(check.call_count,2)
        self.assertEqual(view["forecasts"]["checked"],now.isoformat())
        self.assertEqual(view["delayed"]["awaiting_record"],0)

    def test_concurrent_vote_training_change_or_replacement_cannot_advance_pin(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5)
        pin = reader.prefix["votes"]
        before = journal.read_bytes()
        for changed in ("training","replacement","static","single_read"):
            journal.write_bytes(before)
            def race(*args,**kwargs):
                result = summarize(*args,**kwargs)
                if changed=="static":
                    raise ValueError("VOTE_INPUT_CHANGED")
                record(*self.paths,journal,model,clock=lambda:now)
                if changed in ("training","replacement"):
                    dest = seed if changed=="training" else journal
                    other = self.root/"replacement"
                    other.write_bytes(dest.read_bytes())
                    other.replace(dest)
                return result
            with self.subTest(changed=changed), patch("agents.analysis_observers.summarize",side_effect=race) as check, \
                    self.assertLogs(level="WARNING"):
                view = reader.read(lambda:now,retry_poll_append=changed!="single_read")
                self.assertEqual(check.call_count,1)
                self.assertEqual(view["forecasts"],{"status":"UNVERIFIED"})
                self.assertEqual(reader.prefix["votes"],pin)

    def test_concurrent_vote_replay_rejects_corruption_without_a_third_attempt(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5)
        pin = reader.prefix["votes"]
        def corrupt(*args,**kwargs):
            result = summarize(*args,**kwargs)
            if check.call_count==1:
                record(*self.paths,journal,model,clock=lambda:now)
                with closing(sqlite3.connect(journal)) as db,db:
                    db.execute("UPDATE votes SET payload='private' WHERE stamp=(SELECT min(stamp) FROM votes)")
            return result
        with patch("agents.analysis_observers.summarize",side_effect=corrupt) as check, \
                self.assertLogs(level="WARNING") as logs:
            view = reader.read(lambda:now,retry_poll_append=True)
        self.assertEqual(check.call_count,2)
        self.assertEqual(view["delayed"],{"status":"UNVERIFIED"})
        self.assertEqual(reader.prefix["votes"],pin)
        self.assertEqual(view["observations"],2)
        self.assertIn("VOTE_MISMATCH",str(logs.output))
        self.assertNotIn("private",str(logs.output))
        self.assertNotIn(str(self.root),str(logs.output))

    def test_concurrent_vote_preserves_the_last_checkpoint_on_clock_rollback(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5)
        before = reader.prefix.copy(),reader.checked
        def race(*args,**kwargs):
            result = summarize(*args,**kwargs)
            record(*self.paths,journal,model,clock=lambda:now)
            return result
        times = iter([now,now,now-timedelta(microseconds=1),now])
        with patch("agents.analysis_observers.summarize",side_effect=race) as check, \
                self.assertRaisesRegex(ValueError,"OBSERVER_CLOCK_ROLLBACK"):
            reader.read(lambda:next(times),retry_poll_append=True)
        self.assertEqual(check.call_count,1)
        self.assertEqual((reader.prefix,reader.checked),before)

    def test_concurrent_vote_future_record_or_changed_second_read_stays_unverified(self):
        from agents.analysis_observers import summarize
        reader,journal,seed,model = self.pending_journal()
        now = NOW+timedelta(minutes=5)
        first = journal.read_bytes()
        pin = reader.prefix["votes"]
        for kind in ("future","second_write","expired","unanchored"):
            journal.write_bytes(first)
            clock = [now]
            def race(*args,**kwargs):
                result = summarize(*args,**kwargs)
                if check.call_count==1:
                    issued = now+timedelta(seconds=1) if kind=="future" else now
                    record(*self.paths,journal,model,clock=lambda:issued)
                    if kind=="expired":
                        clock[0] += timedelta(minutes=5)
                elif kind=="second_write":
                    with closing(sqlite3.connect(journal)) as db,db:
                        db.execute("UPDATE vote_head SET digest='edited'")
                return result
            current = ObservationLog("bybit",*self.paths,journal,seed)
            if kind!="unanchored":
                current.prefix = reader.prefix.copy()
            with self.subTest(kind=kind), patch("agents.analysis_observers.summarize",side_effect=race) as check, \
                    self.assertLogs(level="WARNING"):
                view = current.read(lambda:clock[0],retry_poll_append=True)
                self.assertEqual(check.call_count,1 if kind in ("expired","unanchored") else 2)
                self.assertEqual(view["forecasts"],{"status":"UNVERIFIED"})
                self.assertEqual(current.prefix.get("votes"),None if kind=="unanchored" else pin)

    def test_vote_rollback_and_missing_training_hide_only_the_comparison(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        previous = journal.read_bytes()
        now = NOW+timedelta(minutes=5)
        observation(self.root,"bybit",1)
        record(*self.paths,journal,DailyModels.from_history(read_history(seed)),clock=lambda:now)
        latest = journal.read_bytes()
        expected = reader.read(lambda:now)
        self.assertEqual(expected["delayed"]["recorded"],2)
        pin = reader.prefix["votes"]
        def rejected():
            with self.assertLogs(level="WARNING"):
                view = reader.read(lambda:now)
            self.assertEqual(view["delayed"],{"status":"UNVERIFIED"})
            self.assertEqual(view["forecasts"],{"status":"UNVERIFIED"})
            self.assertEqual(view["ledger"],expected["ledger"])
            self.assertEqual(reader.prefix["votes"],pin)
        journal.write_bytes(previous)
        rejected()
        journal.write_bytes(latest)
        with patch("agents.paper_room_forward_votes.compare",side_effect=ValueError("invalid")):
            rejected()
        self.assertEqual(reader.read(lambda:now),expected)
        seed.unlink()
        rejected()
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_REVIEW_INPUTS"):
            ObservationLog("bybit",*self.paths,journal)

    def test_day_deficits_are_independent_and_do_not_advance_with_the_web_clock(self):
        view = self.reader.read(lambda:NOW)
        market = dict(view["coverage"]["market"], bars=289, elapsed_seconds=86399)
        news = dict(view["coverage"]["news"], bars=288, elapsed_seconds=86100)
        view["coverage"] = dict(market=market,news=news)
        start = observation_status(view,NOW)["coverage"]
        self.assertEqual(start["market"],dict(market,remaining_bars=0,remaining_seconds=1))
        self.assertEqual(start["news"],dict(news,remaining_bars=1,remaining_seconds=300))
        for delta in (1,299,300,86400):
            later = observation_status(view,NOW+timedelta(seconds=delta))
            self.assertEqual(later["coverage"],start)
            self.assertFalse(later["market_day"] or later["news_day"])
        self.assertNotIn("remaining_bars",market)
        self.assertNotIn("remaining_seconds",news)

    def test_day_deficits_stop_at_zero_and_reset_after_a_market_failure(self):
        view = self.reader.read(lambda:NOW)
        view["coverage"]["market"].update(bars=301,elapsed_seconds=90000)
        view["market_day"] = True
        market = observation_status(view,NOW)["coverage"]["market"]
        self.assertEqual((market["remaining_bars"],market["remaining_seconds"]),(0,0))
        append(self.paths,failure(NOW))
        for run in self.read()["coverage"].values():
            self.assertEqual((run["remaining_bars"],run["remaining_seconds"]),(289,86400))

    def test_chart_gap_receipts_use_only_failures_in_each_recovered_slot(self):
        def at(step):
            return NOW+timedelta(minutes=step*5)
        append(self.paths,failure(NOW))
        append(self.paths,failure(at(1),"NETWORK_TIMEOUT"))
        last = at(2)-timedelta(seconds=11)
        append(self.paths,failure(last))
        append(self.paths,failure(at(3),"private provider detail"))
        append(self.paths,failure(at(4)-timedelta(seconds=10)))
        observation(self.root,"bybit",4)
        observation(self.root,"bybit",6)
        raw = self.reader.read(lambda:at(6),with_chart=True)
        bars = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True)["_evidence"][0]
        chart = dict(close_ms=raw["close_ms"],bars=bars)
        report = observation_status(raw,at(6),primary=chart)
        base = chart["close_ms"]-6*300000
        gaps = report["chart_gaps"]
        self.assertEqual([g["close_ms"] for g in gaps],report["chart_coverage"]["recovered_close_ms"])
        self.assertEqual(gaps[0],dict(close_ms=base+300000,failures=2,last_code="MARKET_RATE_LIMITED",
                                      last_failure_utc=last.isoformat(),received_utc=at(4).isoformat()))
        self.assertEqual(gaps[1],dict(close_ms=base+600000,failures=0,last_code=None,
                                      last_failure_utc=None,received_utc=at(4).isoformat()))
        self.assertEqual(gaps[2]["last_code"],"UNCLASSIFIED")
        self.assertEqual(gaps[3]["received_utc"],at(6).isoformat())
        self.assertEqual(sum(r["failures"] for r in gaps),3)
        self.assertNotIn("private provider detail",json.dumps(report))
        self.assertNotIn("chart_gaps",observation_status(raw,at(7),primary=chart))
        self.assertNotIn("chart_gaps",observation_status(raw,at(6),primary=dict(chart,bars=bars[:-1])))
        self.assertNotIn("_receipt_window",report)
        self.assertNotIn("_chart_gaps",report)

    def test_chart_coverage_skips_warmup_and_requires_an_exact_current_window(self):
        observation(self.root,"bybit",2)
        now = NOW+timedelta(minutes=10)
        raw = self.reader.read(lambda:now,with_chart=True)
        rows = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True)["_evidence"][0]
        chart = dict(close_ms=raw["close_ms"],bars=rows)
        matched = observation_status(raw,now,primary=chart)
        self.assertEqual(matched["chart_coverage"],dict(
            bars=3,recovered_close_ms=[raw["close_ms"]-300000]))
        self.assertNotIn("_receipt_window",matched)
        self.assertNotIn("chart_coverage",raw)
        for field in ("timestamp_ms","open","high","low","close","volume"):
            changed = rows.copy()
            changed[-2] = dict(rows[-2],**{field:rows[-2][field]+1})
            self.assertNotIn("chart_coverage",observation_status(raw,now,primary=dict(chart,bars=changed)))
        for other in (None,dict(chart,close_ms=raw["close_ms"]-300000),dict(chart,bars=rows[-2:])):
            self.assertNotIn("chart_coverage",observation_status(raw,now,primary=other))
        self.assertNotIn("chart_coverage",observation_status(raw,now+timedelta(minutes=5),primary=chart))
        append(self.paths,failure(now))
        failed = self.reader.read(lambda:now,with_chart=True)
        self.assertNotIn("chart_coverage",observation_status(failed,now,primary=chart))

    def test_clocks_recovery_and_backfill_are_separate_from_direct_observation(self):
        view = self.read()
        self.assertEqual(view["status"],"CURRENT")
        self.assertEqual(observation_status(view,NOW+timedelta(minutes=5))["status"],"DELAYED")
        self.assertEqual(observation_status(view,NOW-timedelta(seconds=1)),{"status":"UNVERIFIED"})
        lost = NOW+timedelta(minutes=5)
        append(self.paths,failure(lost))
        self.assertEqual(self.read(lost)["status"],"FAILED")
        observation(self.root,"bybit",2)
        view = self.read(NOW+timedelta(minutes=10))
        self.assertEqual((view["status"],view["observations"],view["backfilled"]),("CURRENT",2,1))
        event = view["ledger"]["recent"][0]
        self.assertTrue(event["price_recovered"])
        self.assertFalse(event["signal_recovered"])
        self.assertIsNone(event["price_observed_utc"])
        self.assertEqual(event["signal_observed_utc"],NOW.isoformat())
        self.assertEqual(event["signal_lag_us"],10_000_000)
        self.assertEqual((view["attempts"],view["failures"]),(3,1))
        self.assertEqual((view["market_run"],view["news_run"],view["required_bars"]),(1,1,289))
        self.assertEqual(view["incident"]["recovery"],"LATER_SLOT")
        self.assertEqual(view["incident"]["elapsed_ms"],300000)
        self.assertEqual([bar["direct"] for bar in view["recent_closes"]], [True, False, True])
        for run in view["coverage"].values():
            self.assertEqual(run["last_interruption"]["reason"], "BACKFILL")
            self.assertEqual(run["elapsed_seconds"], 0)
        self.assertFalse(view["orders_enabled"] or view["used_for_decisions"] or view["market_day"])

    def test_restart_shows_only_reconciled_closes_and_never_credits_a_silent_gap(self):
        first = self.read()
        self.assertEqual(first["recent_closes"], [dict(close_ms=first["close_ms"], direct=True)])
        observation(self.root, "bybit", 25)
        observation(self.root, "bybit", 26)
        self.reader = ObservationLog("bybit", *self.paths)
        now = NOW + timedelta(minutes=130)
        view = self.read(now)
        self.assertEqual(view["backfilled"], 24)
        summary = view["backfill_summary"]
        self.assertEqual((summary["ranges"],summary["with_failure"],summary["without_failure"]),(1,0,24))
        self.assertEqual(summary["latest"],summary["longest"])
        self.assertEqual(summary["latest"]["first_close_ms"],first["close_ms"]+300000)
        self.assertEqual(summary["latest"]["last_close_ms"],first["close_ms"]+24*300000)
        self.assertEqual(view["failures"], 0)
        self.assertIsNone(view["incident"])
        self.assertEqual([bar["close_ms"] for bar in view["recent_closes"]],
                         [first["close_ms"] + i*300000 for i in range(3, 27)])
        self.assertEqual([bar["direct"] for bar in view["recent_closes"]], [False]*22 + [True]*2)
        for run in view["coverage"].values():
            self.assertEqual((run["bars"], run["elapsed_seconds"]), (2, 300))
            self.assertEqual(run["last_interruption"]["reason"], "BACKFILL")
        stale = observation_status(view, now + timedelta(days=1))
        self.assertEqual(stale["status"], "DELAYED")
        self.assertEqual(stale["coverage"], view["coverage"])
        self.assertEqual(stale["backfill_summary"], summary)

    def test_backfill_ranges_count_failed_slots_once_and_ignore_direct_retries(self):
        base = self.read()["close_ms"]
        def at(step):
            return NOW + timedelta(minutes=step*5)

        # Failures in the previous and next directly observed slots do not
        # describe a backfill. Two failures within slot 1 count only once.
        for moment in (NOW, at(1)-timedelta(seconds=10), at(1), at(4)-timedelta(seconds=11),
                       at(4)-timedelta(seconds=10)):
            append(self.paths, failure(moment))
        observation(self.root,"bybit",4)
        observation(self.root,"bybit",6)
        append(self.paths, failure(at(7)))
        view = self.read(at(7))
        self.assertEqual((view["status"],view["failures"],view["backfilled"]),("FAILED",6,4))
        self.assertEqual(view["backfill_summary"],dict(
            ranges=2, with_failure=2, without_failure=2,
            longest=dict(first_close_ms=base+300000,last_close_ms=base+900000,bars=3,
                         with_failure=2,without_failure=1,received_utc=at(4).isoformat()),
            latest=dict(first_close_ms=base+1500000,last_close_ms=base+1500000,bars=1,
                        with_failure=0,without_failure=1,received_utc=at(6).isoformat())))
        observation(self.root,"bybit",10)
        after = self.read(at(10))["backfill_summary"]
        self.assertEqual(after["ranges"],3)
        self.assertEqual(after["longest"],after["latest"])
        self.assertEqual(after["latest"]["with_failure"],1)
        self.assertEqual(after["longest"]["first_close_ms"],base+7*300000)
        self.assertEqual(view["backfill_summary"]["ranges"],2)

    def test_pending_failures_do_not_predict_a_backfill_or_count_warmup(self):
        append(self.paths, failure(NOW+timedelta(minutes=15)))
        view = self.read(NOW+timedelta(minutes=15))
        self.assertEqual(view["backfill_summary"],dict(
            ranges=0,with_failure=0,without_failure=0,latest=None,longest=None))
        self.assertEqual(view["status"],"FAILED")

    def test_failure_groups_preserve_first_and_last_error_and_count_duplicate_recovery(self):
        self.assertEqual(self.read()["recovery"],dict(total=0,same_slot=0,later_slot=0,
                                                     last_failure_utc=None,duplicates=0))
        append(self.paths,failure(NOW,"NETWORK_TIMEOUT"))
        observation(self.root,"bybit")
        retry = self.read()
        self.assertFalse(retry["incident"]["inserted"])
        self.assertEqual(retry["recovery"]["duplicates"],1)
        first = NOW+timedelta(minutes=5)
        last = first+timedelta(seconds=7)
        append(self.paths,failure(first))
        append(self.paths,failure(last,"private provider detail"))
        pending = self.read(last)
        self.assertEqual(pending["status"],"FAILED")
        self.assertEqual(pending["recovery"],dict(total=2,same_slot=1,later_slot=0,
                                                  last_failure_utc=last.isoformat(),duplicates=1))
        self.assertEqual(pending["incident"]["first_code"],"MARKET_RATE_LIMITED")
        self.assertEqual(pending["incident"]["last_code"],"UNCLASSIFIED")
        self.assertNotIn("private provider detail",json.dumps(pending))
        observation(self.root,"bybit",2)
        view = self.read(NOW+timedelta(minutes=10))
        self.assertEqual((view["attempts"],view["failures"],view["observations"]),(6,3,2))
        self.assertEqual(view["recovery"],dict(pending["recovery"],later_slot=1))
        self.assertTrue(view["incident"]["inserted"])
        self.assertEqual(view["incident"]["first_failure_utc"],first.isoformat())
        self.assertEqual(view["incident"]["failures"],2)
        self.assertEqual(view["incident"]["elapsed_ms"],300000)

    def test_failed_poll_and_retry_cannot_create_new_direct_closes(self):
        first = self.read()
        append(self.paths, failure(NOW))
        failed = self.read()
        self.assertEqual(failed["news_evidence"]["status"], "UNKNOWN")
        self.assertIsNone(failed["news_evidence"]["sources"])
        self.assertEqual(failed["news_evidence"]["committed"],first["news_evidence"]["committed"])
        self.assertEqual(failed["coverage"]["market"]["last_interruption"]["reason"], "MARKET_FAILURE")
        observation(self.root, "bybit")
        retried = self.read()
        self.assertEqual(retried["recent_closes"], first["recent_closes"])
        self.assertEqual(retried["coverage"]["market"]["bars"], 0)
        self.assertEqual(retried["incident"]["recovery"], "SAME_SLOT")
        self.assertEqual(retried["news_evidence"]["status"], "NO_COVERAGE")

    def test_news_retry_cannot_replace_the_saved_list_or_restart_coverage(self):
        first = self.read()
        committed = first["news_evidence"]["committed"]
        self.assertEqual(committed,dict(observed_utc=NOW.isoformat(),total=2,new=2,revised=0,
                                        healthy_sources=["coindesk","cointelegraph"]))
        for second,fetch in [(1,lambda _:b"bad"),(2,rss)]:
            now = NOW+timedelta(seconds=second)
            event = observe(self.paths[0],provider="bybit",market_fetch=lambda _:market(),
                            clock=lambda:now,news_fetch=fetch)
            self.assertFalse(event["inserted"])
            append(self.paths,event)
            view = self.read(now)
            evidence = view["news_evidence"]
            self.assertEqual(view["last_poll"],now.isoformat())
            self.assertEqual(evidence["committed"],committed)
            self.assertEqual(evidence["status"],"NO_COVERAGE")
            self.assertEqual(evidence["sources"]["coindesk"],"INVALID" if second==1 else "OK")
            self.assertFalse(evidence["used_for_decisions"])
            self.assertEqual((view["market_run"],view["news_run"]),(1,0))
            self.assertEqual(view["ledger"],first["ledger"])
        observation(self.root,"bybit",1)
        updated = self.read(NOW+timedelta(minutes=5))
        self.assertEqual(updated["news_run"],1)
        self.assertEqual(updated["news_evidence"]["status"],"COVERED")
        self.assertEqual(updated["news_evidence"]["committed"]["new"],0)

    def test_backup_and_partial_coverage_keep_only_audited_counts_and_source_states(self):
        for step,expected in [(1,"BACKUP"),(2,"PARTIAL")]:
            now = NOW+timedelta(minutes=step*5)
            def fetch(name):
                if name=="coindesk":
                    return rss(name,title="changed private headline "+str(step))
                if name=="theblock" and step==1:
                    return rss(name).replace(b"theblock.com/",b"www.theblock.co/")
                raise OSError("private message")
            event = observe(self.paths[0], provider="bybit", market_fetch=lambda _:market(step),
                            clock=lambda:now, news_fetch=fetch)
            append(self.paths,event)
            view = self.read(now)
            evidence = view["news_evidence"]
            self.assertEqual(evidence["status"],expected)
            self.assertEqual(evidence["sources"]["cointelegraph"],"UNAVAILABLE")
            self.assertEqual(evidence["sources"]["theblock"],"OK" if step==1 else "UNAVAILABLE")
            saved = evidence["committed"]
            self.assertEqual(saved["healthy_sources"],["coindesk","theblock"] if step==1 else ["coindesk"])
            self.assertEqual((saved["total"],saved["new"],saved["revised"]),(3-step,2-step,1))
            self.assertEqual(view["news_run"],step+1)
            for token in ("private","article_id","title","article?","Bitcoin"):
                self.assertNotIn(token,json.dumps(evidence))

    def test_news_failure_interrupts_only_news_coverage(self):
        now = NOW + timedelta(minutes=5)
        event = observe(self.paths[0], provider="bybit", market_fetch=lambda _:market(1),
                        clock=lambda:now, news_fetch=lambda _:b"not rss")
        append(self.paths, event)
        view = self.read(now)
        self.assertEqual(view["market_run"], 2)
        self.assertIsNone(view["coverage"]["market"]["last_interruption"])
        self.assertEqual(view["news_run"], 0)
        self.assertEqual(view["coverage"]["news"]["last_interruption"]["reason"], "NO_USABLE_FEED")
        self.assertFalse(view["news_day"])
        self.assertEqual(view["news_evidence"]["status"],"NO_COVERAGE")
        self.assertEqual(view["news_evidence"]["committed"]["total"],0)

    def step(self, index, *, drop=None, dry=0, gap=False):
        raw = market(index)
        rows = raw["result"]["list"]
        if drop is not None:
            rows[index][3:5] = [drop,drop]
        if gap:
            rows[index][1:3] = [300.,300.]
        for bar in range(min(dry,index)):
            rows[index-bar][5] = 0.
        now = NOW+timedelta(minutes=index*5)
        event = observe(self.paths[0],provider="bybit",market_fetch=lambda _:raw,
                        clock=lambda:now,news_fetch=lambda name:rss(name,published=now))
        append(self.paths,event)
        return self.read(now)["ledger"]

    def test_intent_waits_for_next_open_and_entry_costs_hit_mark_once(self):
        book = self.read()["ledger"]
        self.assertEqual((book["pending"],book["entry"],book["recent"]),("BUY",None,[]))
        self.assertEqual(book["equity"],book["initial"])
        book = self.step(1)
        fill, = book["recent"]
        self.assertFalse(fill["signal_recovered"] or fill["price_recovered"])
        self.assertEqual(fill["signal_lag_us"],10_000_000)
        self.assertEqual(fill["signal_observed_utc"],NOW.isoformat())
        self.assertEqual(fill["price_observed_utc"],(NOW+timedelta(minutes=5)).isoformat())
        self.assertEqual((book["buys"],book["sells"],fill["status"]),(1,0,"FILLED"))
        self.assertNotIn("exit_review",book["entry"])
        self.assertEqual(book["entry"]["price"],fill["price"])
        self.assertEqual(book["entry"]["reference_price"],99.99)
        self.assertEqual(book["entry"]["timing"],{k:fill[k] for k in book["entry"]["timing"]})
        self.assertEqual((book["entry"]["rejected_exits"],book["entry"]["recovered_bars"]),(0,0))
        self.assertGreater(fill["price"],99.99)
        self.assertEqual(book["quantity"],fill["quantity"])
        costs = book["costs"]
        self.assertEqual(costs["realized"],0)
        self.assertAlmostEqual(costs["unrealized"],(book["close"]-99.99)*book["quantity"]-costs["total"])
        self.assertAlmostEqual(book["equity"],book["initial"]+costs["unrealized"])

    def test_closed_trades_reconcile_full_book_and_keep_only_eight_newest(self):
        from agents.analysis_observers import _closed_trades
        from agents.paper_room import replay
        from agents.paper_room_attribution import attribute, signal_regimes
        from agents.paper_room_checks import verify_risk
        if __package__:
            from .test_paper_room import candles
        else:
            from test_paper_room import candles
        bars = candles(300)
        for i in range(54,len(bars),22):
            bars[i]["volume"] = 3000.
        for stress in (False,True):
            run = replay(bars,trace=True,stress=stress)
            steps = run["timeline"]
            checks = verify_risk(steps,bars,stress=stress)
            receipts = {i:(datetime.fromtimestamp(bar["timestamp_ms"]//1000+300,timezone.utc)
                           + timedelta(microseconds=i),"hidden") for i,bar in enumerate(bars)}
            report = dict(summary=run["summary"], risk_checks=checks,
                          _evidence=(bars,steps,receipts))
            result = _closed_trades(report)
            self.assertGreater(result["totals"]["closed_trades"],8)
            self.assertEqual(result["totals"],attribute(run,signal_regimes(bars))["closed"])
            self.assertEqual(result["with_recovery"],0)
            # The breakdown covers older positions as well as the eight displayed.
            clean, = result["by_exit"]
            self.assertEqual((clean["reason"],clean["recovered"]),("TIME_LIMIT",False))
            self.assertEqual({k:clean[k] for k in result["totals"]},result["totals"])
            self.assertEqual(clean["net_losses"],0)
            # Recover an interior bar of the oldest position only. It must
            # move its entire round trip to a second, non-overlapping group.
            saved = receipts.pop(57)
            partition = _closed_trades(report)
            self.assertEqual(partition["recent"],result["recent"])
            self.assertEqual(partition["totals"],result["totals"])
            direct, recovered = partition["by_exit"]
            self.assertEqual((direct["recovered"],recovered["recovered"]),(False,True))
            self.assertEqual(recovered["closed_trades"],1)
            self.assertEqual(recovered["net_pnl"],run["executions"][1]["realized_pnl"])
            for k,value in result["totals"].items():
                self.assertAlmostEqual(direct[k]+recovered[k],value)
            receipts[57] = saved
            exits = [e["timestamp_ms"] for e in run["executions"]
                     if e["status"]=="FILLED" and e["fill"]["side"]=="SELL"]
            self.assertEqual([r["exit_ms"] for r in result["recent"]],exits[::-1][:8])
            for trade in result["recent"]:
                review = trade["exit_review"]
                self.assertFalse(review["recovered"])
                self.assertAlmostEqual(review["unrealized"]+review["price_move"]-review["exit_cost"],
                                       trade["net_pnl"])
                for leg in ("entry","exit"):
                    index = (trade[leg+"_ms"]-bars[0]["timestamp_ms"])//300000
                    timing = trade[leg+"_timing"]
                    self.assertEqual(timing["signal_lag_us"],index-1)
                    self.assertEqual(timing["price_observed_utc"],receipts[index][0].isoformat())
            self.assertNotIn("hidden",json.dumps(result))
            checks["settlement"]["spread"] += .01
            with self.assertRaisesRegex(ValueError,"CLOSED_TRADE_COST_MISMATCH"):
                _closed_trades(report)

    def test_recovered_round_trip_marks_gaps_even_if_both_fills_were_direct(self):
        first = self.step(1)
        self.assertEqual(first["closed"]["recent"],[])
        self.assertEqual(first["closed"]["by_exit"],[])
        self.assertGreater(first["costs"]["total"],0)
        self.assertEqual(first["closed"]["totals"]["fees"],0)
        book = self.step(13)
        trade, = book["closed"]["recent"]
        self.assertEqual(book["closed"]["with_recovery"],1)
        group, = book["closed"]["by_exit"]
        self.assertEqual((group["reason"],group["recovered"],group["closed_trades"]),("TIME_LIMIT",True,1))
        self.assertEqual(group["net_losses"],int(trade["net_pnl"]<0))
        self.assertEqual((trade["recovered_bars"],trade["held_bars"],trade["rejected_exits"]),(11,12,0))
        self.assertEqual(trade["entry_ms"],first["entry"]["open_ms"])
        self.assertEqual(trade["exit_ms"],book["recent"][0]["open_ms"])
        self.assertEqual(trade["entry_timing"],first["entry"]["timing"])
        self.assertEqual(trade["exit_review"]["close_ms"],trade["exit_ms"])
        self.assertTrue(trade["exit_review"]["recovered"])
        self.assertIsNone(trade["exit_timing"]["signal_lag_us"])
        self.assertTrue(trade["exit_timing"]["signal_recovered"])
        self.assertFalse(trade["exit_timing"]["price_recovered"])
        self.assertEqual(trade["exit_timing"]["price_observed_utc"],(NOW+timedelta(minutes=65)).isoformat())
        self.assertAlmostEqual(trade["gross_pnl"],trade["quantity"]*(trade["exit_open"]-trade["entry_open"]))
        self.assertAlmostEqual(trade["net_pnl"],trade["gross_pnl"]-book["costs"]["total"])
        self.assertAlmostEqual(trade["net_pnl"],book["costs"]["realized"])
        self.assertEqual(trade["reason"],"TIME_LIMIT")

    def test_optional_levels_preserve_the_default_audit_and_follow_actual_fills(self):
        before = self.read()["ledger"]["levels"]
        self.assertIsNone(before["protection"])
        self.assertEqual((before["day_open"],before["peak"],before["day_pnl"]),(10000,10000,0))
        self.assertEqual((before["daily_floor"],before["drawdown_floor"]),(9800,9500))
        book = self.step(1)
        entry = book["entry"]
        levels = book["levels"]
        self.assertEqual(levels["day_pnl"],book["equity"]-book["initial"])
        self.assertAlmostEqual(levels["current_drawdown_pct"],book["drawdown_pct"])
        protection = levels["protection"]
        self.assertAlmostEqual(protection["stop_close"],entry["price"]*.994)
        self.assertAlmostEqual(protection["take_close"],entry["price"]*1.018)
        self.assertEqual(protection["limit_close_ms"],entry["open_ms"]+3600000)
        standard = audit(self.paths[0],poll_log=self.paths[1])
        extended = audit(self.paths[0],poll_log=self.paths[1],with_levels=True)
        self.assertEqual(extended["risk_checks"].pop("levels"),levels)
        self.assertEqual(extended,standard)

    def test_open_position_counts_start_at_entry_signal_and_end_on_current_close(self):
        # Only bars 0 and 3 were directly observed. The buy was at bar 1.
        position = self.step(3)["entry"]
        self.assertEqual((position["held_bars"],position["recovered_bars"]),(3,2))
        self.assertEqual(position["rejected_exits"],0)
        book = self.step(13)
        self.assertIsNone(book["entry"])
        self.assertEqual(book["closed"]["recent"][0]["recovered_bars"],11)

    def test_daily_stop_and_rejected_exit_do_not_flatten_until_filled(self):
        first = self.step(1,drop=70.,dry=1)
        self.assertEqual((first["guard"],first["pending"]),("DAILY_STOP","SELL"))
        second = self.step(2,drop=70.,dry=1)
        self.assertEqual(second["quantity"],first["quantity"])
        self.assertTrue(second["levels"]["daily_stopped"])
        self.assertGreater(second["equity"],second["levels"]["daily_floor"])
        self.assertEqual(second["levels"]["protection"]["entry_ms"],first["entry"]["open_ms"])
        attempt = second["recent"][0]
        self.assertEqual(attempt["status"],"CAPACITY_REJECTED")
        self.assertEqual(attempt["signal_lag_us"],10_000_000)
        self.assertEqual(attempt["signal_observed_utc"],(NOW+timedelta(minutes=5)).isoformat())
        self.assertTrue(all(attempt[k] is None for k in ("price","fee","quantity")))
        self.assertEqual(second["pending"],"SELL")
        self.assertEqual(first["entry"]["rejected_exits"],0)
        self.assertEqual(second["entry"]["rejected_exits"],1)
        self.assertEqual(second["entry"]["recovered_bars"],0)
        initial = first["entry"]["exit_review"]
        self.assertFalse(initial["recovered"])
        self.assertEqual(initial["close"],70.)
        self.assertEqual(initial["close_ms"],first["entry"]["open_ms"]+300000)
        self.assertIsNone(initial["exit_cost"])
        self.assertEqual(initial["price_move"],0.)
        self.assertAlmostEqual(initial["unrealized"],first["costs"]["unrealized"])
        retry = second["entry"]["exit_review"]
        self.assertEqual(retry,dict(initial,price_move=(second["close"]-70.)*first["quantity"]))
        self.assertAlmostEqual(retry["unrealized"]+retry["price_move"],second["costs"]["unrealized"])
        self.assertEqual(second["closed"]["totals"]["closed_trades"],0)
        last = self.step(3,drop=70.,dry=1)
        self.assertEqual((last["sells"],last["rejected"],last["guard"]),(1,1,"DAILY_STOP"))
        self.assertEqual((last["entry"],last["pending"],last["quantity"]),(None,None,0))
        self.assertAlmostEqual(last["costs"]["realized"],last["equity"]-last["initial"])
        self.assertEqual(last["costs"]["unrealized"],0)
        self.assertIsNone(last["levels"]["protection"])
        trade, = last["closed"]["recent"]
        self.assertEqual((trade["rejected_exits"],trade["held_bars"],trade["recovered_bars"]),(1,2,0))
        review = trade["exit_review"]
        self.assertEqual(review["close_ms"],trade["exit_ms"]-300000)
        self.assertEqual(review["unrealized"],initial["unrealized"])
        self.assertAlmostEqual(review["price_move"],(trade["exit_open"]-70.)*first["quantity"])
        self.assertAlmostEqual(review["exit_cost"],last["costs"]["total"]-first["costs"]["total"])
        self.assertAlmostEqual(review["unrealized"]+review["price_move"]-review["exit_cost"],
                               trade["net_pnl"])
        self.assertAlmostEqual(trade["fees"],last["costs"]["fees"])
        self.assertAlmostEqual(trade["net_pnl"],last["costs"]["realized"])
        self.assertGreater(trade["gross_pnl"],0)
        self.assertGreater(trade["net_pnl"],0)
        self.assertEqual(last["closed"]["totals"]["wins_erased_by_costs"],0)
        self.assertEqual(second["closed"]["by_exit"],[])
        group, = last["closed"]["by_exit"]
        self.assertEqual((group["reason"],group["recovered"]),("DAILY_STOP",False))
        self.assertEqual((group["closed_trades"],group["net_wins"],group["net_losses"]),(1,1,0))
        self.assertEqual(group["net_pnl"],trade["net_pnl"])
        self.assertAlmostEqual(group["net_pnl"],last["costs"]["realized"])

    def test_pending_exit_requires_matching_mark_and_original_intent(self):
        from agents.analysis_observers import _exit_review
        from agents.paper_room_audit import audit
        self.step(2,drop=70.,dry=1)
        report = audit(self.paths[0],poll_log=self.paths[1],with_evidence=True,with_levels=True)
        history,steps,_ = report["_evidence"]
        first = len(history)-2
        self.assertEqual(_exit_review(report,first,first+1,1)["close"],70.)
        with self.assertRaisesRegex(ValueError,"MISALIGNED_EXIT_SIGNAL"):
            _exit_review(report,first,first+1,2)
        report["risk_checks"]["settlement"]["unrealized"] += .01
        with self.assertRaisesRegex(ValueError,"EXIT_RECONCILIATION_MISMATCH"):
            _exit_review(report,first,first+1,1)
        steps[-2]["next_intent"] = None
        with self.assertRaisesRegex(ValueError,"MISALIGNED_EXIT_SIGNAL"):
            _exit_review(report,first,first+1,1)

    def test_fees_and_impact_can_erase_a_positive_reference_move(self):
        self.step(1,drop=70.)
        last = self.step(2,drop=70.)
        trade, = last["closed"]["recent"]
        self.assertGreater(trade["gross_pnl"],0)
        self.assertLess(trade["net_pnl"],0)
        self.assertEqual(last["closed"]["totals"]["wins_erased_by_costs"],1)

    def test_entry_survives_recent_attempt_limit_and_drawdown_halt(self):
        book = self.step(11,drop=10.,dry=11)
        self.assertEqual(book["guard"],"DRAWDOWN_HALT")
        self.assertTrue(book["levels"]["drawdown_halted"])
        self.assertGreater(book["equity"],book["levels"]["drawdown_floor"])
        self.assertLess(book["levels"]["current_drawdown_pct"],book["drawdown_pct"])
        self.assertEqual(book["entry"]["held_bars"],11)
        self.assertEqual(book["entry"]["rejected_exits"],10)
        review = book["entry"]["exit_review"]
        self.assertTrue(review["recovered"])
        self.assertIsNone(review["exit_cost"])
        self.assertEqual(review["close_ms"],book["entry"]["open_ms"]+300000)
        self.assertEqual(review["close"],10.)
        self.assertEqual(book["entry"]["recovered_bars"],10)
        self.assertEqual(book["entry"]["timing"]["signal_lag_us"],10_000_000)
        self.assertTrue(book["entry"]["timing"]["price_recovered"])
        self.assertIsNone(book["entry"]["timing"]["price_observed_utc"])
        self.assertEqual((len(book["recent"]),book["rejected"]),(8,10))
        self.assertTrue(all(e["status"]=="CAPACITY_REJECTED" for e in book["recent"]))
        self.assertTrue(book["recent"][0]["signal_recovered"])
        self.assertFalse(book["recent"][0]["price_recovered"])
        self.assertIsNone(book["recent"][0]["signal_observed_utc"])
        self.assertIsNone(book["recent"][0]["signal_lag_us"])
        self.assertEqual(book["recent"][0]["price_observed_utc"],(NOW+timedelta(minutes=55)).isoformat())
        self.assertTrue(all(e["signal_lag_us"] is None and e["price_observed_utc"] is None
                            for e in book["recent"][1:]))
        self.assertLess(book["entry"]["open_ms"],book["recent"][-1]["open_ms"])

    def test_receipt_lag_preserves_microseconds_and_rejects_wrong_slot(self):
        start = NOW-timedelta(seconds=10)
        opening = int(start.timestamp())*1000
        for lag in (0,1,15_981_014,299_999_999):
            observed = start + timedelta(microseconds=lag)
            info = _attempt_timing({54:(observed,"hidden")},55,opening)
            self.assertEqual(info["signal_lag_us"],lag)
            self.assertEqual(info["signal_observed_utc"],observed.isoformat())
            self.assertNotIn("hidden",json.dumps(info))
        for lag in (-1,300_000_000):
            with self.assertRaisesRegex(ValueError,"MISALIGNED_SIGNAL_RECEIPT"):
                _attempt_timing({54:(start+timedelta(microseconds=lag),"")},55,opening)

    def test_price_receipt_requires_its_own_closed_bar_and_never_replaces_signal(self):
        start = NOW-timedelta(seconds=10)
        opening = int(start.timestamp())*1000
        for us in (300_000_000,599_999_999):
            observed = start+timedelta(microseconds=us)
            timing = _attempt_timing({55:(observed,"hidden")},55,opening)
            self.assertEqual(timing["price_observed_utc"],observed.isoformat())
            self.assertIsNone(timing["signal_observed_utc"])
            self.assertIsNone(timing["signal_lag_us"])
        for us in (299_999_999,600_000_000):
            with self.assertRaisesRegex(ValueError,"MISALIGNED_PRICE_RECEIPT"):
                _attempt_timing({55:(start+timedelta(microseconds=us),"")},55,opening)

    def test_open_gap_can_reject_an_entry_without_debiting_funds(self):
        journal,seed = journal_fixture(self.root,self.paths)
        reader = ObservationLog("bybit",*self.paths,journal,seed)
        initial = reader.read(lambda:NOW)["forecasts"]["entry_reviews"][0]
        book = self.step(1,gap=True)
        self.assertEqual(book["recent"][0]["status"],"EXPOSURE_REJECTED")
        view = reader.read(lambda:NOW+timedelta(minutes=5))
        self.assertEqual(view["ledger"],book)
        self.assertEqual(book["recent"][0]["open_ms"],initial["close_ms"])
        self.assertIn(initial,view["forecasts"]["entry_reviews"])
        self.assertEqual(book["costs"]["total"],0)
        self.assertEqual((book["entry"],book["equity"]),(None,book["initial"]))

    def test_truncation_edits_and_wrong_source_are_rejected(self):
        log = self.paths[1]
        first = log.read_bytes()
        append(self.paths,failure(NOW))
        self.read()
        log.write_bytes(first)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            self.read()
        append(self.paths,failure(NOW,"HTTP_RATE_LIMITED"))
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
            self.read()
        with self.assertRaisesRegex(ValueError,"SOURCE_MISMATCH"):
            ObservationLog("okx",*self.paths).read(lambda:NOW)

    def test_web_refresh_replays_a_poll_appended_after_the_sqlite_snapshot(self):
        now = NOW+timedelta(minutes=5)
        app = Research(history(2016), observers=dict(bybit=self.paths), clock=lambda:now)
        app.next_attempt["bybit"] = float("inf")
        app.update("bybit")
        reader = app.observers["bybit"]
        prior = reader.prefix.copy()
        def commit(*args, **kwargs):
            # The DB read transaction has finished. Publish the new bar
            # before reconciliation opens the JSONL stream.
            self.assertEqual(reader.prefix,prior)
            if reconcile.call_count==1:
                observation(self.root,"bybit",1)
            return reconcile_polls(*args,**kwargs)
        with patch("agents.paper_room_audit.reconcile_polls",side_effect=commit) as reconcile, \
                patch("agents.analysis_app.fetch_public") as public:
            app.update("bybit")
            report = app.report()
            public.assert_not_called()
        self.assertEqual(reconcile.call_count,2)
        self.assertEqual(report["observations"]["bybit"],self.read(now))
        self.assertEqual(reader.prefix,self.reader.prefix)
        self.assertFalse(report["orders_enabled"])

    def test_web_refresh_rechecks_a_concurrent_rate_limit_without_an_extra_market_call(self):
        now = NOW+timedelta(seconds=15)
        app = Research(history(2016), public=True, observers=dict(bybit=self.paths), clock=lambda:now)
        for key in app.next_attempt:
            app.next_attempt[key] = float("inf")
        def raced(*args,**kwargs):
            result = audit(*args,**kwargs)
            if check.call_count==1:
                append(self.paths,failure(now))
            return result
        with patch("agents.analysis_observers.audit",side_effect=raced) as check, \
                patch("agents.analysis_app.fetch_public") as public:
            app.update("bybit")
            app.update("market")
            report = app.report()
            public.assert_not_called()
        self.assertEqual(check.call_count,2)
        self.assertEqual(report["observations"]["bybit"]["status"],"FAILED")
        self.assertEqual(report["market_waits"]["bybit"]["source"],"OBSERVER")
        self.assertEqual(report["market_waits"]["bybit"]["reason"],"MARKET_RATE_LIMITED")

    def test_chart_applies_remaining_observer_http_delay_without_restarting_it(self):
        prior = self.paths[1].read_bytes()
        for code,delay,reason in (("TEMPORARY_HTTP_FAILURE",90,"HTTP_UNAVAILABLE"),
                                  ("HTTP_RATE_LIMITED",720,"HTTP_RATE_LIMITED"),
                                  ("HTTP_RATE_LIMITED",None,"HTTP_RATE_LIMITED")):
            self.paths[1].write_bytes(prior)
            append(self.paths,dict(failure(NOW,code),retry_after_seconds=delay))
            now = NOW+timedelta(seconds=25)
            app = Research(history(2016),public=True,observers=dict(bybit=self.paths),clock=lambda:now)
            with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                    patch("agents.analysis_app.Thread"),patch("agents.analysis_app.fetch_public") as fetch:
                app.update("bybit")
                tick.return_value = 105
                app.update("bybit")
                app.update("market")
                self.assertEqual(app.report()["market_waits"]["bybit"],dict(
                    source="OBSERVER",reason=reason,remaining_seconds=delay-30 if delay else None))
                fetch.assert_not_called()

    def test_web_refresh_stops_after_two_races_and_keeps_last_accepted_prefix(self):
        now = NOW+timedelta(seconds=5)
        app = Research(history(2016), observers=dict(bybit=self.paths), clock=lambda:now)
        app.next_attempt["bybit"] = float("inf")
        app.update("bybit")
        reader = app.observers["bybit"]
        before = reader.prefix.copy(),reader.checked
        def raced(*args,**kwargs):
            result = audit(*args,**kwargs)
            append(self.paths,failure(now))
            return result
        with patch("agents.analysis_observers.audit",side_effect=raced) as check, self.assertLogs(level="WARNING"):
            app.update("bybit")
        self.assertEqual(check.call_count,2)
        self.assertEqual((reader.prefix,reader.checked),before)
        self.assertEqual(app.report()["observations"]["bybit"],{"status":"UNVERIFIED"})
        app.update("bybit")
        self.assertEqual(app.report()["observations"]["bybit"]["failures"],2)

    def test_web_refresh_does_not_retry_a_static_mismatch_or_replaced_log(self):
        db,log = self.paths
        original = log.read_bytes()
        append(self.paths,json.loads(original))
        with patch("agents.analysis_observers.audit",wraps=audit) as check, \
                self.assertRaisesRegex(ValueError,"POLL_LEDGER_MISMATCH"):
            self.reader.read(lambda:NOW,retry_poll_append=True)
        self.assertEqual(check.call_count,1)
        log.write_bytes(original)
        def replace_log(*args,**kwargs):
            result = audit(*args,**kwargs)
            replacement = self.root/"replacement.jsonl"
            replacement.write_bytes(original)
            append((db,replacement),failure(NOW))
            replacement.replace(log)
            return result
        with patch("agents.analysis_observers.audit",side_effect=replace_log) as check, \
                self.assertRaisesRegex(ValueError,"SESSION_INPUT_CHANGED"):
            self.reader.read(lambda:NOW,retry_poll_append=True)
        self.assertEqual(check.call_count,1)
        self.assertEqual(self.reader.prefix,{})

    def test_web_refresh_rejects_a_longer_log_with_an_edited_accepted_prefix(self):
        _,log = self.paths
        append(self.paths,failure(NOW))
        self.read()
        prior = self.reader.prefix.copy()
        def edit(*args,**kwargs):
            result = audit(*args,**kwargs)
            log.write_bytes(log.read_bytes().replace(b"MARKET_RATE_LIMITED",b"HTTP_RATE_LIMITED"))
            append(self.paths,failure(NOW))
            return result
        with patch("agents.analysis_observers.audit",side_effect=edit) as check, \
                self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
            self.reader.read(lambda:NOW,retry_poll_append=True)
        self.assertEqual(check.call_count,2)
        self.assertEqual(self.reader.prefix,prior)

    def test_web_refresh_rejects_clock_rollback_between_attempts(self):
        times = iter([NOW,NOW+timedelta(seconds=2),NOW+timedelta(seconds=1)])
        def raced(*args,**kwargs):
            result = audit(*args,**kwargs)
            append(self.paths,failure(NOW))
            return result
        with patch("agents.analysis_observers.audit",side_effect=raced) as check, \
                self.assertRaisesRegex(ValueError,"OBSERVER_CLOCK_ROLLBACK"):
            self.reader.read(lambda:next(times),retry_poll_append=True)
        self.assertEqual(check.call_count,1)
        self.assertIsNone(self.reader.checked)
        self.assertEqual(self.reader.prefix,{})

    def test_reject_concurrent_appends_and_future_receipts_before_advancing_prefix(self):
        def raced(*args,**kwargs):
            result = audit(*args,**kwargs)
            append(self.paths,failure(NOW+timedelta(seconds=1)))
            return result
        with patch("agents.analysis_observers.audit",side_effect=raced):
            with self.assertRaisesRegex(ValueError,"SESSION_INPUT_CHANGED"):
                self.read()
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.read()
        self.assertEqual(self.reader.prefix,{})
        self.assertEqual(self.read(NOW+timedelta(seconds=2))["status"],"FAILED")

    def test_read_only_and_no_private_fields(self):
        append(self.paths,failure(NOW,"private error example"))
        before = [p.read_bytes() for p in self.paths]
        with patch("socket.socket",side_effect=AssertionError("network")):
            info = self.read()
        self.assertEqual([p.read_bytes() for p in self.paths],before)
        self.assertEqual(info["incident"]["last_code"],"UNCLASSIFIED")
        for token in ("private error",str(self.root),"snapshot","articles","sha256","Bitcoin ETF","room.sqlite"):
            self.assertNotIn(token,json.dumps(info))

    def test_slow_and_broken_ledger_do_not_block_the_other_venue_or_the_market(self):
        other = observation(self.root,"okx")
        app = Research(history(2016),observers=dict(bybit=self.paths,okx=other),clock=lambda:NOW)
        app.update("okx")
        app.next_attempt["okx"] = float("inf")
        waiting, release, done = Event(),Event(),Event()
        real = app.update
        def slow(key):
            waiting.set()
            release.wait(5)
            real(key)
            done.set()
        with patch.object(app,"update",side_effect=slow) as run:
            try:
                pending = app.report()
                self.assertTrue(waiting.wait(2))
                for _ in range(5):
                    views = app.report()["observations"]
                    self.assertEqual(views["bybit"],{"status":"PENDING"})
                    self.assertEqual(views["okx"]["status"],"CURRENT")
                self.assertEqual(run.call_count,1)
            finally:
                release.set()
                self.assertTrue(done.wait(3))
        self.assertEqual(app.report()["observations"]["bybit"]["status"],"CURRENT")
        self.paths[1].write_bytes(b"partial")
        with self.assertLogs(level="WARNING"):
            app.update("bybit")
        report = app.report()
        self.assertEqual(report["observations"]["bybit"],{"status":"UNVERIFIED"})
        self.assertEqual(report["observations"]["okx"]["status"],"CURRENT")
        self.assertEqual(report["market"],pending["market"])
        self.assertFalse(report["orders_enabled"])
