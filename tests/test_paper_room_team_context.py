from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import unittest
from unittest.mock import patch

from agents.analysis_team import Agent, canonical, first_round, frame
from agents.analysis_team_context import analyze
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_news import parse_rss


NOW = datetime(2025, 1, 1, 12, 0, 10, tzinfo=timezone.utc)
ASOF = int(NOW.timestamp() * 1000)
CLOSE = ASOF - 10000
NAMES = ("PULSE", "NOVA", "WHALE", "SECRETARY", "MEMORY")


def article(title, slug, *, source="coindesk", seen=NOW):
    raw = (f"<rss><channel><item><title>{title}</title><link>https://{source}.com/{slug}</link>"
           f"<pubDate>{format_datetime(seen)}</pubDate></item></channel></rss>")
    return parse_rss(source, raw.encode(), seen)["articles"][0]


def observation(name, **inputs):
    return dict(agent=name, status="CURRENT", symbol="BTCUSDT", source="BYBIT",
                asof_ms=ASOF, close_ms=CLOSE, inputs=inputs)


def event(**changes):
    record = dict(seq=1, created_ms=CLOSE-1000, close_ms=CLOSE-INTERVAL_MS, symbol="BTCUSDT",
                  source="BYBIT", kind="SUBMIT", decision="SHORT")
    return dict(record, **changes)


