from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
from pathlib import Path
import subprocess
import sys
from threading import Lock
import unittest
from unittest.mock import patch

from agents.analysis_team import Agent, calculate, canonical, first_round, frame, identity
from agents.analysis_team_context import analyze
from agents import analysis_peer_frame as peer
from agents import analysis_research_news
from agents.analysis_app import Research
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.analysis_team_session import research, summary, verify_saved
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_news import parse_rss
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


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
    def test_cold_calculations_load_only_the_needed_analysts(self):
        # Inspect a fresh interpreter, not sys.modules already populated by
        # the test suite. This checks dependencies, not machine-specific speed.
        market = report(candles(55))
        full = frame(market)
        prices = frame(dict(market, observations={}))
        cases = [observation("WHALE"), observation("MEMORY", memory=[event()]),
                 observation("PULSE", news=[]), observation("SECRETARY"),
                 Agent("ATLAS").observe(prices), Agent("SHIELD").observe(prices),
                 observation("PULSE", news=[article("Bitcoin inflation", "sample")]),
                 Agent("AUDITOR").observe(full), Agent("SHIELD").observe(full)]
        probe = """
import json, sys
sys.path.insert(0, sys.argv[1])
from agents.analysis_team import calculate, canonical
tracked = {"analysis_news", "paper_room_news", "analysis_team_controls",
           "paper_room_checks", "analysis_desk_evidence"}
results = []
for obs in json.load(sys.stdin.buffer):
    result = calculate(obs)
    results.append([result, sorted(name for name in tracked if 'agents.' + name in sys.modules)])
sys.stdout.buffer.write(canonical(results).encode())
"""
        response = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", probe, str(Path(__file__).resolve().parents[1])],
            input=canonical(cases).encode(), stdout=subprocess.PIPE, env={}, close_fds=True, timeout=5, check=True)
        findings, loaded = zip(*json.loads(response.stdout))
        self.assertEqual(canonical(findings), canonical([calculate(obs) for obs in cases]))
        self.assertEqual(loaded[:4], ([],) * 4)
        self.assertEqual(loaded[4:6], (["analysis_team_controls"],) * 2)
        self.assertIn("analysis_news", loaded[6])
        self.assertNotIn("paper_room_checks", loaded[6])
        self.assertIn("paper_room_checks", loaded[7])
        self.assertNotIn("analysis_desk_evidence", loaded[7])
        self.assertIn("analysis_desk_evidence", loaded[8])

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


