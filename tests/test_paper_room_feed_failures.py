"""Verify public candle failures, safe retry decisions and observed recovery times."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from agents.paper_room_audit import audit
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode, monitor, observe
from agents.paper_room_resume import resume

if __package__:
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import okx
else:
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import okx


class FeedFailureTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name)/"paper.sqlite"
        self.log = self.db.with_suffix(".jsonl")
        self.now = NOW
        self.waits = []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds)

    def polls(self, provider, fetch, retry=True):
        def collect(path, **kw):
            return observe(path,market_fetch=fetch,news_fetch=rss,**kw)
        return list(monitor(self.db,provider=provider,polls=1,collect=collect,
                            clock=lambda:self.now,sleep=self.sleep,retry_once=retry))

    def test_provider_limit_unknown_and_invalid_status_never_retry_or_echo(self):
        for provider,field,limit in (("bybit","retCode",10006),("okx","code","50011")):
            for payload,expected in (
                ({field:limit},"MARKET_RATE_LIMITED"),
                ({field:123456 if provider=="bybit" else "123456"},"MARKET_REJECTED"),
                ({field:False},"MARKET_STATUS_INVALID"),
                ({field:"0" if provider=="bybit" else 0},"MARKET_STATUS_INVALID"),
                ({field:["private"]},"MARKET_STATUS_INVALID"),
                ({},"MARKET_STATUS_INVALID"),
                (None,"MARKET_STATUS_INVALID"),
            ):
                with self.subTest(provider=provider,payload=payload):
                    if payload is not None:
                        payload.update(msg="private",retMsg="private",data=["private"])
                    fetch = Mock(return_value=payload)
                    rows = self.polls(provider,fetch)
                    fetch.assert_called_once_with("BTCUSDT")
                    self.assertEqual(rows,[dict(error=expected,poll_utc=NOW.isoformat(),
                                                strategy_approved=False,orders_enabled=False)])
        self.assertFalse(self.db.exists())
        self.assertEqual(self.waits,[])

    def test_public_transport_rejects_http_limit_and_malformed_json_without_retry(self):
        for exc,expected in ((HTTPError("private",429,"private",{},None),"HTTP_RATE_LIMITED"),
                             (json.JSONDecodeError("private","private",0),"MARKET_INVALID_JSON"),
                             (UnicodeDecodeError("utf8",b"private",0,1,"private"),"MARKET_INVALID_JSON")):
            with patch("agents.ohlcv_indicators_v225.fetch_public",side_effect=exc) as fetch:
                rows = self.polls("bybit",None)
                fetch.assert_called_once_with("BTCUSDT","bybit")
                self.assertEqual([row["error"] for row in rows],[expected])
                self.assertNotIn("private",encode(rows))
        self.assertFalse(self.db.exists())
        self.assertEqual(self.waits,[])

    def test_only_known_temporary_statuses_allow_a_bounded_retry(self):
        for provider,field,codes in (("bybit","retCode",[10000,10016]),
                                     ("okx","code",["50004","50013","50001"])):
            for code in codes:
                with self.subTest(provider=provider,code=code):
                    self.waits.clear()
                    self.now = NOW
                    fetch = Mock(return_value={field:code,"retMsg":"private"})
                    expected = "MARKET_TIMEOUT" if code in (10000,"50004") else "MARKET_SERVER_ERROR"
                    self.assertEqual(self.polls(provider,fetch,False)[0]["error"],expected)
                    self.assertEqual(self.waits,[])
                    self.assertEqual([r["error"] for r in self.polls(provider,fetch)],[expected]*2)
                    self.assertEqual(self.waits,[10])
                    self.assertEqual(fetch.call_count,3)

    def test_provider_recovery_preserves_strict_validation_and_same_source(self):
        for provider,first,valid in (("bybit",{"retCode":10016},market()),
                                    ("okx",{"code":"50004"},okx(market()["result"]["list"]))):
            self.db = self.log.with_suffix("."+provider)
            self.now = NOW
            rows = self.polls(provider,Mock(side_effect=[first,valid]))
            self.assertTrue(rows[1]["inserted"])
            self.assertTrue(rows[1]["snapshot"]["source"].startswith(provider.upper()))
            self.log.write_text("".join(encode(row)+"\n" for row in rows))
            health = audit(self.db,poll_log=self.log)["poll_health"]
            self.assertEqual(health["uninterrupted_bars"],1)
            self.assertEqual(health["failure_runs"]["latest"]["elapsed_ms"],10000)
            self.assertTrue(health["failure_runs"]["latest"]["inserted"])
        wrong = market()
        wrong["result"]["symbol"] = "ETHUSDT"
        self.assertEqual(self.polls("bybit",Mock(return_value=wrong))[0]["error"],
                         "INVALID_MARKET_IDENTITY")

    def test_resume_keeps_failed_attempts_separate_from_continuous_coverage(self):
        initial = observe(self.db,provider="bybit",market_fetch=lambda _:market(),
                          news_fetch=rss,clock=lambda:self.now)
        self.log.write_text(encode(initial)+"\n")
        fetch = Mock(side_effect=[{"retCode":10000},{"retCode":10006},market(2)])
        def collect(path,**kw):
            return observe(path,market_fetch=fetch,news_fetch=rss,**kw)
        def run():
            return resume(self.db,self.log,provider="bybit",polls=1,collect=collect,
                          clock=lambda:self.now,sleep=self.sleep,retry_once=True)
        self.assertEqual(run()["failures"],2)
        failed = snapshot(self.db,self.now.timestamp,poll_log=self.log)
        self.assertTrue(failed["stale"])
        self.assertEqual(failed["readiness"]["failure_runs"]["latest"]["recovery"],"PENDING")
        self.assertEqual(failed["readiness"]["failures_by_code"],
                         {"MARKET_TIMEOUT":1,"MARKET_RATE_LIMITED":1})
        self.assertEqual(run()["failures"],0)
        report = snapshot(self.db,self.now.timestamp,poll_log=self.log)
        health = report["poll_health"]
        self.assertEqual((health["uninterrupted_bars"],health["news_covered_bars"]),(1,1))
        self.assertEqual(report["backfilled"],1)
        self.assertEqual(health["failure_runs"],report["readiness"]["failure_runs"])
        last = health["failure_runs"]["latest"]
        self.assertEqual((last["failures"],last["recovery"],last["elapsed_ms"]),(2,"LATER_SLOT",300000))
        self.assertEqual((last["first_code"],last["last_code"]),("MARKET_TIMEOUT","MARKET_RATE_LIMITED"))
        self.assertFalse(report["readiness"]["unattended_approved"])

    def test_first_success_closes_each_run_including_duplicates_and_utc_rollover(self):
        def add(row):
            with self.log.open("a") as out:
                out.write(encode(row)+"\n")
        def success(i):
            add(observe(self.db,provider="bybit",market_fetch=lambda _:market(i),
                        news_fetch=rss,clock=lambda:self.now))
        def fail():
            add(dict(error="private",poll_utc=self.now.isoformat(),orders_enabled=False,
                     strategy_approved=False))
        success(0)
        self.sleep(1)
        fail()
        self.now += timedelta(microseconds=1000999)
        success(0)
        health = audit(self.db,poll_log=self.log)["poll_health"]
        last = health["failure_runs"]["latest"]
        self.assertEqual((last["elapsed_ms"],last["inserted"],last["recovery"]),(1000,False,"SAME_SLOT"))
        self.assertEqual(health["uninterrupted_bars"],0)
        self.now = NOW.replace(minute=4,second=59,microsecond=999999)
        fail()
        self.now += timedelta(microseconds=1)
        success(1)
        self.sleep(2)
        success(1)
        runs = audit(self.db,poll_log=self.log)["poll_health"]["failure_runs"]
        self.assertEqual((runs["total"],runs["same_slot"],runs["later_slot"]),(2,1,1))
        self.assertEqual(runs["latest"]["elapsed_ms"],0)
        self.assertEqual(runs["latest"]["recovery"],"LATER_SLOT")
        self.assertNotIn("private",encode(runs))
