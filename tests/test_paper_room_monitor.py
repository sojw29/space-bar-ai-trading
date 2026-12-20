from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Event, Semaphore, Thread
from unittest.mock import patch
import unittest

from agents import paper_room_monitor as monitor
from agents.paper_room_monitor import server
from agents.paper_room_observer import encode, observe
if __package__:
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_observer import NOW, market, rss


class MonitorTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name)/"book.sqlite"
        self.first = observe(self.path, provider="bybit", market_fetch=lambda _:market(),
                             news_fetch=rss, clock=lambda:NOW)
        self.initial = self.first["snapshot"]
        self.now = NOW.timestamp()
        self.start_monitor()

    def start_monitor(self, log=None):
        self.httpd, self.token = server(self.path,clock=lambda:self.now,poll_log=log)
        self.thread = Thread(target=self.httpd.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.thread.join,5)
        self.addCleanup(self.httpd.shutdown)

    def request(self,path="/api/room",verb="GET",**extra):
        conn = HTTPConnection(*self.httpd.server_address,timeout=3)
        try:
            headers = {"Authorization":"Bearer "+self.token,**extra}
            conn.request(verb,path,headers=headers)
            response = conn.getresponse()
            return response.status,response.headers,response.read()
        finally:
            conn.close()

    def test_loopback_only_and_no_token_in_static_files(self):
        self.assertEqual(self.httpd.server_address[0],"127.0.0.1")
        for path in ("/","/room.css","/room.js"):
            code,headers,body = self.request(path)
            self.assertEqual(code,200)
            self.assertNotIn(self.token.encode(),body)
            self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"],"no-store")

    def test_refuse_other_hosts_origins_methods_and_paths(self):
        for headers,code in [({"Host":"other.invalid"},403),
                             ({"Origin":"https://other.invalid"},403),
                             ({"Authorization":""},401),({"Authorization":"Bearer old"},401)]:
            self.assertEqual(self.request(**headers)[0],code)
        self.assertEqual(self.request("/book.sqlite")[0],404)
        self.assertEqual(self.request("/api/room?token="+self.token)[0],404)
        self.assertEqual(self.request(verb="POST")[0],501)

    def test_reconciled_decision_matches_ledger_and_expires(self):
        original = self.path.read_bytes()
        status,headers,body = self.request()
        self.assertEqual(status,200)
        data = json.loads(body)
        self.assertFalse(data["stale"])
        self.assertFalse(data["orders_enabled"])
        self.assertEqual(data["monitor"]["latest"],self.initial["latest"])
        self.assertEqual(data["summary"],self.initial["summary"])
        self.assertEqual(len(data["monitor"]["candles"]),48)
        self.now += 290
        self.assertTrue(json.loads(self.request()[2])["stale"])
        self.assertEqual(self.path.read_bytes(),original)

    def test_clock_fault_or_unreadable_storage_hides_results(self):
        self.now -= 1
        self.assertEqual(self.request()[0],503)
        self.now += 1
        self.path.write_bytes(b"invalid")
        code,_,body = self.request()
        self.assertEqual(code,503)
        self.assertEqual(body,b"")

    def test_valid_older_book_and_alternate_history_rejected_until_restored(self):
        old = self.path.read_bytes()
        self.assertEqual(self.request()[0],200)
        now = NOW + timedelta(minutes=5)
        self.now = now.timestamp()
        observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                news_fetch=rss,clock=lambda:now)
        current = self.path.read_bytes()
        self.assertEqual(json.loads(self.request()[2])["observations"],2)
        self.path.write_bytes(old)
        self.assertEqual(self.request()[0],503)
        observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                news_fetch=rss,clock=lambda:now+timedelta(seconds=1))
        self.now += 1
        self.assertEqual(self.request()[0],503)
        self.path.write_bytes(current)
        self.assertEqual(self.request()[0],200)

    def test_removing_or_rewriting_a_failed_poll_cannot_restore_fresh_status(self):
        log = self.path.with_suffix(".jsonl")
        self.start_monitor(log)
        self.now += 2
        first = encode(self.first)+"\n"
        failure = {"error":"STALE_MARKET","poll_utc":(NOW+timedelta(seconds=1)).isoformat(),
                   "orders_enabled":False,"strategy_approved":False}
        original = first + encode(failure)+"\n"
        log.write_text(original)
        self.assertTrue(json.loads(self.request()[2])["stale"])
        log.write_text(first)
        self.assertEqual(self.request()[0],503)
        log.write_text(first+encode({**failure,"error":"OSError"})+"\n")
        self.assertEqual(self.request()[0],503)
        retry = observe(self.path, provider="bybit", market_fetch=lambda _:market(),
                        news_fetch=rss,clock=lambda:NOW+timedelta(seconds=2))
        log.write_text(original+encode(retry)+"\n")
        self.assertFalse(json.loads(self.request()[2])["stale"])

    def test_failed_clock_check_does_not_pin_unverified_poll(self):
        log = self.path.with_suffix(".jsonl")
        self.start_monitor(log)
        first = encode(self.first)+"\n"
        log.write_text(first)
        self.assertEqual(self.request()[0],200)
        retry = observe(self.path, provider="bybit", market_fetch=lambda _:market(),
                        news_fetch=rss,clock=lambda:NOW+timedelta(seconds=1))
        log.write_text(first+encode(retry)+"\n")
        self.assertEqual(self.request()[0],503)
        log.write_text(first)
        self.assertEqual(self.request()[0],200)

    def test_slow_error_response_does_not_block_a_valid_retry(self):
        sent, release = Event(), Event()
        handler = self.httpd.RequestHandlerClass
        respond = handler.respond

        def delayed_response(instance, status, *args):
            respond(instance,status,*args)
            if status == 503 and not sent.is_set():
                sent.set()
                release.wait(5)

        with patch.object(handler, "respond", delayed_response):
            self.now -= 1
            try:
                self.assertEqual(self.request()[0],503)
                self.assertTrue(sent.wait(2))
                self.now += 1
                self.assertEqual(self.request()[0],200)
            finally:
                release.set()

    @contextmanager
    def overlap(self, count=2, stage="audit"):
        """Pause the owner until each follower has actually joined."""
        started, release, joined = Event(), Event(), Semaphore(0)
        original = getattr(monitor,stage)
        wait = monitor._SharedAudit.wait

        def pause(*args,**kwargs):
            result = original(*args,**kwargs)
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return result

        def waiting(batch):
            joined.release()
            return wait(batch)

        with patch.object(monitor,stage,side_effect=pause) as calls, \
                patch.object(monitor._SharedAudit,"wait",waiting), ThreadPoolExecutor(count) as pool:
            try:
                replies = [pool.submit(self.request)]
                self.assertTrue(started.wait(2))
                for _ in range(count-1):
                    replies.append(pool.submit(self.request))
                    self.assertTrue(joined.acquire(timeout=2))
                yield
            finally:
                release.set()
            self.replies = [f.result() for f in replies]
            self.assertEqual(calls.call_count,1)

    def test_overlapping_readers_share_one_sample_then_refresh_independently(self):
        with self.overlap(4):
            self.assertEqual(self.request(Authorization="")[0],401)
            self.assertEqual(self.request(Origin="https://other.invalid")[0],403)
            self.assertEqual(self.request("/room.css")[0],200)
            code,_,body = self.request()
            self.assertEqual((code,body),(503,b""))
            self.now += 2
        for code,headers,body in self.replies:
            self.assertEqual(code,200)
            self.assertEqual(headers["Cache-Control"],"no-store")
            self.assertEqual(body,self.replies[0][2])
            self.assertEqual(json.loads(body)["age_ms"],12000)
        self.now += 290
        self.assertTrue(json.loads(self.request()[2])["stale"])
        self.now -= 1
        self.assertEqual(self.request()[0],503)

    def test_request_after_freshness_sample_cannot_join(self):
        with self.overlap(1,"assess"):
            self.now += 300
            code,_,body = self.request()
            self.assertEqual((code,body),(503,b""))
        self.assertFalse(json.loads(self.replies[0][2])["stale"])
        self.assertTrue(json.loads(self.request()[2])["stale"])

    def test_timed_out_viewer_does_not_cancel_the_audit(self):
        with self.overlap(1), patch.object(monitor._SharedAudit,"WAIT_SECONDS",0):
            code,_,body = self.request()
            self.assertEqual((code,body),(503,b""))
        self.assertEqual(self.replies[0][0],200)
        self.assertEqual(self.request()[0],200)

    def test_changed_book_withholds_every_response_and_next_read_recovers(self):
        with self.overlap():
            now = NOW+timedelta(minutes=5)
            self.now = now.timestamp()
            observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                    news_fetch=rss,clock=lambda:now)
        for code,_,body in self.replies:
            self.assertEqual((code,body),(503,b""))
        self.assertEqual(json.loads(self.request()[2])["observations"],2)

    def test_shared_failure_does_not_reuse_last_good_response_or_pin_clock(self):
        self.assertEqual(self.request()[0],200)
        with self.overlap():
            self.now -= 1
        for code,_,body in self.replies:
            self.assertEqual((code,body),(503,b""))
        self.now += 1
        self.assertEqual(self.request()[0],200)

    def test_rollback_after_expiry_cannot_revive_a_previous_decision(self):
        self.now+=305
        self.assertTrue(json.loads(self.request()[2])["stale"])
        self.now-=300
        for _ in range(2):
            code,_,body=self.request()
            self.assertEqual((code,body),(503,b""))
        self.now+=300
        self.assertTrue(json.loads(self.request()[2])["stale"])
        # Once a newer bar is observed its own age may legitimately drop.
        later=NOW+timedelta(minutes=5)
        observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                news_fetch=rss,clock=lambda:later)
        current=json.loads(self.request()[2])
        self.assertFalse(current["stale"])
        self.assertEqual(current["age_ms"],15000)

    def test_new_readers_cannot_renew_a_candle_under_a_frozen_clock(self):
        with patch.object(monitor,"_elapsed_ns",return_value=0) as timer:
            self.assertFalse(json.loads(self.request()[2])["stale"])
            for ns in (100_000_400_000,200_000_800_000,289_999_999_999):
                timer.return_value = ns
                self.assertFalse(json.loads(self.request()[2])["stale"])
            timer.return_value = 290_000_000_000
            result = json.loads(self.request()[2])
            self.assertTrue(result["stale"])
            self.assertEqual(result["readiness"]["checks"]["market"],"STALE")
            self.assertEqual((result["age_ms"],result["freshness_age_ms"]),(10000,300000))
            self.assertIn("market",result["readiness"]["outstanding"])

    def test_elapsed_time_cannot_validate_future_receipts_or_reset_at_new_bar(self):
        with patch.object(monitor,"_elapsed_ns",return_value=1) as timer:
            self.assertEqual(self.request()[0],200)
            timer.return_value += 620_000_000_000
            later = NOW+timedelta(minutes=5)
            observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                    news_fetch=rss,clock=lambda:later)
            self.assertEqual(self.request()[0],503)
            self.now = later.timestamp()
            report = json.loads(self.request()[2])
            self.assertEqual((report["age_ms"],report["freshness_age_ms"]),(10000,330000))
            self.assertTrue(report["stale"])
            later += timedelta(minutes=5)
            observe(self.path,provider="bybit",market_fetch=lambda _:market(2),
                    news_fetch=rss,clock=lambda:later)
            self.now = later.timestamp()+30
            current = json.loads(self.request()[2])
            self.assertFalse(current["stale"])
            self.assertEqual(current["freshness_age_ms"],40000)
            self.now -= 1
            timer.return_value += 5_000_000_000
            self.assertEqual(self.request()[0],503)

    def test_invalid_elapsed_clock_and_failed_audit_do_not_pin(self):
        with patch.object(monitor,"_elapsed_ns",return_value=1000) as timer:
            self.assertEqual(self.request()[0],200)
            self.now += 310
            for invalid in (999, -1, None, True, float("nan")):
                timer.return_value = invalid
                self.assertEqual(self.request()[0],503)
            timer.return_value = 2000
            with patch.object(monitor,"encode",side_effect=ValueError("failed serialization")):
                self.assertEqual(self.request()[0],503)
            self.now -= 310
            report = json.loads(self.request()[2])
            self.assertFalse(report["stale"])
            self.assertEqual(report["freshness_age_ms"],10000)

    def test_shared_batch_samples_one_clock_after_admission(self):
        with patch.object(monitor,"_elapsed_ns",return_value=0) as timer:
            self.assertEqual(self.request()[0],200)
            with self.overlap(4):
                timer.return_value = 290_000_000_000
            self.assertEqual(timer.call_count,2)
            for code,_,body in self.replies:
                self.assertEqual(code,200)
                self.assertTrue(json.loads(body)["stale"])
                self.assertEqual(self.replies[0][2],body)

    def test_clock_guard_separates_server_time_from_bar_age(self):
        self.now+=350
        self.assertTrue(json.loads(self.request()[2])["stale"])
        original=self.path.read_bytes()
        later=NOW+timedelta(minutes=5)
        observe(self.path,provider="bybit",market_fetch=lambda _:market(1),
                news_fetch=rss,clock=lambda:later)
        self.now=later.timestamp()
        self.assertEqual(self.request()[0],503)
        # The rejected snapshot must not pin the longer ledger.
        self.path.write_bytes(original)
        self.now+=50
        self.assertTrue(json.loads(self.request()[2])["stale"])

    def test_outage_appended_during_snapshot_returns_empty_error_then_stale(self):
        from agents.paper_room_checks import assess
        log = self.path.with_suffix(".jsonl")
        log.write_text(encode(self.first)+"\n")
        self.start_monitor(log)
        self.now += 2
        self.assertEqual(self.request()[0],200)
        def fail_during_read(*args):
            with log.open("a") as stream:
                stream.write(encode({"poll_utc":(NOW+timedelta(seconds=1)).isoformat(),
                                     "error":"NETWORK_TIMEOUT","orders_enabled":False,
                                     "strategy_approved":False})+"\n")
            return assess(*args)
        with patch("agents.paper_room_monitor.assess",fail_during_read):
            code,_,body = self.request()
            self.assertEqual((code,body),(503,b""))
        retry = json.loads(self.request()[2])
        self.assertEqual(retry["readiness"]["checks"]["market"],"STALE")
        self.assertTrue(retry["stale"])

    def test_observer_wal_change_without_poll_log_rejects_result(self):
        from contextlib import closing
        import sqlite3
        from agents.paper_room_checks import assess
        with closing(sqlite3.connect(self.path,timeout=0)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
            def change(*args):
                writer.execute("PRAGMA user_version=1")
                return assess(*args)
            with patch("agents.paper_room_monitor.assess",change):
                code,_,body = self.request()
                self.assertEqual((code,body),(503,b""))
            self.assertEqual(self.request()[0],200)

    def test_chart_keeps_actual_receipt_time_for_warmup_recovery_and_retry(self):
        def chart():
            report = json.loads(self.request()[2])["monitor"]
            sources = report["candle_sources"]
            self.assertEqual(len(sources),48)
            self.assertEqual([s["bar_open_ms"] for s in sources],
                             [c["timestamp_ms"] for c in report["candles"]])
            return sources

        def poll(i, late=0):
            now = NOW+timedelta(minutes=5*i,seconds=late)
            self.now = now.timestamp()
            observe(self.path,provider="bybit",market_fetch=lambda _:market(i),
                    clock=lambda:now,news_fetch=rss)
            return now.isoformat()

        initial = chart()
        self.assertEqual([s["kind"] for s in initial],["WARMUP"]*47+["DIRECT"])
        self.assertTrue(all(s["received_utc"]==NOW.isoformat() for s in initial))
        received = poll(3)
        after = chart()
        self.assertEqual(after[:-3],initial[3:])
        self.assertEqual([s["kind"] for s in after[-3:]],["BACKFILLED","BACKFILLED","DIRECT"])
        self.assertTrue(all(s["received_utc"]==received for s in after[-3:]))
        poll(3,5)
        self.assertEqual(chart(),after)
        later = poll(60)
        self.assertEqual([s["kind"] for s in chart()],["BACKFILLED"]*47+["DIRECT"])
        self.assertTrue(all(s["received_utc"]==later for s in chart()))
