from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

from agents.paper_room_audit import audit
from agents.paper_room_news import collect_news, parse_rss
from agents.paper_room_news_health import NewsHistory, source_states
from agents.paper_room_observer import encode, observe
if __package__:
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_observer import NOW, market, rss


def backup(title="Bitcoin ETF update"):
    return rss("theblock", title=title).replace(b"theblock.com/", b"www.theblock.co/")


def partial(source):
    if source == "theblock":
        return backup()
    if source == "cointelegraph":
        return rss(source, published=NOW-timedelta(days=2))
    return rss(source)


class NewsHealthTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name)/"db.sqlite"
        self.log = Path(root.name)/"observer.jsonl"

    def poll(self, index, fetch=partial):
        record = observe(self.db, provider="bybit", market_fetch=lambda _:market(index),
                         news_fetch=fetch, clock=lambda:NOW+timedelta(minutes=index*5))
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(encode(record)+"\n")
        return record

    def report(self):
        return audit(self.db, poll_log=self.log, with_monitor=True)

    def test_healthy_primaries_skip_backup_and_partial_feed_triggers_it(self):
        calls = []
        def healthy(source):
            calls.append(source)
            return rss(source)
        self.poll(0, healthy)
        self.assertEqual(calls, ["coindesk", "cointelegraph"])
        result = self.poll(1, lambda source: partial(source) if source != "coindesk" else
                           rss(count=101))
        self.assertEqual(result["news_status"]["coindesk"]["status"], "PARTIAL")
        self.assertEqual(result["news_status"]["theblock"]["status"], "OK")
        self.assertTrue(result["snapshot"]["news"]["degraded"])
        self.assertEqual(self.report()["news_health"]["backup_observations"], 1)

    def test_repeat_revision_absence_and_return_do_not_backdate_news(self):
        self.poll(0)
        self.poll(1)
        report = self.report()
        self.assertEqual(report["news_health"]["latest_new"], 0)
        self.assertEqual(report["news_health"]["distinct_articles"], 2)
        self.assertEqual(report["poll_health"]["degraded_news_polls"], 2)
        self.assertEqual(report["news_health"]["sources"]["cointelegraph"]["ok"], 0)
        self.poll(2, rss)  # backup not needed for this poll
        self.poll(3, lambda source: backup("Ethereum hack") if source=="theblock" else partial(source))
        report = self.report()
        article = report["monitor"]["news"]["articles"][0]
        self.assertEqual(article["first_seen_utc"], NOW.isoformat())
        self.assertEqual(article["title_since_utc"], (NOW+timedelta(minutes=15)).isoformat())
        self.assertEqual(article["change"], "REVISED")
        self.assertEqual(article["assets"], ["ETH"])
        self.assertEqual(article["categories"], ["EXCHANGE_SECURITY"])
        self.assertEqual(report["news_health"]["title_revisions"], 1)
        self.assertEqual(report["news_health"]["latest_revised"], 1)
        self.assertEqual(report["news_health"]["distinct_articles"], 3)

    def test_retry_does_not_rewrite_missing_headlines_or_count_a_new_observation(self):
        self.poll(0, rss)
        self.assertFalse(self.poll(0)["inserted"])
        report = self.report()
        self.assertEqual(report["poll_health"]["latest_news_status"]["theblock"], "OK")
        self.assertEqual(report["news_health"]["backup_observations"], 0)
        self.assertEqual(report["news_health"]["distinct_articles"], 2)
        self.assertNotIn("theblock", report["monitor"]["news"]["sources"])

    def test_invalid_and_unavailable_feeds_do_not_block_paper_replay(self):
        def unavailable(source):
            if source == "theblock":
                return b'<!DOCTYPE rss><rss/>'
            raise OSError("do not echo")
        self.poll(0)
        result = self.poll(1, unavailable)
        self.assertEqual(result["news_status"]["theblock"]["status"], "INVALID")
        self.assertEqual(result["snapshot"]["latest"]["execution"]["status"], "FILLED")
        report = self.report()
        self.assertEqual(report["news_health"]["observations_without_articles"], 1)
        self.assertEqual(report["monitor"]["news"]["articles"], [])
        self.assertFalse(report["news_health"]["used_for_decisions"])

    def test_accept_historical_two_source_degradation_and_reject_unknown_sources(self):
        news = collect_news(fetch=partial, clock=lambda:NOW)
        news["sources"].pop("theblock")
        news["articles"].pop()
        news["categories"] = {"ETF": 1}
        history = NewsHistory()
        history.append(news, NOW, NOW)
        self.assertEqual(history.report()["backup_observations"], 0)
        invalid = {"status": "OK", "stale": 0, "invalid": 0}
        for extra in ({"unknown": invalid}, {"coindesk": {**invalid, "invalid": True}},
                      {"cointelegraph": invalid, "theblock": invalid}):
            with self.assertRaises(ValueError):
                source_states({**news["sources"], **extra})

    def test_reject_backdated_observations_expired_or_forged_articles(self):
        news = collect_news(fetch=rss, clock=lambda:NOW)
        for changes in ({"observed_at_utc": (NOW-timedelta(minutes=1)).isoformat(),
                         "published_claim_utc": (NOW-timedelta(minutes=2)).isoformat()},
                        {"published_claim_utc": (NOW-timedelta(days=2)).isoformat()},
                        {"observed_at_utc": NOW.replace(tzinfo=None).isoformat()},
                        {"published_claim_utc": (NOW+timedelta(seconds=1)).isoformat()},
                        {"assets": ["ETH"]}, {"source": "unknown"}, {"article_id": "x"}):
            changed = deepcopy(news)
            changed["articles"][0].update(changes)
            with self.assertRaises(ValueError):
                NewsHistory().append(changed, NOW, NOW)

    def test_reject_corrupt_evidence_even_if_content_checksum_is_updated(self):
        row = self.poll(0)["snapshot"]
        for changes in ({"degraded": False}, {"categories": {}}, {"headline_only": False},
                        {"articles": row["news"]["articles"]*2}, {"articles": [], "categories": {}}):
            payload = encode({**row, "news": {**row["news"], **changes}})
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("UPDATE observations SET value=?, digest=?",
                           (payload, sha256(payload.encode()).hexdigest()))
            with self.assertRaises(ValueError):
                audit(self.db)

    def test_backup_does_not_follow_offsite_or_non_https_article_links(self):
        for host in (b'http://theblock.co', b'https://theblock.co.invalid', b'https://www.theblock.co:8888'):
            raw = backup().replace(b'https://www.theblock.co', host)
            self.assertEqual(parse_rss("theblock", raw, NOW)["status"], "INVALID")
