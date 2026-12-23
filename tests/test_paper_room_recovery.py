from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import Mock

from agents.paper_room_audit import audit
from agents.paper_room_observer import encode, failure_code, monitor, observe
if __package__:
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_observer import NOW, market, rss


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)/"room.sqlite"
        self.log = Path(root.name)/"polls.jsonl"
        self.time = NOW
        self.waits = []

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.time += timedelta(seconds=seconds)

    def run_polls(self, collect, *, count=1, retry=True, sleep=None):
        return list(monitor(self.path, provider="bybit", polls=count, collect=collect,
                            retry_once=retry, clock=lambda:self.time, sleep=sleep or self.sleep))

    def test_stale_then_recovered_bar_keeps_original_failure_and_one_fill(self):
        # The middle request returns the previous candle once.
        samples = iter([market(), market(), market(1), market(2)])
        def collect(path, provider, clock):
            self.assertEqual(provider, "bybit")
            return observe(path, provider=provider, market_fetch=lambda _:next(samples),
                           news_fetch=rss, clock=clock)
        polls = self.run_polls(collect, count=3)
        self.assertEqual(self.waits, [305,10,290])
        self.assertEqual(polls[1]["error"], "STALE_MARKET")
        self.assertNotIn("snapshot", polls[1])
        self.assertEqual(polls[2]["snapshot"]["latest"]["execution"]["status"], "FILLED")
        self.log.write_text("".join(encode(r)+"\n" for r in polls), encoding="utf-8")
        report = audit(self.path, poll_log=self.log, with_monitor=True)
        self.assertEqual(report["observations"], 3)
        self.assertEqual(report["backfilled"], 0)
        self.assertEqual(len(report["monitor"]["executions"]), 1)
        health = report["poll_health"]
        self.assertEqual(health["attempts"], 4)
        self.assertEqual(health["market_status"], "OK")
        self.assertEqual(health["last_failure_code"], "STALE_MARKET")
        self.assertEqual(health["failures_by_code"], {"STALE_MARKET":1})
        self.assertEqual(health["uninterrupted_seconds"], 290)

    def test_output_stall_before_or_after_next_target_preserves_current_bar(self):
        for pause,delay in [(290,15),(292,13),(305,0),(310,0),(589,0),(890,15)]:
            with self.subTest(pause=pause):
                self.time=NOW
                self.waits=[]
                def collect(path,provider,clock):
                    return {"poll_utc":clock().isoformat()}
                stream=monitor(self.path,provider="bybit",polls=3,collect=collect,
                               clock=lambda:self.time,sleep=self.sleep)
                next(stream)
                self.time+=timedelta(seconds=pause)
                next(stream)
                self.assertEqual(self.time,NOW+timedelta(seconds=pause+delay))
                self.assertEqual(self.waits,[delay] if delay else [])
                next(stream)
                self.assertEqual(self.time,NOW+timedelta(seconds=1205 if pause==890 else 605))

    def test_failure_crossing_boundary_consumes_that_slot_and_never_retries(self):
        def fail(path,provider,clock):
            self.time+=timedelta(seconds=295)
            raise TimeoutError()
        def collect(*args,**kwargs):
            if self.time==NOW:
                return fail(*args,**kwargs)
            return {"poll_utc":self.time.isoformat()}
        results=self.run_polls(collect,count=2)
        self.assertEqual(len(results),2)
        self.assertEqual(results[0]["error"],"NETWORK_TIMEOUT")
        self.assertEqual(self.waits,[310])
        self.assertEqual(self.time,NOW+timedelta(seconds=605))

    def test_early_wake_clock_rollback_and_repeated_suspension_stop_reads(self):
        for jump,error in [(-1,"CLOCK_ROLLBACK"),(300,"CLOCK_ROLLBACK"),(595,"UNSTABLE_SLOT_CLOCK")]:
            self.time=NOW
            collect=Mock(return_value={"poll_utc":NOW.isoformat()})
            def suspend(seconds):
                self.time+=timedelta(seconds=jump)
            with self.assertRaisesRegex(RuntimeError,error):
                self.run_polls(collect,count=2,sleep=suspend)
            self.assertEqual(collect.call_count,1)

    def test_bound_to_one_retry_only_on_opt_in(self):
        calls = Mock(side_effect=URLError(TimeoutError("private")))
        self.assertEqual(len(self.run_polls(calls, retry=False)), 1)
        self.assertEqual(self.waits, [])
        records = self.run_polls(calls)
        self.assertEqual([r["error"] for r in records], ["NETWORK_TIMEOUT"]*2)
        self.assertNotIn("private", encode(records))
        self.assertEqual(self.waits, [10])
        self.assertEqual(calls.call_count, 3)

    def test_limit_wait_is_from_response_not_dispatch_and_survives_consumer_pause(self):
        for exc in (ValueError("MARKET_RATE_LIMITED"), HTTPError("private",429,"private",{},None)):
            self.time = NOW
            self.waits.clear()
            def collect(path,provider,clock):
                if self.time == NOW:
                    self.time += timedelta(seconds=8,microseconds=123456)
                    raise exc
                return {"poll_utc":clock().isoformat()}
            stream = monitor(self.path,provider="bybit",polls=2,collect=collect,
                             clock=lambda:self.time,sleep=self.sleep,retry_once=True)
            failure = next(stream)
            self.assertNotIn("retry_after_seconds",failure)
            self.time += timedelta(seconds=50)
            self.assertEqual(next(stream)["poll_utc"],
                             (NOW+timedelta(seconds=308,microseconds=123456)).isoformat())
            self.assertEqual(self.waits,[250])

    def test_server_delay_bounds_retry_and_next_regular_slot(self):
        for status,header,waits in (
            (503,"35",[35]),
            (503,format_datetime(NOW+timedelta(seconds=35),usegmt=True),[35]),
            (503,"3",[10]), (503,"invalid",[10]), (503,"290",[305]),
            (503,"595",[605]), (429,"720",[720]), (429,"42",[305]),
        ):
            with self.subTest(status=status,header=header):
                self.time = NOW
                self.waits.clear()
                exc = HTTPError("private",status,"private",{"Retry-After":header},None)
                def fetch(path,provider,clock):
                    if self.time==NOW:
                        raise exc
                    return {"poll_utc":clock().isoformat()}
                rows = self.run_polls(fetch,count=1 if waits[0]<290 else 2)
                self.assertEqual(self.waits,waits)
                self.assertEqual(len(rows),2)
                self.assertNotIn("private",encode(rows))
                self.assertEqual(rows[-1]["poll_utc"],(NOW+timedelta(seconds=sum(waits))).isoformat())

    def test_excessive_server_delay_stops_before_sleep_or_second_request(self):
        for value in ("9"*13,"999999999999","90000"):
            exc = HTTPError("private",503,"private",{"Retry-After":value},None)
            fetch = Mock(side_effect=exc)
            stream = monitor(self.path,provider="okx",polls=2,collect=fetch,
                             clock=lambda:self.time,sleep=self.sleep,retry_once=True)
            row = next(stream)
            self.assertNotIn("private",encode(row))
            with self.assertRaisesRegex(RuntimeError,"POLL_RETRY_DEFERRED"):
                next(stream)
            fetch.assert_called_once()
            self.assertEqual(self.waits,[])

    def test_do_not_retry_conflicting_data_refusals_or_unknown_failures(self):
        for error in (ValueError("REVISED_CLOSED_CANDLE"), ValueError("INVALID_MARKET_IDENTITY"),
                      ValueError("private"), HTTPError("private",429,"private",{},None),
                      HTTPError("private",403,"private",{},None), OSError("private")):
            rows = self.run_polls(Mock(side_effect=error))
            self.assertEqual(len(rows), 1)
            self.assertNotIn("private", encode(rows))
        self.assertEqual(self.waits, [])
        self.assertEqual(failure_code(HTTPError("private",503,"private",{},None)), "TEMPORARY_HTTP_FAILURE")

    def test_boundary_and_clock_faults_cancel_retries(self):
        collect = Mock(side_effect=TimeoutError())
        self.time = NOW.replace(minute=4,second=50)
        self.assertEqual(len(self.run_polls(collect)), 1)
        self.assertEqual(self.waits, [])
        for jump in (-10, 310):
            self.time = NOW
            self.assertEqual(len(self.run_polls(collect, sleep=lambda _:self.sleep(jump))), 1)
        self.assertEqual(collect.call_count, 3)

    def test_rollback_after_retry_wake_stops_before_the_market_read(self):
        fetch = Mock(side_effect=TimeoutError())
        def collect(path,provider,clock):
            if self.waits:
                self.time -= timedelta(microseconds=1)
            return observe(path,provider=provider,market_fetch=fetch,clock=clock)
        stream = monitor(self.path,provider="bybit",polls=1,collect=collect,
                         retry_once=True,clock=lambda:self.time,sleep=self.sleep)
        self.assertEqual(next(stream)["error"],"NETWORK_TIMEOUT")
        with self.assertRaisesRegex(RuntimeError,"CLOCK_ROLLBACK"):
            next(stream)
        fetch.assert_called_once_with("BTCUSDT")
        self.assertEqual(self.waits,[10])
        self.assertFalse(self.path.exists())

    def test_local_clock_failure_does_not_count_as_a_network_attempt(self):
        for fault in (TimeoutError(),ValueError("CLOCK_ROLLBACK")):
            clock = Mock(side_effect=[NOW,fault,NOW,NOW])
            fetch = Mock(side_effect=AssertionError())
            def collect(path,**kw):
                return observe(path,market_fetch=fetch,**kw)
            stream = monitor(self.path,provider="bybit",polls=1,clock=clock,collect=collect,
                             retry_once=True,sleep=self.sleep)
            with self.assertRaisesRegex(RuntimeError,"POLL_CLOCK_UNAVAILABLE"):
                next(stream)
            fetch.assert_not_called()
            self.assertFalse(self.waits)
            self.assertFalse(self.path.exists())

    def test_old_or_untrusted_error_names_do_not_reach_the_monitor(self):
        first = observe(self.path, provider="bybit", market_fetch=lambda _:market(),
                        news_fetch=rss, clock=lambda:NOW)
        for code in ("ValueError", "private"):
            error = {"error":code, "poll_utc":NOW.isoformat(), "orders_enabled":False,
                     "strategy_approved":False}
            self.log.write_text(encode(first)+"\n"+encode(error)+"\n", encoding="utf-8")
            health = audit(self.path, poll_log=self.log)["poll_health"]
            self.assertEqual(health["last_failure_code"], "UNCLASSIFIED")
            self.assertNotIn(code, str(health))
