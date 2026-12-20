from datetime import timedelta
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

    def test_bound_to_one_retry_only_on_opt_in(self):
        calls = Mock(side_effect=URLError(TimeoutError("private")))
        self.assertEqual(len(self.run_polls(calls, retry=False)), 1)
        self.assertEqual(self.waits, [])
        records = self.run_polls(calls)
        self.assertEqual([r["error"] for r in records], ["NETWORK_TIMEOUT"]*2)
        self.assertNotIn("private", encode(records))
        self.assertEqual(self.waits, [10])
        self.assertEqual(calls.call_count, 3)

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