class ResearchNewsTests(unittest.TestCase):
    """Run the public collector and the private feed projection without transport."""

    def setUp(self):
        self.market = report([dict(row, timestamp_ms=CLOSE-(68-i)*INTERVAL_MS)
                              for i, row in enumerate(candles(68))])
        self.reader = Research.__new__(Research)
        self.reader.lock, self.reader.public = Lock(), True
        self.reader.news, self.reader.news_deadlines = None, {}
        self.reader.deferred, self.reader.failed = {}, set()

    def collect(self, sources, checked=NOW):
        def fetch(source):
            if source not in sources:
                raise OSError("offline")
            items = []
            for i, title in enumerate(sources[source]):
                offset = timedelta(minutes=i+1)
                if isinstance(title, tuple):
                    title, offset = title
                day = format_datetime(checked-offset)
                items.append(f"<item><title>{title}</title><link>https://{source}.com/{i}</link>"
                             f"<pubDate>{day}</pubDate></item>")
            return ("<rss><channel>" + "".join(items) + "</channel></rss>").encode()

        app = self.reader
        app.clock = lambda: checked
        with patch("agents.analysis_news.fetch_rss", fetch):
            app.news_check, app.news, app.news_seen = app.read_news()
        app.failed = {"news"} if app.news is None else set()
        self.show()

    def show(self):
        self.market["news"], self.market["news_health"] = self.reader.news_view(NOW)

    def opinion(self, agent="PULSE"):
        return peer.first_round(peer.frame(self.market), peer.calculate, names=[agent])[0]

    def day_data(self, compute=peer.calculate):
        frozen = peer.frame(self.market)
        return dict(frame=frozen, opinions=peer.first_round(frozen, compute), close_ms=CLOSE, source="BYBIT")

    def test_pulse_day_filters_claims_before_grouping_without_replacing_the_original(self):
        # 21:00:10 KST. The security mention was published the previous day,
        # although both articles were collected on the meeting date.
        self.collect({"cointelegraph": [("Bitcoin phishing PRIVATE_TEXT", timedelta(hours=22)),
                                       ("Bitcoin ETF today", timedelta(minutes=5))]})
        data = self.day_data()
        before = canonical(data)
        pulse = next(r for r in data["opinions"] if r["agent"] == "PULSE")
        self.assertEqual((pulse["metrics"]["security_mentions"], pulse["direction"]), (1, "WAIT"))
        today, = replies(data, "PULSE", "ASK", "오늘 가장 중요한 뉴스가 뭐야?")
        self.assertEqual((today["reference"], today["status"]), (pulse["opinion_id"], "PARTIAL"))
        for fact in ("2025-01-01 오늘", "21:00:10", "게시일 표기 기준 기사 1건", "보안 0건", "ETF 1건",
                     "cointelegraph 정상", "coindesk 수신 실패", "theblock 수신 실패", "중요도 순위"):
            self.assertIn(fact, today["answer"])
        self.assertNotIn("보안 1건", today["answer"])
        yesterday = answer(data, "PULSE", "어제 뉴스는 몇 건이야?")["answer"]
        for fact in ("2024-12-31 어제", "어제 21:00:10부터", "기사 1건", "보안 1건", "ETF 0건"):
            self.assertIn(fact, yesterday)
        for text in (today["answer"], yesterday):
            self.assertNotIn("PRIVATE_TEXT", text)
            self.assertNotIn("Bitcoin ETF today", text)
            self.assertTrue(text.endswith(pulse["opinion_id"]))
        self.assertIn("기사 2건", answer(data, "PULSE", "뉴스 근거는?")["answer"])
        self.assertEqual(canonical(data), before)

    def test_day_boundary_reposts_and_extra_topics_use_the_selected_date(self):
        midnight = timedelta(hours=21, seconds=10)
        self.collect({"coindesk": [f"Industry story {i}" for i in range(12)] +
                                  [("Phishing", midnight), ("Phishing", midnight+timedelta(seconds=1))],
                      "cointelegraph": [("Phishing", midnight)]})
        data = self.day_data()
        self.assertEqual(data["frame"]["inputs"]["rss"]["topic_count"], 3)
        today = answer(data, "PULSE", "오늘 보안 뉴스 몇 건이야?")["answer"]
        self.assertIn("기사 14건 · 중복 후보를 묶은 13건", today)
        self.assertIn("보안 1건", today)
        yesterday = answer(data, "PULSE", "어제 보안 기사")["answer"]
        self.assertIn("기사 1건 · 중복 후보를 묶은 1건", yesterday)
        self.assertIn("보안 1건", yesterday)
        for ask, expected in (("오늘 주요 뉴스 알려줘", today), ("오늘 뉴스 요약", today),
                              ("어제 뉴스 몇 건 있었어?", yesterday), ("어제 뉴스 정리해 주세요", yesterday)):
            with self.subTest(ask=ask):
                self.assertEqual(answer(data, "PULSE", ask)["answer"], expected)
        self.assertIn("하루만 지정", answer(data, "PULSE", "오늘과 어제 뉴스")["answer"])

    def test_pulse_asset_counts_filter_verified_titles_before_deduplication(self):
        midnight = timedelta(hours=21, seconds=10)
        self.collect({"coindesk": [("Ethereum ETF PRIVATE_TEXT", midnight),
                                   ("Ethereum ETF PRIVATE_TEXT", midnight+timedelta(seconds=1)),
                                   "Bitcoin phishing", "SOL hack", "ETH and Solana", "Ether rally"],
                      "cointelegraph": [("Ethereum ETF PRIVATE_TEXT", midnight)]})
        data = self.day_data()
        before = canonical(data)
        pulse = next(r for r in data["opinions"] if r["agent"] == "PULSE")
        self.assertEqual(pulse["metrics"]["btc_mentions"], 1)
        self.assertNotIn("eth_mentions", pulse["metrics"])
        for question, facts in (
            ("PULSE 오늘 ETH 뉴스 몇 건이야?", ("기사 4건", "ETH 언급 3건", "보안 0건", "ETF 1건")),
            ("오늘 ETH 뉴스 요약", ("기사 4건", "ETH 언급 3건")),
            ("어제 이더리움 관련 기사", ("2024-12-31 어제", "기사 1건", "ETH 언급 1건")),
            ("오늘 sol 뉴스", ("SOL 언급 1건", "SOL 단독 표기는 제외", "보안 0건", "ETF 0건")),
            ("PULSE 어제 솔라나 기사 언급은 몇 건이야?", ("SOL 언급 0건", "어제 21:00:10부터")),
            ("솔라나 RSS 언급", ("최근 24시간", "SOL 언급 1건")),
        ):
            with self.subTest(question=question):
                message, = replies(data, "PULSE", "ASK", question)
                self.assertEqual(message["reference"], pulse["opinion_id"])
                for fact in facts:
                    self.assertIn(fact, message["answer"])
                self.assertNotRegex(message["answer"], "BTC 언급|PRIVATE_TEXT|Bitcoin phishing")
        self.assertEqual(canonical(data), before)

    def test_no_btc_substitution_for_unavailable_ambiguous_or_mixed_news(self):
        self.collect({"coindesk": ["Bitcoin ETF"]}, NOW-timedelta(minutes=5))
        message = answer(self.day_data(), "PULSE", "오늘 ETH 뉴스 몇 건?")["answer"]
        self.assertIn("RSS 수신 지연", message)
        self.assertNotIn("ETH 언급 0건", message)
        self.collect({"coindesk": ["Bitcoin ETF", "ETH phishing"]})
        data = self.day_data()
        for question in ("오늘 XRP 뉴스", "오늘 리플 뉴스", "ETH와 SOL 뉴스 몇 건?", "비트코인 이더리움 기사",
                         "오늘 WETH 기사", "오늘 ETHBTC 뉴스", "SOLUSDT 뉴스", "DOGE와 ETH 관련 뉴스",
                         "오늘 ETH 제외 뉴스"):
            with self.subTest(question=question):
                message = answer(data, "PULSE", question)["answer"]
                self.assertIn("한 종목씩", message)
                self.assertNotRegex(message, r"\d+건|BTC 언급")
        self.market["news"]["articles"][0]["assets"] = ["SOL"]
        message = answer(self.day_data(), "PULSE", "오늘 SOL 뉴스")["answer"]
        self.assertIn("집계를 보류", message)
        self.assertNotRegex(message, r"\d+건|BTC 언급")

    def test_empty_date_is_distinct_from_an_unavailable_or_expired_receipt(self):
        self.collect({"coindesk": ["Bitcoin phishing"]}, NOW-timedelta(minutes=5))
        earlier = self.day_data()
        self.collect({"coindesk": [("Bitcoin phishing", timedelta(hours=22))]})
        first = self.day_data()
        empty = answer(first, "PULSE", "오늘 뉴스")["answer"]
        self.assertIn("기사 0건", empty)
        self.assertNotIn("보안 1건", empty)
        delayed = answer(earlier, "PULSE", "오늘 뉴스")["answer"]
        self.assertIn("RSS 수신 지연", delayed)
        self.assertNotIn("기사 0건", delayed)
        self.assertNotIn("보안 1건", delayed)
        self.assertEqual(answer(first, "PULSE", "오늘 뉴스")["answer"], empty)
        self.market["news_health"] = {"status": "OK"}
        self.assertIn("집계를 보류", answer(self.day_data(), "PULSE", "오늘 뉴스")["answer"])

    def test_day_counts_require_original_receipts_and_never_retry_failed_analysts(self):
        self.collect({"coindesk": ["Bitcoin ETF"]})
        data = self.day_data()
        pulse = next(r for r in data["opinions"] if r["agent"] == "PULSE")
        pulse["metrics"]["btc_mentions"] += 1
        pulse["opinion_id"] = identity({k: v for k, v in pulse.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "PULSE", "오늘 뉴스")
        self.market["news"]["articles"][0]["observed_at_utc"] = (NOW+timedelta(seconds=1)).isoformat()
        invalid = answer(self.day_data(), "PULSE", "오늘 뉴스")["answer"]
        self.assertIn("집계를 보류", invalid)
        self.assertNotIn("ETF 1건", invalid)
        self.collect({"coindesk": ["Bitcoin ETF"]})

        def failed(obs):
            if obs["agent"] == "PULSE":
                raise ValueError()
            return peer.calculate(obs)

        data = self.day_data(failed)
        with patch.object(peer, "calculate", side_effect=AssertionError("no retry")):
            error = answer(data, "PULSE", "오늘 뉴스")["answer"]
        self.assertIn("계산 실패", error)
        self.assertNotIn("ETF 1건", error)

    def test_partial_topic_beyond_first_twelve_replays_without_external_text(self):
        titles = [f"Industry development {i}" for i in range(12)]
        self.collect({"coindesk": titles + ["Bitcoin phishing alert and inflation PRIVATE_TEXT"]})
        self.market["news"]["topic_articles"][0]["risk_mentions"] = {"PRIVATE_TEXT": "unsafe"}
        body = dict(action="research", source="BYBIT", close_ms=CLOSE, agent="ALL")
        with patch("agents.analysis_team_session.first_round",
                   lambda frozen, compute=peer.calculate, names=None: peer.first_round(frozen, compute, names)):
            data = research(dict(body, purpose="EMERGENCY"), self.market, [])
            events = [dict(seq=1, created_ms=ASOF, kind="RESEARCH", data=data)]
            reviewed = research(dict(body, action="review"), self.market, events)
        events.append(dict(seq=2, created_ms=ASOF, kind="REVIEW", data=reviewed))
        projected = summary(events)
        self.assertTrue(projected["review"])
        self.assertNotIn("PRIVATE_TEXT", canonical(projected))
        rows = {row["agent"]: row for row in data["opinions"]}
        debate = projected["review"]
        pair = [t for t in debate["exchanges"] if t["reference"] == rows["PULSE"]["opinion_id"]]
        self.assertEqual([(t["speaker"], t["target"]) for t in pair], [("DEVIL", "PULSE"), ("PULSE", "DEVIL")])
        self.assertIn("13건", pair[0]["text"])
        self.assertIn("cointelegraph, theblock", pair[1]["text"])
        self.assertIn("보안 언급 1건", pair[1]["text"])
        turns = scene(events, projected)["entries"][-1]["turns"]
        self.assertEqual(turns, [{k: t[k] for k in ("speaker", "target", "reference")}
                                 for t in debate["exchanges"]])
        self.assertEqual(debate["votes"]["PULSE"], "WAIT")
        roles = ("PULSE", "NOVA", "SECRETARY")
        self.assertEqual({n for n, row in rows.items() if "rss" in row["input_ids"]}, set(roles))
        for name in roles:
            self.assertEqual((rows[name]["status"], rows[name]["direction"]), ("PARTIAL", "WAIT"))
            self.assertIn("RSS 일부 수신 · cointelegraph, theblock", rows[name]["missing"])
        metrics = rows["PULSE"]["metrics"]
        self.assertEqual((metrics["article_count"], metrics["btc_mentions"], metrics["security_mentions"]),
                         (13, 1, 1))
        self.assertEqual((metrics["rss_general"], metrics["rss_topics"], metrics["rss_accepted"]), (12, 1, 13))
        self.assertEqual(rows["NOVA"]["metrics"]["inflation"], 1)
        self.assertEqual(rows["SECRETARY"]["metrics"]["cluster_count"], 13)
        gap = replies(data, "PULSE", "GAPS", "누락 자료는?")[0]["answer"]
        self.assertIn("cointelegraph, theblock", gap)
        self.assertNotIn("PRIVATE_TEXT", gap)
        self.market["news"]["topic_articles"][0]["assets"].clear()
        self.assertEqual(verify_saved(data, roles), {role: "MATCH" for role in roles})

    def test_both_filter_caps_and_collector_counts_are_distinct(self):
        self.collect({"coindesk": [f"Industry {i}" for i in range(12)] +
                                  [f"Bitcoin {i}" for i in range(13)] +
                                  [f"Phishing {i}" for i in range(13)],
                      "cointelegraph": ["Industry 0"]})
        row = self.opinion()
        self.assertEqual(row["status"], "OBSERVED")
        metrics = row["metrics"]
        self.assertEqual((metrics["rss_status"], metrics["rss_accepted"], metrics["rss_topics"]),
                         ("OK", 39, 24))
        self.assertEqual((metrics["article_count"], metrics["cluster_count"]), (36, 35))
        self.assertEqual((metrics["btc_mentions"], metrics["security_mentions"]), (12, 12))

    def test_expired_titles_do_not_disqualify_remaining_titles_or_restore_an_old_feed(self):
        # The second title arrives just within 24 hours and expires before the meeting.
        checked = NOW-timedelta(seconds=90)
        self.collect({"coindesk": ["Bitcoin", ("Phishing", timedelta(hours=24))]}, checked)
        metrics = self.opinion()["metrics"]
        self.assertEqual((metrics["rss_accepted"], metrics["article_count"], metrics["security_mentions"]),
                         (2, 1, 0))
        self.collect({"coindesk": [("Bitcoin", timedelta(hours=24))]}, checked)
        self.assertEqual(self.opinion()["status"], "INSUFFICIENT")
        self.assertIn("RSS 유효 기사 없음", self.opinion()["missing"][0])

    def test_cached_or_delayed_and_failed_reports_never_restore_titles(self):
        self.collect({"coindesk": ["Bitcoin inflation"]})
        for failed, reason in ((False, "RSS 수신 지연"), (True, "RSS 수신 실패")):
            self.reader.deferred = {} if failed else {"news": True}
            self.reader.failed = {"news"} if failed else set()
            self.show()
            self.assertTrue(self.market["news"]["articles"])
            self.assertFalse(peer.frame(self.market)["inputs"]["news"])
            row = self.opinion()
            self.assertFalse(row["metrics"] or row["evidence"])
            self.assertIn(reason, row["missing"][0])
            self.assertEqual(self.opinion("SECRETARY")["status"], "PARTIAL")

    def test_unchecked_states_are_distinct_without_invented_times_or_counts(self):
        app = self.reader
        app.news_check, app.observers, app.pending = None, {}, set()
        ids = set()
        for status, reason in (("PENDING", "RSS 수신 대기"), ("DELAYED", "RSS 수신 지연"),
                               ("UNAVAILABLE", "RSS 수신 실패")):
            with self.subTest(status=status):
                app.deferred = {"news": True} if status == "DELAYED" else {}
                if status == "UNAVAILABLE":
                    self.collect({"coindesk": ["Bitcoin inflation"]})
                    with self.assertLogs(level="WARNING"), patch.object(app, "read_news", side_effect=ValueError):
                        app.update("news")
                    self.assertIsNone(app.news_check)
                    self.assertTrue(app.news["articles"])  # Last successful collection still cached.
                self.show()
                self.assertEqual(self.market["news_health"], {"status": status})
                frozen = peer.frame(self.market)
                obs = peer.ResearchAgent("PULSE").observe(frozen)
                self.assertTrue(analysis_research_news.valid(obs))
                self.assertEqual(obs["inputs"]["news"], [])
                self.assertEqual(obs["inputs"]["rss"], dict(status=status, checked_ms=None,
                                 sources={}, accepted={}, general_count=None, topic_count=None))
                pulse = peer.calculate(obs)
                self.assertEqual(pulse["status"], "INSUFFICIENT")
                self.assertIn(reason, pulse["missing"][0])
                self.assertFalse(pulse["metrics"] or pulse["evidence"])
                secretary = self.opinion("SECRETARY")
                ids.add(secretary["input_ids"]["rss"])
                self.assertEqual(secretary["status"], "PARTIAL")
                self.assertIn("equity", secretary["metrics"])
                self.assertEqual({k: v for k, v in secretary["metrics"].items() if k.startswith("rss_")},
                                 {"rss_status": status})
        self.assertEqual(len(ids), 3)

    def test_unchecked_status_never_accepts_a_title_counter_or_fake_receipt(self):
        self.market["news_health"] = {"status": "PENDING"}
        obs = peer.ResearchAgent("PULSE").observe(peer.frame(self.market))
        for changes in (dict(status="OK"), dict(checked_ms=ASOF), dict(general_count=0),
                        dict(accepted={"coindesk": 0}), dict(sources={"coindesk": "UNAVAILABLE"})):
            altered = deepcopy(obs)
            altered["inputs"]["rss"].update(changes)
            self.assertFalse(analysis_research_news.valid(altered))
        obs["inputs"]["news"] = [article("Bitcoin", "not-received")]
        self.assertFalse(analysis_research_news.valid(obs))
        self.assertIn("RSS 자료 검증 실패", peer.calculate(obs)["missing"][0])

    def test_five_minute_cutoff_blocks_news_even_if_cached(self):
        self.collect({"coindesk": ["Bitcoin"]}, NOW-timedelta(minutes=5))
        self.assertIn("RSS 수신 지연", self.opinion()["missing"][0])
        debate = review(peer.first_round(peer.frame(self.market), peer.calculate))
        self.assertFalse(any("PULSE" in (t["speaker"], t["target"]) for t in debate["exchanges"]))

    def test_invalid_evidence_rejected_in_frame_and_again_by_independent_worker(self):
        self.collect({"coindesk": ["Bitcoin"], "cointelegraph": ["Industry"]})
        original = deepcopy(self.market)
        for field, bad in (("source", "evil"), ("assets", ["ETH"]), ("categories", ["INFLATION"]),
                           ("observed_at_utc", (NOW+timedelta(seconds=1)).isoformat()),
                           ("article_id", "invalid")):
            self.market = deepcopy(original)
            self.market["news"]["articles"][0][field] = bad
            frozen = peer.frame(self.market)
            self.assertEqual(frozen["inputs"]["rss"]["status"], "INVALID")
            self.assertFalse(frozen["inputs"]["news"])
            self.assertIn("RSS 자료 검증 실패", self.opinion()["missing"][0])
        obs = peer.ResearchAgent("PULSE").observe(peer.frame(original))
        obs["inputs"]["rss"]["accepted"]["coindesk"] = True
        self.assertEqual(peer.calculate(obs)["status"], "INSUFFICIENT")
        self.assertFalse(peer.calculate(obs)["metrics"])

    def test_source_budget_includes_accepted_stale_and_invalid_before_projection(self):
        self.collect({"coindesk": ["Bitcoin"], "cointelegraph": ["Industry"]})
        source = self.market["news"]["sources"]["coindesk"]
        self.assertEqual(self.market["news_health"]["accepted"]["coindesk"], 1)
        source["stale"] = 99
        self.assertEqual(self.opinion()["status"], "OBSERVED")
        source["stale"] = 100
        rejected = self.opinion()
        self.assertEqual(rejected["status"], "INSUFFICIENT")
        self.assertFalse(rejected["metrics"] or rejected["evidence"])
        self.assertIn("RSS 자료 검증 실패", rejected["missing"][0])

    def test_earlier_frames_without_collector_receipts_replay_exactly(self):
        self.collect({"coindesk": ["Bitcoin inflation"]})
        self.market["news_health"] = {"status": "PARTIAL"}
        legacy = frame(self.market)
        self.assertEqual(peer.frame(self.market), legacy)
        self.assertEqual(peer.first_round(legacy, peer.calculate, NAMES), first_round(legacy, analyze, NAMES))
        debate = review(peer.first_round(legacy, peer.calculate))
        self.assertFalse(any("PULSE" in (t["speaker"], t["target"]) for t in debate["exchanges"]))


if __name__ == "__main__":
    unittest.main()
