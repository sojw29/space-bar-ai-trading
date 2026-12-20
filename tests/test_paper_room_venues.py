from datetime import timedelta
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from agents.paper_room_monitor import server, snapshot
from agents.paper_room_observer import encode, observe
from agents.paper_room_venues import _paired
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


class VenueTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.primary = (root/"primary.db",root/"primary.log")
        self.ref = (root/"ref.db",root/"ref.log")
        self.poll(0)
        self.poll(0,peer=True)

    def poll(self,i,*,peer=False):
        db,log = self.ref if peer else self.primary
        self.now = NOW + timedelta(minutes=5*i)
        event = observe(db,provider="okx" if peer else "bybit",clock=lambda:self.now,news_fetch=rss,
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
        self.assertNotIn("difference_bps",unmatched)
        self.poll(2)
        self.poll(2,peer=True)
        paired = self.comparison()
        self.assertEqual((paired["paired_bars"],paired["excluded_bars"]),(2,1))
        self.now += timedelta(minutes=5)
        self.assertEqual(self.comparison()["status"],"PRIMARY_STALE")
        self.assertNotIn("reference_close",self.comparison())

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

    def test_failed_reference_poll_stays_pinned_across_http_retries(self):
        self.now += timedelta(seconds=1)
        httpd,token = server(self.primary[0],poll_log=self.primary[1],reference=self.ref,clock=self.now.timestamp)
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
                return json.loads(raw)["readiness"]["venue_comparison"]
            finally:
                client.close()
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

    def test_last_day_limits_history_and_excludes_unobserved_candles(self):
        from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
        from agents.paper_room import LOOKBACK
        first = LOOKBACK-1
        bars = [{"timestamp_ms":i*INTERVAL_MS,"close":100.} for i in range(first+290)]
        peer = [dict(bar) for bar in bars]
        peer[first]["close"] = peer[first+17]["close"] = 120.
        steps = [{"meeting":{"verdict":"WAIT"}}]*290
        receipts = dict.fromkeys(range(first,len(bars)))
        direct = dict(receipts)
        del direct[first+17]
        report = _paired({"source":"primary","_evidence":(bars,steps,receipts)},
                         {"source":"other","_evidence":(peer,steps,direct),
                          "poll_health":{"last_poll_utc":NOW.isoformat(),"market_status":"OK"}},NOW.timestamp())
        self.assertEqual(report["paired_bars"],287)
        self.assertEqual(report["excluded_bars"],1)
        self.assertEqual(report["max_absolute_bps"],0.)
