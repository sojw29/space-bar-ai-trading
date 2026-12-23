from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agents.news_taxonomy_v128 import classify_article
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

    def runs(self):
        return self.report()["news_health"]["coverage"]["source_runs"]

    def test_repeat_reuses_only_exact_source_article_and_title_in_one_replay(self):
        self.poll(0,rss)
        self.poll(1,rss)
        self.poll(2,lambda name:rss(name,title="Ethereum hack") if name=="coindesk" else rss(name))
        self.poll(3,lambda name:rss(name).replace(b"/article?",b"/new?")
                  if name=="cointelegraph" else rss(name))
        # Two initial articles, one revision, its reversal and one new URL.
        with patch("agents.paper_room_news_health.classify_article",wraps=classify_article) as classify:
            report = self.report()
            self.assertEqual(classify.call_count,5)
            self.assertEqual(self.report(),report)
            self.assertEqual(classify.call_count,10)
        self.assertEqual(report["news_health"]["title_revisions"],2)
        self.assertEqual(report["news_health"]["distinct_articles"],3)
        self.assertEqual(report["news_health"]["latest_new"],1)
        self.assertEqual(report["news_health"]["latest_revised"],1)
        self.assertNotIn("_labels",encode(report))

    def test_absent_articles_drop_out_of_label_cache_but_keep_original_first_sighting(self):
        self.poll(0,rss)
        self.poll(1,lambda _:b"bad")
        self.poll(2,rss)
        with patch("agents.paper_room_news_health.classify_article",wraps=classify_article) as classify:
            report = self.report()
            self.assertEqual(classify.call_count,4)
        for article in report["monitor"]["news"]["articles"]:
            self.assertEqual(article["first_seen_utc"],NOW.isoformat())
            self.assertEqual(article["change"],"REPEATED")
        self.assertEqual(report["news_health"]["coverage"]["source_runs"]["coindesk"]["observations"],1)

    def test_reused_labels_still_verify_each_receipt_and_do_not_alias_the_input(self):
        history = NewsHistory()
        first = self.poll(0,rss)["snapshot"]["news"]
        second = self.poll(1,rss)["snapshot"]["news"]
        later = NOW+timedelta(minutes=5)
        history.append(first,NOW,NOW)
        first["articles"][0]["categories"][:] = ["OTHER_UNCLASSIFIED"]
        first["articles"][0]["assets"][:] = ["ETH"]
        with patch("agents.paper_room_news_health.classify_article",side_effect=AssertionError("repeat")):
            for changes,reason in [
                    ({"assets":["ETH"]},"LABEL"),
                    ({"categories":["OTHER_UNCLASSIFIED"]},"LABEL"),
                    ({"observed_at_utc":NOW.isoformat()},"TIME"),
                    ({"published_claim_utc":(later+timedelta(seconds=1)).isoformat()},"TIME")]:
                forged = deepcopy(second)
                forged["articles"][0].update(changes)
                with self.assertRaisesRegex(ValueError,"INVALID_NEWS_"+reason):
                    history.append(forged,later,later)
            history.append(second,later,later)
        self.assertEqual(history.report()["latest_revised"],0)
        self.assertEqual(history.report()["coverage"]["source_runs"]["coindesk"]["observations"],2)

    def test_rejected_revision_cannot_change_history_or_seed_the_next_validation(self):
        history = NewsHistory()
        first = self.poll(0,rss)["snapshot"]["news"]
        second = self.poll(1,lambda name:rss(name,title="Ethereum hack")
                           if name=="coindesk" else rss(name))["snapshot"]["news"]
        later = NOW+timedelta(minutes=5)
        history.append(first,NOW,NOW)
        before = deepcopy((history.report(),history.latest,history.comparison_sample()))
        for corrupt in ("counts","source","coverage","duplicate"):
            bad = deepcopy(second)
            if corrupt=="counts":
                bad["categories"]["ETF"] = True
            elif corrupt=="source":
                bad["articles"][1]["source"] = "coindesk"
            elif corrupt=="coverage":
                bad["sources"]["cointelegraph"]["stale"] = 100
            else:
                bad["articles"].append(bad["articles"][0])
            with self.assertRaises(ValueError):
                history.append(bad,later,later)
            self.assertEqual((history.report(),history.latest,history.comparison_sample()),before)
        with patch("agents.paper_room_news_health.classify_article",wraps=classify_article) as classify:
            history.append(second,later,later)
            classify.assert_called_once()
        self.assertEqual(history.report()["latest_revised"],1)
        self.assertEqual(history.latest[0]["title_since_utc"],later.isoformat())

    def test_same_list_ignores_order_and_claim_edits_and_tracks_actual_elapsed_time(self):
        def feed(source, flip=False):
            raw = rss(source, published=NOW+timedelta(seconds=45 if flip else 0))
            other = rss(source,title="Second",published=NOW+timedelta(seconds=45 if flip else 0))
            other = other.replace(b"/article?",b"/other?")
            if flip:
                raw,other = other,raw
            return raw.split(b"</channel>")[0]+other.split(b"<channel>")[1]
        self.poll(0,feed)
        first = self.runs()
        self.assertEqual(first["coindesk"],dict(articles=2,observations=1,
                         start_utc=NOW.isoformat(),elapsed_seconds=0,claim_changes=0,
                         newest_claim_age_seconds=0))
        self.poll(1,lambda name:feed(name,True))
        self.poll(2,lambda name:feed(name,True))
        runs = self.runs()
        self.assertEqual(runs["coindesk"],dict(first["coindesk"],observations=3,
                         elapsed_seconds=600,claim_changes=1,newest_claim_age_seconds=555))
        self.assertEqual(runs["cointelegraph"],runs["coindesk"])
        self.assertNotIn("Bitcoin",encode(runs))
        self.assertNotIn("article_id",encode(runs))
        self.poll(3,rss)
        self.assertEqual(self.runs()["coindesk"]["observations"],1)

    def test_one_url_replaced_and_irregular_receipts(self):
        self.poll(0,rss)
        later = NOW+timedelta(minutes=5,seconds=7)
        event = observe(self.db,provider="bybit",market_fetch=lambda _:market(1),
                        news_fetch=lambda name:rss(name).replace(b"/article?",b"/another?")
                        if name=="coindesk" else rss(name),clock=lambda:later)
        with self.log.open("a",encoding="utf-8") as stream:
            stream.write(encode(event)+"\n")
        runs = self.runs()
        self.assertEqual(runs["coindesk"]["observations"],1)
        self.assertEqual(runs["cointelegraph"]["elapsed_seconds"],307)
        self.assertEqual(runs["coindesk"]["newest_claim_age_seconds"],307)

    def test_changed_title_gap_partial_and_skipped_backup_restart_independently(self):
        self.poll(0)
        self.poll(1, lambda name: backup("New title") if name=="theblock" else partial(name))
        runs = self.runs()
        self.assertEqual(set(runs),{"coindesk","theblock"})
        self.assertEqual(runs["coindesk"]["observations"],2)
        self.assertEqual(runs["theblock"]["observations"],1)
        self.poll(2,rss)
        self.assertNotIn("theblock",self.runs())
        self.poll(3,lambda name:backup("New title") if name=="theblock" else
                  (rss(count=101) if name=="coindesk" else rss(name)))
        runs = self.runs()
        self.assertNotIn("coindesk",runs)
        self.assertEqual(runs["cointelegraph"]["observations"],2)
        self.assertEqual(runs["theblock"]["observations"],1)
        self.poll(4,rss)
        self.assertEqual(self.runs()["coindesk"]["observations"],1)
        self.poll(6,rss)
        self.assertEqual(self.runs()["cointelegraph"]["observations"],1)
        self.poll(7,lambda _:b"bad")
        self.assertEqual(self.runs(),{})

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

    def test_first_btc_mention_waits_for_a_full_future_bar_and_groups_same_poll(self):
        self.poll(0,rss)
        def study():
            return self.report()["monitor"]["news"]["btc_windows"]
        start=study()
        self.assertEqual(start["distinct_urls"],2)
        self.assertFalse(start["used_for_decisions"])
        self.assertFalse(start["causal_effect_verified"])
        self.assertEqual(len(start["groups"]),1)
        group=start["groups"][0]
        self.assertEqual(group["articles"],2)
        self.assertEqual(group["start_ms"],int(NOW.timestamp()//300+1)*300000)
        self.poll(1,rss)
        self.assertEqual(study(),start)
        self.poll(2,rss)
        moves=study()["groups"][0]["moves"]
        self.assertEqual([m["status"] for m in moves],["OBSERVED","PENDING","PENDING"])
        self.assertAlmostEqual(moves[0]["move_pct"],100*(100.1/100.09-1))
        for index in range(3,14):
            self.poll(index,rss)
        final=study()["groups"][0]["moves"]
        self.assertEqual(final[0],moves[0])
        self.assertEqual([m["minutes"] for m in final],[5,15,60])
        for move,close in zip(final,[100.1,100.3,101.2]):
            self.assertAlmostEqual(move["move_pct"],100*(close/100.09-1))

    def test_revision_can_introduce_btc_without_backdating_or_recounting(self):
        self.poll(0,lambda source:rss(source,title="Ethereum ETF"))
        self.assertEqual(self.report()["monitor"]["news"]["btc_windows"]["groups"],[])
        self.poll(1,lambda source:rss(source,title="Bitcoin ETF",published=NOW-timedelta(hours=8)))
        self.poll(2,lambda source:rss(source,title="BTC climbs"))
        data=self.report()["monitor"]["news"]["btc_windows"]
        self.assertEqual(data["distinct_urls"],2)
        self.assertEqual(len(data["groups"]),1)
        group=data["groups"][0]
        self.assertEqual(group["observed_utc"],(NOW+timedelta(minutes=5)).isoformat())
        self.assertEqual(group["sample_title"],"Bitcoin ETF")
        self.assertTrue(all(m["status"]=="PENDING" for m in group["moves"]))

    def test_backfilled_prices_never_complete_a_headline_window(self):
        self.poll(0,rss)
        self.poll(1,rss)
        self.poll(2,rss)
        self.poll(4,rss)
        moves=self.report()["monitor"]["news"]["btc_windows"]["groups"][0]["moves"]
        self.assertEqual([m["status"] for m in moves],["OBSERVED","GAP","GAP"])
        self.assertEqual([m["move_pct"] for m in moves[1:]],[None,None])

    def test_intervening_gap_excludes_all_horizons_even_when_open_is_observed(self):
        self.poll(0,rss)
        self.poll(2,rss)
        moves=self.report()["monitor"]["news"]["btc_windows"]["groups"][0]["moves"]
        self.assertTrue(all(m["status"]=="GAP" and m["move_pct"] is None for m in moves))

    def test_monitor_shows_three_most_recent_groups_and_preserves_book(self):
        first=self.poll(0,rss)
        for i in range(1,5):
            self.poll(i,lambda source:rss(source).replace(b"/article?",f"/article{i}?".encode()))
        result=self.report()
        data=result["monitor"]["news"]["btc_windows"]
        self.assertEqual(data["distinct_urls"],10)
        self.assertEqual([g["observed_utc"] for g in data["groups"]],
                         [(NOW+timedelta(minutes=i*5)).isoformat() for i in (4,3,2)])
        self.assertEqual(result["summary"],audit(self.db)["summary"])
        self.assertNotIn("btc_windows",first["snapshot"]["news"])

    def test_count_sole_backup_and_partial_sources_separately_from_articles(self):
        def sole(source):
            if source=="theblock":
                return backup()
            if source=="coindesk":
                return rss(source,count=101)
            raise TimeoutError()
        self.poll(0,rss)
        self.poll(1,partial)
        self.poll(2,sole)
        r=self.report()
        c=r["news_health"]["coverage"]
        self.assertEqual(c["latest_healthy_sources"],["theblock"])
        self.assertEqual(c["backup_only"],1)
        self.assertEqual(c["multiple_healthy"],2)
        self.assertEqual(c["one_healthy"],1)
        self.assertEqual(c["without_healthy"],0)
        self.assertEqual(r["news_health"]["backup_observations"],2)
        self.assertEqual(r["news_health"]["latest_articles"],2)
        self.assertEqual(r["poll_health"]["news_covered_bars"],3)

    def test_publication_claim_alone_cannot_refresh_a_repeated_headline(self):
        self.poll(0,lambda source:rss(source,published=NOW-timedelta(hours=1)))
        self.poll(1,lambda source:rss(source,published=NOW+timedelta(minutes=3)))
        summary=self.report()["news_health"]
        self.assertEqual(summary["latest_new"],0)
        self.assertEqual(summary["coverage"]["last_new_or_revised_utc"],NOW.isoformat())
        self.assertEqual(summary["coverage"]["latest_publication_claim_utc"],
                         (NOW+timedelta(minutes=3)).isoformat())
        self.poll(2,lambda source:rss(source,title="Bitcoin ETF changes"))
        self.assertEqual(self.report()["news_health"]["coverage"]["last_new_or_revised_utc"],
                         (NOW+timedelta(minutes=10)).isoformat())

    def test_no_healthy_source_can_still_have_usable_items(self):
        def degraded(source):
            if source=="coindesk":
                return rss(source,count=101)
            raise OSError()
        self.poll(0,degraded)
        r=self.report()
        self.assertEqual(r["news_health"]["coverage"]["without_healthy"],1)
        self.assertEqual(r["news_health"]["observations_without_articles"],0)
        self.assertEqual(r["poll_health"]["news_covered_bars"],0)
        self.poll(1,lambda source:b"not xml")
        c=self.report()["news_health"]["coverage"]
        self.assertEqual(c["last_new_or_revised_utc"],NOW.isoformat())
        self.assertIsNone(c["latest_publication_claim_utc"])
        self.assertEqual(c["without_healthy"],2)

    def test_market_retry_cannot_replace_snapshot_source_counts_or_freshness(self):
        self.poll(0,lambda source:b"not xml")
        before=self.report()["news_health"]["coverage"]
        self.assertIsNone(before["last_new_or_revised_utc"])
        self.assertFalse(self.poll(0,rss)["inserted"])
        after=self.report()
        self.assertEqual(after["news_health"]["coverage"],before)
        self.assertEqual(after["poll_health"]["latest_news_status"]["coindesk"],"OK")
