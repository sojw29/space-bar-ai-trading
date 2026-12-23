from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_audit import audit
from agents.paper_room_news import parse_rss, MAX_BYTES
from agents.paper_room_observer import observe, monitor

NOW = datetime(2025, 1, 1, 12, 0, 10, tzinfo=timezone.utc)
END = int(NOW.timestamp()//300)*INTERVAL_MS


def rss(source="coindesk", *, published=NOW, title="Bitcoin ETF filing", count=1):
    item = (f"<item><title>{title}</title><link>https://{source}.com/article?q=1</link>"
            f"<pubDate>{format_datetime(published)}</pubDate></item>")
    return ("<rss><channel>"+item*count+"</channel></rss>").encode()


def market(index=0):
    bars = []
    for step in range(index-219,index+1):
        price = 100+step*.1
        bars.append([str(END+step*INTERVAL_MS),price-.01,price+.02,price-.02,
                     price,2000 if step == -1 else 1100])
    return {"retCode": 0, "time": END+index*INTERVAL_MS+10000, "result": {"symbol": "BTCUSDT", "category": "linear", "list": bars[::-1]}}


class NewsTests(unittest.TestCase):
    def test_categories_observation_and_dedup(self):
        result = parse_rss('coindesk',rss(count=2,published=NOW-timedelta(hours=2)),NOW)
        self.assertEqual(len(result["articles"]),1)
        article = result["articles"][0]
        self.assertEqual(article["observed_at_utc"],NOW.isoformat())
        self.assertEqual(article["assets"],["BTC"])
        self.assertEqual(article["categories"],["ETF"])

    def test_stale_future_empty_and_invalid_sources_are_distinct(self):
        for raw,status in [
            (rss(published=NOW-timedelta(hours=25)), "STALE"),
            (rss(published=NOW+timedelta(seconds=1)), "INVALID"),
            (rss(count=0), "EMPTY"), (rss("another"), "INVALID")]:
            with self.subTest(status=status):
                self.assertEqual(parse_rss("coindesk",raw,NOW)["status"],status)
        for raw in (b"X"*(MAX_BYTES+1),b'<!DOCTYPE rss><rss><channel/></rss>'):
            with self.assertRaises(ValueError):
                parse_rss("coindesk",raw,NOW)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name)/"test.sqlite"

    def poll(self, index=0, *, path=None, raw=None, news=rss, clock=None):
        return observe(path or self.path, provider="bybit",
                       market_fetch=lambda symbol: raw if raw is not None else market(index),
                       news_fetch=news, clock=clock or (lambda: NOW+timedelta(minutes=index*5)))

    def sql(self, query):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query).fetchall()

    def test_duplicate_does_not_reenter_or_rewrite_news(self):
        original = self.poll()["snapshot"]
        self.assertEqual(original["history_bars"],55)
        self.assertEqual(original["bar_open_ms"],END-INTERVAL_MS)
        self.assertEqual(original["latest"]["next_intent"]["side"],"BUY")
        def outage(source):
            raise OSError("feed unavailable")
        repeat = self.poll(news=outage)
        self.assertFalse(repeat["inserted"])
        self.assertEqual(repeat["snapshot"],original)
        self.assertEqual(repeat["news_status"]["coindesk"]["status"],"UNAVAILABLE")
        self.assertEqual(len(self.sql("SELECT stamp FROM observations")),1)
        next_bar = self.poll(1,news=outage)["snapshot"]
        self.assertEqual(next_bar["latest"]["execution"]["status"],"FILLED")
        self.assertTrue(next_bar["news"]["degraded"])
        self.assertFalse(next_bar["news"]["used_for_decisions"])
        self.assertFalse(next_bar["orders_enabled"])
        self.assertFalse(next_bar["strategy_approved"])

    def test_missing_intervals_replay_same_book_without_backdating_news(self):
        reference = self.path.with_name("normal.sqlite")
        self.poll()
        for i in range(15):
            regular = self.poll(i,path=reference)["snapshot"]
        recovered = self.poll(14)["snapshot"]
        self.assertEqual(recovered["backfilled_bars"],13)
        for field in ("history_sha256","latest","summary"):
            self.assertEqual(recovered[field],regular[field])
        self.assertEqual(len(self.sql("SELECT stamp FROM observations")),2)
        self.assertEqual(recovered["summary"]["closed_trades"],1)

    def test_transaction_failure_rolls_back_bars_and_retries_once(self):
        self.poll()
        self.sql("CREATE TRIGGER fail BEFORE INSERT ON observations BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.poll(1)
        self.assertEqual(len(self.sql("SELECT stamp FROM bars")),55)
        self.sql("DROP TRIGGER fail")
        self.assertTrue(self.poll(1)["inserted"])
        self.assertFalse(self.poll(1)["inserted"])
        self.assertEqual(len(self.sql("SELECT stamp FROM bars")),56)

    def test_revised_and_corrupted_history_cannot_advance(self):
        self.poll()
        raw = market(1)
        raw["result"]["list"][2][5] = 0
        with self.assertRaisesRegex(ValueError,"REVISED"):
            self.poll(1,raw=raw)
        self.sql("DELETE FROM bars WHERE stamp=(SELECT MIN(stamp) FROM bars)")
        with self.assertRaisesRegex(ValueError,"HISTORY_MISMATCH"):
            self.poll(1)
        self.assertEqual(len(self.sql("SELECT stamp FROM observations")),1)

    def test_feed_identity_freshness_and_clock(self):
        ahead = market()
        ahead["time"] += 60001
        with self.assertRaisesRegex(ValueError,"INVALID_MARKET_CLOCK"):
            self.poll(raw=ahead)
        invalid = market()
        invalid["result"]["symbol"] = "ETHUSDT"
        with self.assertRaisesRegex(ValueError,"IDENTITY"):
            self.poll(raw=invalid)
        missing = market()
        del missing["time"]
        with self.assertRaisesRegex(ValueError,"MISSING_MARKET_METADATA"):
            self.poll(raw=missing)
        with self.assertRaisesRegex(ValueError,"STALE_MARKET"):
            self.poll(1,raw=market())
        times = iter([NOW,NOW-timedelta(seconds=1)])
        with self.assertRaisesRegex(ValueError,"CLOCK_MOVED"):
            self.poll(clock=lambda:next(times))
        self.assertFalse(self.path.exists())
        self.poll()
        with self.assertRaisesRegex(ValueError,"NO_RECOVERY_OVERLAP"):
            self.poll(300)
        self.sql("UPDATE room_config SET value='{}'")
        with self.assertRaisesRegex(ValueError,"CONFIGURATION_CHANGED"):
            self.poll(1)

    def test_audit_checks_bybit_clock_even_with_a_rebuilt_observation_digest(self):
        from hashlib import sha256
        from agents.paper_room_observer import encode
        snapshot = self.poll()["snapshot"]
        self.assertEqual(snapshot["market_time_ms"],market()["time"])
        for invalid in (END-1,True,market()["time"]+60001):
            payload = encode(dict(snapshot,market_time_ms=invalid))
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE observations SET value=?, digest=?",
                           (payload,sha256(payload.encode()).hexdigest()))
            with self.assertRaisesRegex(ValueError,"INVALID_MARKET_CLOCK"):
                audit(self.path)

    def test_corrupted_observation_cannot_be_returned_on_retry(self):
        self.poll()
        self.sql("UPDATE observations SET value='{}'")
        with self.assertRaisesRegex(ValueError,"OBSERVATION_MISMATCH"):
            self.poll()

    def test_bounded_polling_reports_outage_and_recovers(self):
        calls, waits = [], []
        def collect(path, provider, clock):
            calls.append(path)
            if len(calls) == 1:
                raise OSError("private message")
            return self.poll(1,clock=clock)
        result = list(monitor(self.path,provider="bybit",polls=2,collect=collect,
                              sleep=waits.append,clock=lambda:NOW+timedelta(seconds=sum(waits))))
        self.assertEqual(waits,[305])
        self.assertNotIn("snapshot",result[0])
        self.assertNotIn("private",str(result[0]))
        self.assertTrue(result[1]["inserted"])
        for count in (0,True,290):
            with self.assertRaises(ValueError):
                list(monitor(self.path,provider="bybit",polls=count,collect=collect))

    def test_read_only_reconciliation_reports_interrupted_coverage(self):
        self.poll()
        self.poll(2)
        self.poll(14)
        original = self.path.read_bytes()
        report = audit(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(report["reconciled"])
        self.assertFalse(report["continuous_market_day"])
        self.assertFalse(report["strategy_approved"])
        self.assertEqual(report["observations"],3)
        self.assertEqual(report["backfilled"],12)
        self.assertEqual(report["summary"]["closed_trades"],1)
        self.sql("UPDATE observations SET value='{}' WHERE stamp=(SELECT MIN(stamp) FROM observations)")
        with self.assertRaisesRegex(ValueError,"OBSERVATION_MISMATCH"):
            audit(self.path)

    def test_no_database_created_by_audit(self):
        with self.assertRaises(sqlite3.OperationalError):
            audit(self.path)
        self.assertFalse(self.path.exists())

    def test_news_cannot_affect_the_book(self):
        def altered(source):
            return rss(source,title="Bitcoin exchange hack")
        normal = self.poll()["snapshot"]
        changed = self.poll(path=self.path.with_name("news.sqlite"),news=altered)["snapshot"]
        self.assertNotEqual(normal["news"],changed["news"])
        self.assertEqual(normal["latest"],changed["latest"])
        self.assertEqual(json.loads(json.dumps(normal, allow_nan=False)),normal)
