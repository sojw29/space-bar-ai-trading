from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
from contextlib import closing
import unittest

from agents.paper_room_audit import audit
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode, observe
from agents.paper_room_poll_health import reconcile_polls
if __package__:
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_observer import NOW, market, rss


def failure(at):
    return {"error":"OSError", "poll_utc":at.isoformat(),
            "orders_enabled":False, "strategy_approved":False}


class PollHealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name)/"book.sqlite"
        self.log = Path(directory.name)/"polls.jsonl"
        self.first = self.poll(0)

    def poll(self, index, offset=0, news=rss):
        now = NOW+timedelta(minutes=index*5,seconds=offset)
        return observe(self.db,provider="bybit",market_fetch=lambda _:market(index),
                       news_fetch=news,clock=lambda:now)

    def write(self, *polls):
        self.log.write_text("".join(encode(p)+"\n" for p in polls),encoding="utf-8")

    def health(self):
        return audit(self.db,poll_log=self.log)["poll_health"]

    def test_only_normalized_http_hints_are_replayable(self):
        row = dict(failure(NOW),error="HTTP_RATE_LIMITED")
        for delay in (True,0,-1,300,301.0,"301",10**12):
            with self.subTest(delay=delay),self.assertRaisesRegex(ValueError,"INVALID_FAILURE_RECORD"):
                self.write(self.first,dict(row,retry_after_seconds=delay))
                self.health()
        for code in ("NETWORK_TIMEOUT","MARKET_RATE_LIMITED","unknown"):
            self.write(self.first,dict(row,error=code,retry_after_seconds=399))
            with self.assertRaisesRegex(ValueError,"INVALID_FAILURE_RECORD"):
                self.health()
        for seconds in (360,None):
            self.write(self.first,dict(row,retry_after_seconds=seconds),
                       failure(NOW+timedelta(seconds=360,microseconds=-1)))
            with self.assertRaisesRegex(ValueError,"POLL_BEFORE_RETRY_DEADLINE"):
                self.health()
        self.write(self.first,dict(row,retry_after_seconds=360),failure(NOW+timedelta(seconds=360)))
        self.assertNotIn("retry_after_seconds",self.health()["failure_runs"]["latest"])

    def test_failure_immediately_invalidates_fresh_decision_and_clock_is_checked(self):
        self.write(self.first,failure(NOW+timedelta(seconds=1)))
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            snapshot(self.db,clock=NOW.timestamp,poll_log=self.log)
        result = snapshot(self.db,clock=lambda:NOW.timestamp()+2,poll_log=self.log)
        self.assertLess(result["age_ms"],300000)
        self.assertTrue(result["stale"])
        self.assertEqual(result["poll_health"]["market_status"],"FAILED")
        self.assertIsNone(result["poll_health"]["latest_news_status"])
        self.assertFalse(result["strategy_approved"])

    def test_duplicate_updates_news_health_without_replacing_history(self):
        def unavailable(source):
            raise OSError("offline")
        other = self.poll(0,1,unavailable)
        self.write(self.first,other)
        data = audit(self.db,poll_log=self.log,with_monitor=True)
        self.assertEqual(data["observations"],1)
        self.assertEqual(data["poll_health"]["duplicates"],1)
        self.assertEqual(data["poll_health"]["latest_news_status"]["coindesk"],"UNAVAILABLE")
        self.assertEqual(data["monitor"]["news"]["sources"]["coindesk"]["status"],"OK")
        self.assertEqual(data["poll_health"]["degraded_news_polls"],1)

    def test_failure_retry_and_recovery_do_not_credit_unobserved_time(self):
        self.write(self.first,failure(NOW+timedelta(seconds=1)),self.poll(0,2))
        self.assertEqual(self.health()["uninterrupted_seconds"],0)
        self.write(self.first,self.poll(1),failure(NOW+timedelta(minutes=10)),self.poll(3),self.poll(4))
        data = audit(self.db,poll_log=self.log)
        self.assertEqual(data["backfilled"],1)
        self.assertEqual(data["poll_health"]["failures"],1)
        self.assertEqual(data["poll_health"]["uninterrupted_seconds"],300)
        self.assertEqual(data["poll_health"]["market_status"],"OK")
        self.assertFalse(data["poll_health"]["uninterrupted_day"])
        runs = data["poll_health"]["coverage_runs"]
        for key in ("market","news"):
            self.assertEqual(runs[key]["last_interruption"],{
                "reason":"BACKFILL","poll_utc":(NOW+timedelta(minutes=15)).isoformat()})
            self.assertEqual(runs[key]["bars"],2)

    def test_one_failed_attempt_and_same_slot_insert_restart_both_clocks(self):
        lost = failure(NOW+timedelta(minutes=5))
        self.write(self.first,lost)
        partial = self.health()["coverage_runs"]
        self.assertEqual(partial["required_bars"],289)
        self.assertEqual(partial["as_of_utc"],lost["poll_utc"])
        for key in ("market","news"):
            self.assertEqual(partial[key],dict(bars=0,start_utc=None,elapsed_seconds=0,
                             last_interruption=dict(reason="MARKET_FAILURE",poll_utc=lost["poll_utc"])))
        retry = self.poll(1,11)
        next_bar = self.poll(2)
        self.write(self.first,lost,retry,next_bar)
        report = snapshot(self.db,clock=(NOW+timedelta(minutes=10)).timestamp,poll_log=self.log)
        runs = report["readiness"]["coverage_runs"]
        self.assertEqual(runs,report["poll_health"]["coverage_runs"])
        self.assertEqual(runs["as_of_utc"],next_bar["poll_utc"])
        for key in ("market","news"):
            self.assertEqual(runs[key],dict(bars=2,start_utc=retry["poll_utc"],elapsed_seconds=289,
                             last_interruption=partial[key]["last_interruption"]))
        self.assertNotIn("OSError",encode(runs))

    def test_news_interruption_survives_healthy_duplicate_until_new_bar(self):
        def unavailable(source):
            raise OSError("offline")
        lost = self.poll(0,1,unavailable)
        retry = self.poll(0,2)
        self.write(self.first,lost,retry)
        runs = self.health()["coverage_runs"]
        self.assertIsNone(runs["news"]["start_utc"])
        self.assertEqual(runs["news"]["last_interruption"],
                         dict(reason="NO_USABLE_FEED",poll_utc=lost["poll_utc"]))
        new = self.poll(1)
        self.write(self.first,lost,retry,new)
        updated = self.health()["coverage_runs"]
        self.assertEqual(updated["market"],dict(start_utc=self.first["poll_utc"],bars=2,
                         elapsed_seconds=300,last_interruption=None))
        self.assertEqual(updated["news"],dict(start_utc=new["poll_utc"],bars=1,
                         elapsed_seconds=0,last_interruption=runs["news"]["last_interruption"]))

    def test_reject_substitution_truncation_missing_or_extra_insertion(self):
        second = self.poll(1)
        changed = deepcopy(second)
        changed["snapshot"]["summary"]["open_quantity"] = 42
        for sequence in ([],[self.first],[second],[self.first,self.first,second],
                         [self.first,changed],[second,self.first]):
            with self.subTest(length=len(sequence)):
                self.write(*sequence)
                with self.assertRaises(ValueError):
                    self.health()
        self.write(self.first,second)
        for raw in (b'{"poll_utc":',b'{"poll_utc":1,"poll_utc":2}\n',b'0\n',b'\n'):
            data = encode(self.first)+"\n"+encode(second)+"\n"
            self.log.write_bytes(data.encode()+raw)
            with self.assertRaises(ValueError):
                self.health()

    def test_reject_unsafe_malformed_or_reordered_events(self):
        for changes in ({"orders_enabled":True},{"strategy_approved":0},{"error":""},
                        {"poll_utc":"2025-01-01T10:00:00"},{"poll_utc":(NOW-timedelta(seconds=5)).isoformat()}):
            self.write(self.first,{**failure(NOW),**changes})
            with self.assertRaises(ValueError):
                self.health()
        for changes in ({"inserted":1},{"news_status":{}},{"poll_utc":(NOW+timedelta(seconds=1)).isoformat()}):
            self.write({**self.first,**changes})
            with self.assertRaises(ValueError):
                self.health()

    def test_verify_intermediate_pnl_even_if_database_and_log_digests_agree(self):
        later = self.poll(1)
        row = self.first["snapshot"]
        row["summary"]["realized_pnl"] = 500
        payload = encode(row)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE observations SET value=?, digest=? WHERE stamp=?",
                       (payload,sha256(payload.encode()).hexdigest(),row["bar_open_ms"]))
        self.write(self.first,later)
        with self.assertRaisesRegex(ValueError,"REPLAY_DIVERGENCE"):
            self.health()

    def test_elapsed_day_uses_actual_poll_times_not_just_utc_bar_labels(self):
        entries, digests = [], []
        for i in range(289):
            entry = deepcopy(self.first)
            entry["poll_utc"] = (NOW+timedelta(minutes=i*5,seconds=1 if i==0 else 0)).isoformat()
            row = entry["snapshot"]
            row["bar_open_ms"] += 300000*i
            row["observed_at_utc"] = entry["poll_utc"]
            entries.append(entry)
            digests.append(sha256(encode(row).encode()).hexdigest())
        self.write(*entries)
        self.assertFalse(reconcile_polls(self.log,digests)["uninterrupted_day"])
        retry = {**entries[-1],"inserted":False,"poll_utc":(NOW+timedelta(days=1,seconds=1)).isoformat()}
        self.write(*entries,retry)
        self.assertTrue(reconcile_polls(self.log,digests)["uninterrupted_day"])
