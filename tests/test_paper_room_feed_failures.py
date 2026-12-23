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

    def polls(self, provider, fetch, retry=True, news=rss):
        def collect(path, **kw):
            return observe(path,market_fetch=fetch,news_fetch=news,**kw)
        return list(monitor(self.db,provider=provider,polls=1,collect=collect,
                            clock=lambda:self.now,sleep=self.sleep,retry_once=retry))

    def test_stale_market_skips_rss_and_leaves_time_for_current_slot_retry(self):
        self.now = NOW+timedelta(seconds=270)
        fetch = Mock(side_effect=[market(-1),market()])
        def slow_news(source):
            self.now += timedelta(seconds=3)
            return rss(source)
        news = Mock(side_effect=slow_news)
        failed,recovered = self.polls("bybit",fetch,news=news)
        self.assertEqual(failed["error"],"STALE_MARKET")
        self.assertEqual(self.waits,[10])
        self.assertEqual(news.call_count,2)
        self.assertEqual(fetch.call_count,2)
        self.assertTrue(recovered["inserted"])
        self.log.write_text(encode(failed)+"\n"+encode(recovered)+"\n")
        report = snapshot(self.db,self.now.timestamp,poll_log=self.log)
        self.assertEqual(report["poll_health"]["failure_runs"]["same_slot"],1)
        self.assertEqual(report["poll_health"]["uninterrupted_bars"],1)
        self.assertFalse(report["stale"] or report["orders_enabled"])

    def test_retry_paused_before_market_read_does_not_consume_next_slot(self):
        for provider in ("bybit","okx"):
            with self.subTest(provider=provider):
                self.now = NOW
                self.waits.clear()
                db = self.db.with_suffix("."+provider)
                def response(i):
                    data = market(i)
                    return data if provider=="bybit" else okx(data["result"]["list"])
                fetch = Mock(side_effect=[TimeoutError(),response(1),response(2)])
                def collect(path, **kw):
                    if self.now==NOW+timedelta(seconds=10):
                        # Retry sleep ended on time. Suspend just before
                        # the observer reads the market request cutoff.
                        self.now = NOW.replace(minute=5,second=0)
                    return observe(path,market_fetch=fetch,news_fetch=rss,**kw)
                rows = list(monitor(db,provider=provider,polls=2,collect=collect,
                                    clock=lambda:self.now,sleep=self.sleep,retry_once=True))
                self.assertEqual(fetch.call_count,2)
                self.assertEqual(self.waits,[10,15])
                self.assertEqual(len(rows),2)
                self.assertEqual(rows[0]["error"],"NETWORK_TIMEOUT")
                self.assertEqual(rows[1]["poll_utc"],NOW.replace(minute=5,second=15).isoformat())
                self.log.write_text("".join(encode(r)+"\n" for r in rows))
                health = audit(db,poll_log=self.log)["poll_health"]
                self.assertEqual(health["failure_runs"]["later_slot"],1)
                self.assertEqual(health["attempts"],2)

    def test_retry_admitted_one_microsecond_before_close_still_checks_response(self):
        self.now = NOW.replace(minute=4,second=49,microsecond=999999)
        def receive(symbol):
            if self.now.second==49:
                raise TimeoutError()
            self.now += timedelta(microseconds=1)
            return market()
        fetch = Mock(side_effect=receive)
        rows = self.polls("bybit",fetch,news=Mock(side_effect=AssertionError()))
        self.assertEqual(fetch.call_count,2)
        self.assertEqual([row["error"] for row in rows],["NETWORK_TIMEOUT","MARKET_WINDOW_EXPIRED"])
        self.assertFalse(self.db.exists())

    def test_current_response_returning_at_next_close_skips_all_feeds(self):
        def late(symbol):
            self.now += timedelta(seconds=290)
            return okx(market()["result"]["list"])
        news = Mock(side_effect=AssertionError("expired market"))
        result, = self.polls("okx",late,news=news)
        self.assertEqual(result["error"],"MARKET_WINDOW_EXPIRED")
        self.assertEqual(self.waits,[])
        self.assertFalse(self.db.exists())

    def test_feed_deadline_stops_remaining_primary_and_backup_requests(self):
        for late in ("coindesk","cointelegraph","theblock"):
            for fails in (False,True):
                with self.subTest(source=late,unavailable=fails):
                    self.now = NOW
                    calls = []
                    def news(source):
                        calls.append(source)
                        if source==late:
                            self.now += timedelta(seconds=290)
                            if fails:
                                raise TimeoutError("private")
                            return rss(source)
                        return b"bad"
                    row, = self.polls("bybit",lambda _:market(),news=news)
                    self.assertEqual(calls[-1],late)
                    self.assertEqual(row["error"],"NEWS_WINDOW_EXPIRED")
                    self.assertNotIn("private",encode(row))
                    self.assertFalse(self.db.exists())
        self.assertEqual(self.waits,[])

    def test_last_microsecond_remains_eligible_and_keeps_actual_news_time(self):
        def news(source):
            self.now = NOW+timedelta(seconds=289,microseconds=999999)
            return rss(source)
        row, = self.polls("bybit",lambda _:market(),news=news)
        self.assertEqual(row["poll_utc"],self.now.isoformat())
        articles = row["snapshot"]["news"]["articles"]
        self.assertEqual(len(articles),2)
        self.assertTrue(all(x["observed_at_utc"]==row["poll_utc"] for x in articles))
        self.log.write_text(encode(row)+"\n")
        self.assertEqual(audit(self.db,poll_log=self.log)["observations"],1)

    def test_clock_regression_after_feed_failure_stops_before_next_request(self):
        def news(source):
            self.now -= timedelta(microseconds=1)
            raise TimeoutError()
        feed = Mock(side_effect=news)
        row, = self.polls("bybit",lambda _:market(),news=feed)
        self.assertEqual(row["error"],"CLOCK_MOVED_BACKWARD")
        feed.assert_called_once_with("coindesk")
        self.assertFalse(self.db.exists())

    def test_bad_candle_numbers_and_structure_leave_safe_nonretryable_records(self):
        huge = market()
        huge["result"]["list"][-1][5] = 10**400
        short = market()
        short["result"]["list"] = []
        broken = market()
        broken["result"]["list"][-1] = ["private"]
        stamp = market()
        stamp["result"]["list"][-1][0] = "private"
        for provider,response,code in (
            ("bybit",huge,"INVALID_OHLCV_VALUE"),
            ("okx",okx(huge["result"]["list"]),"INVALID_OHLCV_VALUE"),
            ("bybit",short,"INSUFFICIENT_OHLCV"),
            ("bybit",broken,"INVALID_OHLCV_ROW"),
            ("bybit",stamp,"INVALID_CANDLE_TIMESTAMP"),
            ("okx",{"code":"0","data":[["private"]]},"INVALID_OKX_CANDLE"),
        ):
            fetch = Mock(return_value=response)
            row, = self.polls(provider,fetch,news=Mock(side_effect=AssertionError()))
            self.assertEqual(row["error"],code)
            self.assertNotIn("private",encode(row))
            fetch.assert_called_once_with("BTCUSDT")
        self.assertFalse(self.db.exists())
        self.assertEqual(self.waits,[])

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
        # The rate limit arrived ten seconds after the first timeout.
        # The next request must wait a full bar from this second failure.
        self.assertEqual(self.waits,[305,10,300])
        self.assertEqual((last["failures"],last["recovery"],last["elapsed_ms"]),(2,"LATER_SLOT",310000))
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