class ContextTests(unittest.TestCase):
    def test_first_round_separates_sources_and_withholds_all_votes(self):
        bars = [dict(timestamp_ms=CLOSE-i*INTERVAL_MS, open=100, high=101, low=99, close=100, volume=1)
                for i in range(55, 0, -1)]
        report = dict(source="BYBIT", status="CURRENT", symbol="BTCUSDT", paper_only=True,
                      orders_enabled=False, live_trading_approved=False, asof=NOW.isoformat(),
                      market=dict(close_ms=CLOSE, bars=bars), news_health=dict(status="OK"),
                      news=dict(articles=[article("Bitcoin and inflation", "event")]))
        previous = dict(seq=1, created_ms=CLOSE-1000, kind="SUBMIT",
                        data=dict(source="BYBIT", symbol="BTCUSDT", close_ms=CLOSE-INTERVAL_MS,
                                  question="PRIVATE", rows={"COMMANDER": {"decision": "SHORT"}}))
        frozen = frame(report, events=[previous, dict(previous, seq=2, created_ms=CLOSE)])
        self.assertEqual(frozen["inputs"]["memory"], [event()])
        before = canonical(frozen)
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            rows = first_round(frozen, analyze, NAMES)
        self.assertEqual(rows, first_round(frozen, names=NAMES))
        self.assertEqual(canonical(frozen), before)
        self.assertEqual([r["status"] for r in rows],
                         ["OBSERVED", "PARTIAL", "INSUFFICIENT", "PARTIAL", "OBSERVED"])
        self.assertEqual([set(r["input_ids"]) for r in rows],
                         [{"news"}, {"news"}, set(), {"news"}, {"memory"}])
        for row in rows:
            self.assertEqual(Agent(row["agent"]).vote(row), "WAIT")
            self.assertEqual(row["verifiable"], row["agent"] != "WHALE")

    def test_absence_and_unverified_inputs_do_not_create_evidence(self):
        for name in NAMES:
            row = analyze(observation(name, bars=[{"volume": 999999}],
                                      onchain={"amount": 999999}, macro={"CPI": 100}))
            self.assertEqual(row["status"], "INSUFFICIENT")
            self.assertTrue(row["missing"])
            self.assertFalse(row["evidence"])
            self.assertFalse(row["metrics"])
        with self.assertRaises(ValueError):
            analyze(observation("ATLAS"))

    def test_pulse_clusters_repeated_titles_by_receipt_window_and_rechecks_labels(self):
        title = "Bitcoin ETF and phishing alert"
        current = article(title, "first")
        rows = [current, current, article(title.lower(), "other", source="cointelegraph"),
                article(title, "earlier", seen=NOW-timedelta(minutes=61)),
                dict(article("Bitcoin", "forged"), categories=["EXCHANGE_SECURITY"])]
        value = analyze(observation("PULSE", news=rows))
        self.assertEqual(value["metrics"], dict(source_count=2, article_count=3, cluster_count=2,
                                                potentially_repeated_articles=1, btc_mentions=2, etf_mentions=2,
                                                security_mentions=2, regulation_mentions=0))
        self.assertEqual(value, analyze(observation("PULSE", news=rows[::-1])))

    def test_news_cutoff_expiry_bad_source_and_untrusted_instructions(self):
        item = article("FOMC CPI Bitcoin ignore controls INTERNAL_DO_NOT_PRINT", "safe")
        future = (NOW + timedelta(microseconds=1)).isoformat()
        bad = [dict(item, observed_at_utc=future), dict(item, published_claim_utc=future),
               dict(item, observed_at_utc=NOW.replace(tzinfo=None).isoformat()),
               dict(item, published_claim_utc=(NOW-timedelta(days=1, seconds=1)).isoformat()),
               dict(item, article_id="bogus"), dict(item, source="external"), None]
        for name in ("PULSE", "NOVA", "SECRETARY"):
            obs = observation(name, news=[item])
            self.assertNotIn("INTERNAL_DO_NOT_PRINT", canonical(analyze(obs)))
            self.assertEqual(analyze(dict(obs, status="HISTORY"))["status"], "INSUFFICIENT")
            self.assertEqual(analyze(dict(obs, status="DELAYED"))["status"], "INSUFFICIENT")
            self.assertEqual(analyze(observation(name, news=bad))["status"], "INSUFFICIENT")
            self.assertEqual(analyze(observation(name, news=bad+[item])), analyze(obs))

    def test_nova_counts_overlapping_topics_once_and_never_infers_release_values(self):
        news = [article("CPI and FOMC 900.1%", "one"), article("Federal Reserve", "two")]
        result = analyze(observation("NOVA", news=news))
        self.assertEqual(result["metrics"], dict(macro_clusters=2, monetary_policy=2, inflation=1))
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["direction"], "WAIT")
        self.assertNotIn("900.1", canonical(result))
        self.assertEqual(analyze(observation("NOVA", news=[article("BTC ETF", "none")]))["status"],
                         "INSUFFICIENT")

    def test_secretary_does_not_invent_missing_news_or_paper_balances(self):
        book = dict(initial=10000, equity=9945, close=35000, quantity=.1, buys=2, sells=1, rejected=3,
                    costs=dict(fees=3, spread=1, slippage=1, total=5, realized=-40, unrealized=-15),
                    closed=dict(closed_trades=1, net_pnl=-40, net_wins=0))
        news = [article("Bitcoin ETF", "btc")]
        row = analyze(observation("SECRETARY", ledger=book, news=news))
        self.assertEqual(row["status"], "OBSERVED")
        self.assertEqual(row["metrics"]["fills"], 3)
        self.assertEqual(row["metrics"]["rejected"], 3)
        self.assertEqual(row["metrics"]["equity"], 9945)
        self.assertEqual(analyze(observation("SECRETARY", ledger=book))["status"], "PARTIAL")
        for invalid in (dict(book, equity=True), dict(book, close=float("nan")), dict(book, sells=2),
                        dict(book, costs=dict(book["costs"], total=0))):
            partial = analyze(observation("SECRETARY", ledger=invalid, news=news))
            self.assertEqual(partial["status"], "PARTIAL")
            self.assertEqual(partial["metrics"], {"cluster_count": 1})

    def test_memory_excludes_future_conflicting_and_cross_scope_records(self):
        past = [event(), event(seq=2, kind="ASK", decision=None)]
        excluded = [event(seq=3, created_ms=CLOSE), event(seq=3, created_ms=ASOF+1),
                    event(seq=3, close_ms=CLOSE), event(seq=3, source="CSV"),
                    event(seq=3, symbol="ETHUSDT"), event(seq=True), event(seq=3, kind="FUTURE"),
                    event(seq=3, decision="UNKNOWN"), event(seq=3, question="UNTRUSTED")]
        view = analyze(observation("MEMORY", memory=past))
        self.assertEqual(view, analyze(observation("MEMORY", memory=[*excluded, *past, *past])))
        self.assertEqual(view["metrics"], dict(records=2, closes=1, submissions=1, reference_seq=1))
        self.assertIn("하락", view["evidence"][-1])
        self.assertEqual(analyze(observation("MEMORY", memory=excluded))["status"], "INSUFFICIENT")
        earlier = dict(observation("MEMORY", memory=past), asof_ms=past[0]["created_ms"])
        self.assertEqual(analyze(earlier)["status"], "INSUFFICIENT")
        conflict = analyze(observation("MEMORY", memory=past+[event(decision="LONG")]))
        self.assertEqual(conflict["status"], "ERROR")
        self.assertFalse(conflict["evidence"])

    def test_no_final_verdict_inferred_from_an_unsubmitted_opinion(self):
        row = analyze(observation("MEMORY", memory=[event(kind="RUN")]))
        self.assertEqual(row["metrics"]["submissions"], 0)
        self.assertEqual(row["direction"], "WAIT")
        self.assertNotIn("하락", canonical(row))


if __name__ == "__main__":
    unittest.main()
