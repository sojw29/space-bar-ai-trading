"""The optional receipts may change explanations, never paper execution."""
from copy import copy, deepcopy
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import Mock, PropertyMock, patch
from urllib.error import HTTPError

from agents import analysis_team as btc
from agents import analysis_team_session as session
from agents.analysis_app import Research, _analysis_response, market_view
from agents.analysis_audit_score import target
from agents.analysis_market_waits import MarketWaits
from agents.analysis_peers import Peers
from agents.analysis_prints import parse as parse_prints
from agents.analysis_research_roles import ResearchAgent
from agents.analysis_research_evidence import project
from agents.analysis_sources import Sources, chart_conflict
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import TRAIN_BARS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_observer import END, NOW, market
    from .test_paper_room_peer_frame import source
    from .test_paper_room_prints import page
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_seed import okx
    from .test_paper_room_sources import prints
    from .test_paper_room_team_context import article
    from .test_paper_room_team_controls import report
    from .test_paper_room_workspace import history, workspace_seed
else:
    from test_paper_room import candles
    from test_paper_room_observer import END, NOW, market
    from test_paper_room_peer_frame import source
    from test_paper_room_prints import page
    from test_paper_room_rule_evidence import flat
    from test_paper_room_seed import okx
    from test_paper_room_sources import prints
    from test_paper_room_team_context import article
    from test_paper_room_team_controls import report
    from test_paper_room_workspace import history, workspace_seed


def sample(data):
    close = data["market"]["close_ms"]
    effective = (datetime.fromtimestamp(close/1000, timezone.utc).date()-timedelta(days=2)).isoformat()
    return dict(macro=dict(received_ms=close+2000, source="NYFED", effective_date=effective,
                           effr_pct=4.14, sofr_pct=4.22, target_low_pct=4., target_high_pct=4.25,
                           effr_revision="EMPTY", sofr_revision="FLAGGED"),
                trades=dict(received_ms=close+3000, source="BYBIT", symbol="BTCUSDT", provider_ms=close+1800,
                            rows=[[close-i, "Buy" if i % 2 else "Sell", str(i/1000)] for i in range(1, 101)]))


class DashboardSample(TestCase):
    """One source page per close, even when the manual poll precedes the BTC chart."""

    @classmethod
    def setUpClass(cls):
        cls.archive = Research(history(TRAIN_BARS), public=True, clock=lambda: NOW,
                               observers={"bybit": (None, None)}, compare_peers=True,
                               research_sources=True)

    def setUp(self):
        app = self.app = copy(self.archive)
        app.clock = lambda: self.now
        app.sources, app.peers = Sources(app.clock), Peers(app.clock)
        app.next_attempt = dict.fromkeys(app.next_attempt, float("inf"))
        app.pending, app.market_waits = set(), MarketWaits()
        self.primary = self.enterContext(patch("agents.analysis_app.Thread"))
        self.enterContext(patch.object(app.peers, "start"))
        self.worker = self.enterContext(patch("agents.analysis_sources.Thread"))
        observed = prints(END)
        price = market()["result"]["list"][1][4]
        for item in observed["result"]["list"]:
            item["price"] = str(price)
        self.fetch = self.enterContext(patch("agents.analysis_sources._fetch", return_value=observed))
        for module in ("analysis_app", "analysis_sources"):
            self.enterContext(patch("agents."+module+".monotonic", side_effect=lambda: self.tick))
        self.at(-300000+22000)
        self.publish(-1)

    def publish(self, index):
        bars = completed_bars("BTCUSDT", lambda _: market(index), now=self.now, strict=True)
        self.app.publish_market("market", market_view(bars))
        self.app.observations = {"bybit": dict(checked=self.now.isoformat(), incident=None,
                                              close_ms=self.app.latest["close_ms"])}

    def at(self, ms):
        self.tick = 100 + ms / 1000
        self.now = datetime.fromtimestamp(END // 1000, timezone.utc) + timedelta(milliseconds=ms)

    def dashboard(self, ms):
        self.at(ms)
        return self.app.report(dashboard=True)

    def test_early_page_shared_with_scheduler_and_withheld_until_active_chart(self):
        self.assertEqual(self.dashboard(0)["source_refresh_ms"], 3000)
        self.assertEqual(self.dashboard(1999)["source_refresh_ms"], 1001)
        self.worker.assert_not_called()
        initial = self.dashboard(2000)
        self.assertIsNone(initial.get("source_refresh_ms"))
        self.assertNotIn("sources", initial)
        self.worker.assert_called_once()
        job = self.worker.call_args.kwargs
        self.assertEqual(job["args"][:2], ("trades", END))
        self.app.prime_sources(END)
        self.dashboard(3000)
        job["target"](*job["args"])
        self.app.prime_sources(END)
        self.assertNotIn("sources", self.dashboard(4000))
        self.worker.assert_called_once()
        self.fetch.assert_called_once_with("trades")

        self.at(22000)
        self.publish(0)
        result = self.app.report(dashboard=True)
        self.assertEqual(result["sources"]["trades"]["received_ms"], END+3000)
        self.assertEqual(result["source_coverage"]["trades"], "READY")
        self.assertEqual([c.kwargs["args"][0] for c in self.worker.call_args_list], ["trades", "macro"])
        self.assertNotIn("sources", json.loads(_analysis_response(result, None)[0]))
        self.assertIsNone(self.dashboard(239999).get("source_refresh_ms"))
        self.assertEqual(self.dashboard(240000)["source_refresh_ms"], 63000)
        self.assertIsNone(self.app.report().get("source_refresh_ms"))
        self.assertEqual(self.dashboard(299999)["source_refresh_ms"], 3001)
        self.at(302000)
        self.app.prime_sources(END+300000)
        self.assertEqual(self.worker.call_count, 3)
        self.assertNotIn("sources", self.dashboard(303000))
        self.assertEqual(self.worker.call_count, 3)

    def test_disputed_chart_withholds_sample_until_reconciled_without_a_second_fetch(self):
        self.dashboard(2000)
        job = self.worker.call_args.kwargs
        job["target"](*job["args"])
        self.at(22000)
        self.publish(0)
        for check, expected in ((dict(status="DIFFERENT"), "INVALID"),
                                (dict(status="MATCHED", differences=1), "INVALID"),
                                (dict(status="MATCHED", differences=0), "READY")):
            view = dict(self.app.observations["bybit"], status="CURRENT", chart_check=check)
            with patch("agents.analysis_app.observation_status", return_value=view):
                result = self.app.report()
            self.assertEqual(result["source_coverage"]["trades"], expected)
            self.assertEqual("trades" in result["sources"], expected == "READY")
            public = json.loads(_analysis_response(result, None)[0])
            self.assertEqual(public["source_coverage"]["trades"], expected)
            self.assertNotIn("sources", public)
        self.fetch.assert_called_once_with("trades")

    def test_disputed_chart_suppresses_gap_and_reuse_even_with_no_source_receipts(self):
        # The provider returned two rows from the new candle, no closed sample.
        for i, item in enumerate(self.fetch.return_value["result"]["list"]):
            item["time"] = str(END+1-i)
        self.dashboard(2000)
        job = self.worker.call_args.kwargs
        job["target"](*job["args"])
        self.at(22000)
        self.publish(0)
        macro = sample({"market": self.app.latest})["macro"]
        for latest in ({"macro": macro}, {}):
            with patch.object(self.app.sources, "_latest", latest):
                for status in ("DIFFERENT", "MATCHED"):
                    with self.subTest(macro=bool(latest), status=status):
                        view = dict(self.app.observations["bybit"], status="CURRENT",
                                    chart_check=dict(status=status, differences=int(status != "MATCHED")))
                        with patch("agents.analysis_app.observation_status", return_value=view):
                            result = self.app.report()
                        coverage = result["source_coverage"]
                        self.assertEqual(result["sources"], latest)
                        public = json.loads(_analysis_response(result, None)[0])
                        self.assertEqual(public["source_coverage"], coverage)
                        self.assertNotIn("sources", public)
                        self.assertNotIn("trades_origin", coverage)
                        if status == "DIFFERENT":
                            self.assertEqual(coverage["trades"], "INVALID")
                            self.assertEqual(coverage["trades_error"], "CHART_CONFLICT")
                            self.assertNotIn("trade_gap", coverage)
                        else:
                            self.assertEqual(coverage["trades"], "EMPTY")
                            self.assertNotIn("trades_error", coverage)
                            self.assertEqual(coverage["trade_gap"], dict(
                                source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS",
                                provider_ms=END+1000, received_ms=END+2000, page_count=2,
                                first_ms=END, last_ms=END+1))
        self.fetch.assert_called_once_with("trades")

    def test_dashboard_respects_admission_until_last_eligible_millisecond(self):
        self.app.next_attempt.update(market=0, bybit=0)
        deadlines = self.app.next_attempt.copy()
        self.app.peers._wait = (104, "HTTP_RATE_LIMITED")
        self.assertIsNone(self.dashboard(1000).get("source_refresh_ms"))
        self.assertEqual(self.dashboard(2000)["market_waits"]["bybit"]["remaining_seconds"], 2)
        self.app.pending.add("market")
        self.dashboard(5000)
        self.app.pending.clear()
        self.app.peers._worker = Mock()
        self.app.peers._worker.is_alive.return_value = True
        self.dashboard(8000)
        self.app.peers._worker = None
        self.worker.assert_not_called()
        self.dashboard(8999)
        self.worker.assert_called_once()
        self.primary.assert_not_called()
        self.assertEqual(self.app.next_attempt, deadlines)

    def _late_limit(self, *args):
        # The local audit misses its head start. A supplementary response
        # arrives after admission but before the queued chart worker runs.
        self.app.next_attempt.update(market=0, bybit=0)
        self.assertEqual(self.dashboard(22000)["pending"], ["bybit"])
        self.assertEqual(self.dashboard(27000)["pending"], ["bybit", "market"])
        raise HTTPError("https://invalid.test", 429, "", {"Retry-After": "620"}, BytesIO())

    def _check_queued_chart(self, reader):
        self.assertEqual(reader.wait, (self.tick+620, "HTTP_RATE_LIMITED"))
        job = self.primary.call_args.kwargs
        self.assertEqual(job["args"], ("market",))
        prior = self.app.latest
        with patch("agents.analysis_app.fetch_public", return_value=market()) as fetch:
            job["target"](*job["args"], **job["kwargs"])
            fetch.assert_not_called()
            self.assertIs(self.app.latest, prior)
            self.assertNotIn("market", self.app.pending | self.app.failed)
            self.app.compare_okx = True
            fetch.return_value = okx(market()["result"]["list"][1:])
            self.app.update("reference")
            fetch.assert_called_once_with("BTCUSDT", "okx")
            self.assertEqual(self.app.reference["close_ms"], END)

    def test_queued_chart_honors_late_trade_page_rate_limit(self):
        self.dashboard(2000)
        job = self.worker.call_args.kwargs
        self.fetch.side_effect = self._late_limit
        job["target"](*job["args"])
        self.fetch.assert_called_once_with("trades")
        self._check_queued_chart(self.app.sources)

    def test_queued_chart_honors_late_peer_rate_limit(self):
        self.at(-16000)
        with patch("agents.analysis_peers.fetch_public", side_effect=self._late_limit) as fetch, \
                patch("agents.analysis_peers.monotonic", side_effect=lambda: self.tick):
            self.app.peers._collect(END-300000, END-16000)
        fetch.assert_called_once_with("ETHUSDT", "bybit")
        self._check_queued_chart(self.app.peers)

    def test_dashboard_early_read_requires_opt_in_pair_and_explicit_poll(self):
        self.at(0)
        self.assertIsNone(self.app.report().get("source_refresh_ms"))
        with patch.object(self.app, "observers", {}):
            self.assertIsNone(self.dashboard(1000).get("source_refresh_ms"))
        with patch.object(self.app, "sources", None):
            self.assertIsNone(self.dashboard(1500).get("source_refresh_ms"))
        self.at(2000)
        self.app.report()
        with patch.object(self.app, "observers", {}):
            self.dashboard(3000)
        with patch.object(self.app, "sources", None):
            self.dashboard(4000)
        self.assertIsNone(self.dashboard(9000).get("source_refresh_ms"))
        self.worker.assert_not_called()

    def test_cold_missing_mismatched_or_unhealthy_pair_skips_wakeup_and_read(self):
        book = self.app.observations["bybit"]
        future = NOW.isoformat()
        for key, value in (
                ("latest", None), ("observations", {}),
                ("observations", {"bybit": dict(book, close_ms=END-600000)}),
                ("observations", {"bybit": dict(book, checked=future)}),
                ("observations", {"bybit": dict(book, incident=dict(recovery="PENDING"))}),
                ("pending", {"bybit"}), ("pending", {"market"}), ("failed", {"market"}),
                ("failed", {"bybit"}), ("deferred", {"bybit": 150}), ("deferred", {"market": 150})):
            with self.subTest(key=key), patch.object(self.app, key, value):
                self.assertIsNone(self.dashboard(1000).get("source_refresh_ms"))
                self.dashboard(3000)
        self.worker.assert_not_called()


class MissingTradeSample(TestCase):
    def setUp(self):
        self.current = report(flat())
        c = self.close = self.current["market"]["close_ms"]
        self.gap = dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS", provider_ms=c+8000,
                        received_ms=c+9000, page_count=1000, first_ms=c, last_ms=c+7999)
        self.coverage = dict(close_ms=c, trades="EMPTY", collecting=False, trade_gap=self.gap)
        self.current.update(sources={}, source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=c)

    def test_strict_receipt_scope_absent_on_legacy_failure_and_disputed_chart(self):
        old = dict(self.current, source_coverage=dict(trades="EMPTY", close_ms=self.close))
        prior = session.frame(old)
        self.assertEqual(prior, session.frame(dict(old, source_coverage={})))
        for edit in (dict(trades="FAILED"), dict(trades="READY"), dict(trades="INVALID"),
                     dict(trades_origin="PRE_CLOSE"), dict(close_ms=self.close-300000)):
            with self.subTest(edit=edit):
                self.assertEqual(session.frame(dict(self.current, source_coverage=dict(self.coverage, **edit))), prior)
        for edit in (dict(source="OKX"), dict(symbol="ETHUSDT"), dict(status="READY"), dict(rows=[]),
                     dict(provider_ms=self.close-1), dict(provider_ms=self.close+9001),
                     dict(received_ms=self.close+10001), dict(received_ms=float(self.close+9000)),
                     dict(first_ms=None), dict(first_ms=self.close+8001), dict(last_ms=self.close+8001),
                     dict(page_count=0), dict(page_count=1), dict(page_count=False), dict(page_count=1001)):
            with self.subTest(edit=edit):
                coverage = dict(self.coverage, trade_gap=dict(self.gap, **edit))
                self.assertEqual(session.frame(dict(self.current, source_coverage=coverage)), prior)
        self.assertEqual(session.frame(dict(self.current, sources=dict(trades=sample(old)["trades"]))), prior)
        self.current["observations"]["bybit"]["chart_check"]["status"] = "DIFFERENT"
        self.assertNotIn("trade_gap", session.frame(self.current)["inputs"])

    def test_only_whale_reports_why_the_sample_is_missing_without_inventing_a_vote(self):
        original = session.frame(dict(self.current, source_coverage={}))
        baseline = session.first_round(original, session.calculate)
        data = session.research(self.body, self.current, [])
        event = dict(seq=1, kind="RESEARCH", created_ms=self.close+11000, data=data)
        pending = btc.canonical(data)
        stored = {o["agent"]: o for o in data["opinions"]}
        whale = stored["WHALE"]
        self.assertEqual(whale["input_ids"], {"trade_gap":btc.identity(self.gap)})
        self.assertEqual((whale["status"], whale["direction"], whale["verifiable"]), ("INSUFFICIENT", "WAIT", False))
        self.assertEqual((whale["metrics"], whale["evidence"]), ({}, []))
        self.assertIn("온체인", whale["missing"][1])
        for role in baseline:
            if role["agent"] != "WHALE":
                row = stored[role["agent"]]
                for k in role.keys() - {"frame_id", "opinion_id"}:
                    self.assertEqual(row[k], role[k])
        proof = project([event], session.summary([event]))["evidence"]["inputs"]["trade_gap"]
        self.assertEqual((proof["id"], proof["status"], proof["count"]), (btc.identity(self.gap), "UNAVAILABLE", 0))
        self.assertIn("1000행이 모두 다음 봉", proof["label"])
        self.assertEqual(target(event, {1:event})["status"], "ELIGIBLE")
        self.assertEqual(session.verify_saved(data, ["WHALE"]), {"WHALE":"UNAVAILABLE"})
        self.assertEqual(session._review(data, self.current)["votes"], review(baseline)["votes"])

        # A later valid sample of this same candle does not rewrite the earlier answer.
        self.current.update(sources={"trades":parse_prints(page(), self.close+12000)}, source_coverage={},
                            asof=datetime.fromtimestamp(self.close/1000+13, timezone.utc).isoformat())
        latest = session.frame(self.current, events=[event])
        self.assertNotIn("trade_gap", latest["inputs"])
        self.assertIn("trades", latest["inputs"])
        for question in ("공개 체결 표본이 왜 없어?", "5분봉 거래량 중 체결 표본 비중은?"):
            result = answer(data, "WHALE", question)
            self.assertEqual(result["reference"], whale["opinion_id"])
            self.assertIn("거래가 없었다는 뜻은 아닙니다", result["answer"])
            self.assertIn("1000행이 모두 다음 봉", result["answer"])
            self.assertIn("KST", result["answer"])
            self.assertNotIn("0%", result["answer"])
        self.assertEqual(btc.canonical(data), pending)
        whale["missing"][0] = "다른 설명"
        whale["opinion_id"] = btc.identity({k:v for k,v in whale.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "WHALE", "표본은?")
        self.assertEqual(project([event], session.summary([event])), {})
        self.assertEqual(target(event, {1:event})["status"], "INVALID")


class StaggeredDates(TestCase):
    def setUp(self):
        self.current = report(candles(200))
        self.close = self.current["market"]["close_ms"]
        self.pair = sample(self.current)["macro"]
        earlier = datetime.fromtimestamp(self.close / 1000, timezone.utc) - timedelta(days=3)
        self.gap = dict(source="NYFED", status="DATE_MISMATCH", received_ms=self.close+8000,
                        effr_date=earlier.date().isoformat(), sofr_date=self.pair["effective_date"])
        self.coverage = dict(close_ms=self.close, macro="INVALID", rate_gap=self.gap, collecting=False)
        self.current.update(sources={}, source_coverage=self.coverage, news_health=dict(status="PENDING"))

    def test_only_receive_diagnostic_at_matching_close_without_conflicting_pair(self):
        before = session.frame(dict(self.current, sources={}, source_coverage={}))
        for edit in (dict(macro="READY"), dict(macro="FAILED"), dict(close_ms=self.close-300000),
                     dict(close_ms=float(self.close)), dict(rate_gap=dict(self.gap, received_ms=self.close+10001)),
                     dict(rate_gap=dict(self.gap, orders_enabled=True)), dict(rate_gap=self.pair)):
            with self.subTest(edit=edit):
                data = dict(self.current, source_coverage=dict(self.coverage, **edit))
                self.assertEqual(session.frame(data), before)
        for item in (self.gap, self.pair):
            self.assertEqual(session.frame(dict(self.current, sources=dict(macro=item))), before)
        for state in ("DELAYED", "HISTORY"):
            self.assertNotIn("macro", session.frame(dict(self.current, status=state))["inputs"])
        public = json.loads(_analysis_response(self.current, None)[0])
        self.assertNotIn("sources", public)
        self.assertEqual(public["source_coverage"]["rate_gap"], self.gap)

    def test_isolated_wait_keeps_rss_failure_and_dates_after_recovery(self):
        body = dict(action="research", agent="ALL", source="BYBIT", close_ms=self.close)
        baseline = review(session.first_round(session.frame(dict(self.current, source_coverage={})), session.calculate))
        initial = session.research(body, self.current, [])
        saved = btc.canonical(initial)
        self.assertEqual([o["agent"] for o in initial["opinions"] if "macro" in o["input_ids"]], ["NOVA"])
        nova = next(o for o in initial["opinions"] if o["agent"] == "NOVA")
        self.assertEqual(nova["input_ids"]["macro"], btc.identity(self.gap))
        self.assertEqual((nova["status"], nova["direction"], nova["verifiable"]), ("INSUFFICIENT", "WAIT", False))
        self.assertEqual((nova["metrics"], nova["evidence"]), ({}, []))
        self.assertIn("RSS 수신 대기", btc.canonical(nova["missing"]))
        events = [dict(seq=1, kind="RESEARCH", created_ms=self.close+11000, data=json.loads(saved))]
        proof = project(events, session.summary(events))["evidence"]["inputs"]["macro"]
        self.assertEqual((proof["count"], proof["status"]), (0, "UNAVAILABLE"))
        self.current.update(sources=dict(macro=self.pair), source_coverage=dict(macro="READY"))
        refreshed = session.frame(self.current, events=events)
        recovered, = session.first_round(refreshed, session.calculate, ["NOVA"])
        self.assertEqual(recovered["metrics"]["spread_bps"], 8)
        self.assertNotIn("적용일 불일치", btc.canonical(recovered))
        reply = session.research(dict(body, action="consult", agent="NOVA", question="EFFR SOFR 금리 차이?"),
                                 None, events)
        self.assertEqual(reply["reference"], nova["opinion_id"])
        self.assertNotIn("bp", reply["answer"])
        for day in ("effr_date", "sofr_date"):
            self.assertIn(self.gap[day], reply["answer"])
            self.assertIn(self.gap[day], proof["label"])
        self.assertIn("다음 5분봉", reply["answer"])
        self.assertIn("KST", reply["answer"])
        self.assertEqual(session.verify_saved(initial, ["NOVA"]), {"NOVA":"UNAVAILABLE"})
        verdict = session._review(initial, self.current)
        for key in ("votes", "decision", "entry_blocked", "shield_veto", "families", "orders_enabled"):
            self.assertEqual(verdict[key], baseline[key])
        self.assertEqual(verdict["missing"]["NOVA"], nova["missing"])
        self.assertEqual(btc.canonical(initial), saved)

    def test_rss_only_evidence_cannot_be_relabelled_as_a_spread(self):
        seen = datetime.fromisoformat(self.current["asof"])
        self.current.update(news_health=dict(status="OK"),
                            news=dict(articles=[article("Federal Reserve CPI", "policy", seen=seen)]))
        frozen = session.frame(self.current)
        opinions = session.first_round(frozen, session.calculate)
        nova = next(o for o in opinions if o["agent"] == "NOVA")
        data = dict(frame=frozen, opinions=opinions, source="BYBIT", close_ms=self.close, asof=self.current["asof"])
        self.assertEqual((nova["family"], nova["status"], nova["metrics"]["macro_clusters"]), ("NEWS", "PARTIAL", 1))
        self.assertNotIn("spread_bps", nova["metrics"])
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA":"MATCH"})
        self.assertIn("적용일 불일치", answer(data, "NOVA", "금리")["answer"])
        nova["metrics"]["spread_bps"] = 100
        nova["opinion_id"] = btc.identity({k:v for k,v in nova.items() if k != "opinion_id"})
        with self.assertRaises(ValueError):
            answer(data, "NOVA", "금리")
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.verify_saved(data, ["NOVA"])


class SupplementaryRound(TestCase):
    def confirmed(self, n=100, failed=None):
        current = report(flat())
        close = current["market"]["close_ms"]
        receipt = dict(parse_prints(page(n), close+2000), provider_ms=close-2000,
                       received_ms=close-1000, confirm_provider_ms=close+1000, confirm_received_ms=close+2000)
        for row in receipt["rows"]:
            row[0] -= 2000
        current["sources"] = {"trades": receipt}
        frozen = session.frame(current)
        self.assertEqual(frozen["inputs"]["trades"], receipt)

        def compute(obs):
            if obs["agent"] == failed:
                raise RuntimeError()
            return session.calculate(obs)

        opinions = session.first_round(frozen, compute)
        data = dict(frame=frozen, opinions=opinions, source="BYBIT", close_ms=close,
                    asof=current["asof"], agent="ALL", trip=False, policy_version=0)
        event = dict(seq=1, kind="RESEARCH", created_ms=frozen["asof_ms"], data=data)
        return current, event, {r["agent"]: r for r in opinions}

    def test_verify_checks_every_id_but_only_runs_originally_verifiable_roles(self):
        _, event, rows = self.confirmed(n=99, failed="FLOW")
        data = event["data"]
        original = btc.canonical(data)
        self.assertEqual(rows["FLOW"]["status"], "ERROR")
        self.assertEqual(rows["WHALE"]["status"], "INSUFFICIENT")
        with patch.object(session, "first_round", wraps=session.first_round) as workers:
            self.assertEqual(session.verify_saved(data, ("WHALE", "FLOW")),
                             {"WHALE": "UNAVAILABLE", "FLOW": "UNAVAILABLE"})
            workers.assert_not_called()
            self.assertEqual(session.verify_saved(data, ("WHALE", "CHART", "FLOW")),
                             {"WHALE": "UNAVAILABLE", "CHART": "MATCH", "FLOW": "UNAVAILABLE"})
            workers.assert_called_once_with(data["frame"], names=("CHART",))
        self.assertEqual(btc.canonical(data), original)
        for role in ("WHALE", "FLOW"):
            with self.subTest(role=role), patch.object(session, "first_round") as workers:
                damaged = deepcopy(data)
                next(o for o in damaged["opinions"] if o["agent"] == role)["summary"] += "?"
                with self.assertRaisesRegex(ValueError, "^OPINION_CHANGED$"):
                    session.verify_saved(damaged, ("CHART", role))
                workers.assert_not_called()

    def test_isolated_supplements_reuse_validation_without_starting_collectors(self):
        current = source()
        current["sources"] = sample(current)
        frozen = session.frame(current)
        # Unlike the parent process, an analyst reading a frozen receipt
        # should not need collectors, the owner database or the observer.
        probe = """
import sys, json
sys.path.insert(0, sys.argv[1])
from agents.analysis_peer_frame import calculate
from agents.analysis_team import canonical
rows = [calculate(item) for item in json.load(sys.stdin.buffer)]
sys.stdout.buffer.write(canonical([rows, sorted(sys.modules)]).encode())
"""
        names = ("NOVA", "WHALE", "HUNTER", "FLOW")
        cases = [ResearchAgent(name).observe(frozen) for name in names]
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", probe, str(Path(__file__).resolve().parents[1])],
            input=btc.canonical(cases).encode(), stdout=subprocess.PIPE, env={}, close_fds=True,
            timeout=5, check=True)
        actual, modules = json.loads(result.stdout)
        self.assertEqual(btc.canonical(actual), btc.canonical([session.calculate(o) for o in cases]))
        self.assertIn("agents.analysis_peer_receipt", modules)
        self.assertTrue({"peer", "prints"} <= actual[-1]["metrics"].keys())
        self.assertFalse({"agents.analysis_sources", "agents.analysis_peers", "agents.paper_room_observer",
                          "agents.analysis_perp", "agents.analysis_research_news", "sqlite3"} & set(modules))

    def test_confirmed_sample_projection_questions_and_replay(self):
        current, event, rows = self.confirmed()
        data, events = event["data"], [event]
        original = btc.canonical(data)
        sample = data["frame"]["inputs"]["trades"]
        self.assertEqual(target(event, {1:event})["status"], "ELIGIBLE")
        result = session._review(data, current)
        view = project(events, session.summary(events))["evidence"]["inputs"]["trades"]
        self.assertEqual((view["id"], view["count"], view["status"]), (btc.identity(sample), 100, "PARTIAL"))
        self.assertIn("마감 전 수신", view["label"])
        self.assertNotIn("rows", view)
        for name in ("WHALE", "FLOW"):
            row = rows[name]
            self.assertEqual((row["status"], row["family"], result["votes"][name]), ("PARTIAL", "VOLUME", "WAIT"))
            self.assertEqual(row["input_ids"]["trades"], view["id"])
            for key in ("provider_ms", "received_ms", "confirm_provider_ms", "confirm_received_ms"):
                self.assertEqual(row["metrics"]["prints"][key], sample[key])
            self.assertIn("마감 전 수신", answer(data, name, "체결 표본은?")["answer"])
        self.assertEqual(btc.canonical(data), original)
        del current["sources"]
        baseline = session.first_round(session.frame(current), session.calculate)
        for before in baseline:
            name = before["agent"]
            if name not in ("WHALE", "FLOW"):
                for key in ("input_ids", "metrics", "evidence", "direction", "status"):
                    self.assertEqual(rows[name][key], before[key])

    def test_confirmed_sample_isolates_short_page_or_failed_worker(self):
        for count, failed, whale, flow in ((99, None, "INSUFFICIENT", "PARTIAL"),
                                            (100, "WHALE", "ERROR", "PARTIAL"),
                                            (100, "FLOW", "PARTIAL", "ERROR")):
            with self.subTest(n=count, failed=failed):
                current, event, rows = self.confirmed(count, failed)
                result = session._review(event["data"], current)
                for name, status in (("WHALE", whale), ("FLOW", flow)):
                    self.assertEqual(rows[name]["status"], status)
                    self.assertEqual("prints" in rows[name]["metrics"], status == "PARTIAL")
                    self.assertEqual(result["votes"][name], "WAIT")
                self.assertFalse(any(t["target"] == "WHALE" for t in result["exchanges"]))
                self.assertTrue(project([event], session.summary([event])))

    def test_confirmed_rejects_unlinked_or_inconsistent_aggregates(self):
        _, event, _ = self.confirmed()
        for change in ("receipt", "other", "future", "pair", "role", "missing", "direction"):
            with self.subTest(change=change):
                opinions = deepcopy(event["data"]["opinions"])
                rows = {o["agent"]: o for o in opinions}
                row = rows["FLOW"]
                summary = row["metrics"]["prints"]
                if change == "receipt":
                    del row["input_ids"]["trades"]
                elif change == "other":
                    row = rows["CHART"]
                    row["metrics"]["prints"] = summary
                elif change == "future":
                    summary["confirm_received_ms"] = row["asof_ms"]+1
                elif change == "pair":
                    summary["received_ms"] += 1  # individually plausible but different
                elif change == "role":
                    row["metrics"]["prints"] = rows["WHALE"]["metrics"]["prints"]
                elif change == "missing":
                    del row["metrics"]["prints"]
                else:
                    row.update(status="OBSERVED", direction="LONG")
                row["opinion_id"] = btc.identity({k:v for k,v in row.items() if k != "opinion_id"})
                with self.assertRaisesRegex(ValueError, "INCONSISTENT_EVIDENCE"):
                    review(opinions)

    def test_confirmed_rechecks_saved_statements_and_market_bounds(self):
        for change in ("whale", "flow", "receipt", "timing"):
            with self.subTest(change=change):
                _, event, rows = self.confirmed()
                data = event["data"]
                frozen = data["frame"]
                page = frozen["inputs"]["trades"]
                if change == "whale":
                    rows["WHALE"]["metrics"]["prints"]["median_btc"] = 0.01
                elif change == "flow":
                    rows["FLOW"]["evidence"][-1] = "다른 시점의 체결입니다."
                elif change == "receipt":
                    page["max_price"] = "10000"
                else:
                    page["confirm_received_ms"] = frozen["asof_ms"]+1
                frozen["id"] = btc.identity({k:v for k,v in frozen.items() if k != "id"})
                for row in rows.values():
                    row["frame_id"] = frozen["id"]
                    if "trades" in row["input_ids"]:
                        row["input_ids"]["trades"] = btc.identity(page)
                    row["opinion_id"] = btc.identity({k:v for k,v in row.items() if k != "opinion_id"})
                self.assertFalse(project([event], session.summary([event])))
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    answer(data, "FLOW", "체결 표본은?")
                if change in ("receipt", "timing"):
                    self.assertEqual(target(event, {1:event})["status"], "INVALID")

    def test_only_explicit_consistent_matches_or_absent_comparisons_permit_prints(self):
        for invalid in (None, [], {"bybit": None}, {"bybit": []}):
            self.assertTrue(chart_conflict(invalid))
        for absent in ({}, {"bybit": {}}, {"okx": {"chart_check": {"status": "DIFFERENT"}}}):
            self.assertFalse(chart_conflict(absent))
        for check in (None, "", [], {}, {"differences": 0}, {"status": "PENDING"}):
            self.assertTrue(chart_conflict({"bybit": {"chart_check": check}}))
        current = report(flat())
        current["sources"] = dict(sample(current), trades=parse_prints(page(), current["market"]["close_ms"]+2000))
        saved = session.frame(current)
        previous = [dict(kind="RESEARCH", created_ms=saved["asof_ms"], data=dict(frame=saved))]
        for check in (dict(status="DIFFERENT"), dict(status="MATCHED", fields=[]),
                      dict(status="MATCHED", differences=0, first_close_ms=current["market"]["close_ms"]),
                      *(dict(status="MATCHED", differences=value)
                      for value in (1, -1, None, "0", 0., False))):
            current["observations"]["bybit"]["chart_check"] = check
            inputs = session.frame(current, events=previous)["inputs"]
            self.assertNotIn("trades", inputs)
            self.assertFalse({"ledger", "risk", "outcomes"} & inputs.keys())
            self.assertIn("macro", inputs)
        current["observations"]["bybit"]["chart_check"] = dict(status="MATCHED", differences=0)
        self.assertEqual(session.frame(current, events=previous), saved)

    def test_disputed_trade_prices_drop_both_specialists_sample_not_other_evidence(self):
        current = report(flat())
        close = current["market"]["close_ms"]
        current["sources"] = sample(current)
        raw = page()
        raw["result"]["list"][0]["price"] = "999999999"
        current["sources"]["trades"] = parse_prints(raw, close+2000)
        frozen = session.frame(current)
        self.assertNotIn("trades", frozen["inputs"])
        self.assertIn("macro", frozen["inputs"])
        rows = {o["agent"]: o for o in session.first_round(frozen, session.calculate)}
        self.assertEqual(rows["WHALE"]["status"], "INSUFFICIENT")
        self.assertEqual(rows["FLOW"]["status"], "PARTIAL")
        self.assertNotIn("prints", rows["FLOW"]["metrics"])
        self.assertIn("volume_ratio", rows["FLOW"]["metrics"])
        self.assertIn("spread_bps", rows["NOVA"]["metrics"])

    def test_valid_trades_with_no_prior_volume_replay_separately_from_legacy_abstention(self):
        bars = flat()
        for bar in bars[-21:-1]:
            bar["volume"] = 0.
        current = report(bars)
        close = current["market"]["close_ms"]
        bounded = parse_prints(page(), close+2000)
        legacy = {k: v for k, v in bounded.items() if k not in ("min_price", "max_price")}
        for receipt, expected in ((legacy, "INSUFFICIENT"), (bounded, "PARTIAL")):
            frozen = session.frame(dict(current, sources=dict(trades=receipt)))
            self.assertEqual(frozen["inputs"]["trades"], receipt)
            opinions = session.first_round(frozen, session.calculate)
            initial = dict(frame=frozen, opinions=opinions, source="BYBIT", close_ms=close, asof=current["asof"])
            rows = {r["agent"]: r for r in opinions}
            self.assertEqual(rows["FLOW"]["status"], expected)
            self.assertEqual(rows["WHALE"]["metrics"]["prints"]["count"], 100)
            self.assertEqual([n for n, r in rows.items() if "trades" in r["input_ids"]], ["WHALE", "FLOW"])
            saved = btc.canonical(initial)
            result = session._review(initial, current)
            self.assertEqual(btc.canonical(initial), saved)
            self.assertEqual(result["votes"]["FLOW"], "WAIT")
            self.assertFalse(result["orders_enabled"] or result["used_for_book"])
            if expected == "PARTIAL":
                self.assertEqual(result["families"]["VOLUME"], ["WHALE", "FLOW"])
                self.assertIn("테이커 매수 50건", answer(initial, "FLOW", "체결 표본")["answer"])
                self.assertEqual(session.verify_saved(initial, ["FLOW"]), {"FLOW":"MATCH"})

    def test_isolation_evidence_replay_questions_scene_and_audit(self):
        current = report(candles(200))
        close = current["market"]["close_ms"]
        body = dict(action="research", agent="ALL", source="BYBIT", close_ms=close)
        original = review(btc.first_round(btc.frame(current), btc.calculate))
        current["sources"] = sample(current)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            initial = session.research(body, current, [])
            events = [dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=initial)]
            saved = btc.canonical(initial)
            current.pop("sources")
            items = {o["agent"]: o for o in initial["opinions"]}
            self.assertEqual(list(items), list(btc.ROLES))
            for name, row in items.items():
                self.assertEqual("trades" in row["input_ids"], name in ("WHALE", "FLOW"))
                self.assertEqual("macro" in row["input_ids"], name == "NOVA")
                self.assertEqual(row["agent_id"], btc.ROLES[name].id)
            self.assertNotIn("trades", btc.ROLES["WHALE"].sources)
            self.assertEqual(items["FLOW"]["input_ids"]["trades"], items["WHALE"]["input_ids"]["trades"])
            questions = (("뉴욕 연은의 EFFR와 SOFR 금리를 비교해줘", "NOVA", "+8bp"),
                         ("대형 체결 규모와 표본 한계는?", "WHALE", "0.099 BTC"),
                         ("테이커 매수 체결 규모", "FLOW", "2.5"))
            for text, name, fact in questions:
                self.assertEqual(route(text)["agent"], name)
                reply = answer(initial, name, text)
                self.assertEqual(reply["reference"], items[name]["opinion_id"])
                self.assertIn(fact, reply["answer"])
                self.assertEqual(items[name]["status"], "PARTIAL")
            self.assertIn("테이커 매수", answer(initial, "FLOW", "수급은?")["answer"])
            private = answer(initial, "FLOW", "개인 모의 매수 체결 여부 확인")["answer"]
            self.assertIn("개인 모의 원장", private)
            self.assertNotIn("테이커", private)
            names = ("WHALE", "FLOW", "NOVA")
            self.assertEqual(session.verify_saved(initial, names), dict.fromkeys(names, "MATCH"))
            verdict = session.research(dict(body, action="review"), current, events)
            self.assertEqual(btc.canonical(initial), saved)
        decision = verdict["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto", "used_for_book"):
            self.assertEqual(decision[key], original[key], key)
        self.assertFalse(decision["orders_enabled"] or decision["used_for_book"])
        self.assertIn("서버 수신", decision["exchanges"][-3]["text"])
        self.assertEqual(decision["families"]["VOLUME"], ["WHALE", "FLOW"])
        events.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        for entry in events:
            self.assertEqual(target(entry, {1: events[0]})["status"], "ELIGIBLE")
        rebuilt = scene(json.loads(btc.canonical(events)), session.summary(events))
        self.assertEqual(rebuilt["phase"], "REVIEWED")
        turns = rebuilt["entries"][-1]["turns"]
        self.assertEqual([t["speaker"] for t in turns[-4:]], ["ATLAS", "NOVA", "FLOW", "WHALE"])
        for t, name in zip(turns[-4:], ("NOVA", "NOVA", "WHALE", "WHALE")):
            self.assertEqual(t["reference"], items[name]["opinion_id"])

    def test_no_future_data_oversized_subset_or_amended_same_close(self):
        current = source()
        current["sources"] = sample(current)
        first = session.frame(current)
        close = first["close_ms"]
        prior = [dict(seq=1, kind="RESEARCH", created_ms=first["asof_ms"], data=dict(frame=first))]
        updated = deepcopy(current)
        updated["sources"]["trades"]["rows"].pop()
        self.assertEqual(first, session.frame(updated, events=prior))
        self.assertNotEqual(first, session.frame(updated))
        for bad in (dict(rows=[[close, "Buy", "1"]]), dict(rows=[[close-1, "Sell", "1001"]]),
                    dict(received_ms=close+10001), dict(extra="LONG")):
            changed = deepcopy(current)
            changed["sources"]["trades"].update(bad)
            inputs = session.frame(changed, events=prior)["inputs"]
            self.assertNotIn("trades", inputs)
            self.assertIn("macro", inputs)
            self.assertIn("universe", inputs)
        updated["sources"]["macro"]["received_ms"] = close+10001
        self.assertNotIn("macro", session.frame(updated)["inputs"])
        for state in ("HISTORY", "DELAYED"):
            old = dict(current, status=state)
            self.assertEqual(session.frame(old), btc.frame(old))
        self.assertEqual(first, session.frame(current))

    def test_alongside_peers_and_an_independent_failure(self):
        current = source()
        current["sources"] = sample(current)
        frozen = session.frame(current)
        def analyst(obs):
            if obs["agent"] == "NOVA":
                raise ValueError()
            return session.calculate(obs)
        results = session.first_round(frozen, analyst)
        items = {o["agent"]:o for o in results}
        self.assertEqual(items["NOVA"]["status"], "ERROR")
        self.assertEqual(items["WHALE"]["metrics"]["prints"]["count"], 100)
        self.assertTrue({"peer", "prints"} <= items["FLOW"]["metrics"].keys())
        self.assertIn("universe", items["HUNTER"]["metrics"])
        verdict = review(results)
        self.assertEqual(verdict["votes"]["NOVA"], "WAIT")
        self.assertFalse(any(t["speaker"] == "NOVA" for t in verdict["exchanges"]))
        with self.assertRaisesRegex(ValueError, "INVALID_ROSTER"):
            session.first_round(frozen, analyst, ["FLOW", "FLOW"])

    def test_no_receipts_reproduce_the_original_opinions(self):
        current = report(candles(200))
        current["sources"] = {}
        basic = btc.frame(current)
        self.assertEqual(session.frame(current), basic)
        old = btc.first_round(basic, btc.calculate)
        self.assertEqual(session.first_round(basic, session.calculate), old)
        self.assertEqual(route("NOVA 매수해")["view"], "LOCKED")
        self.assertEqual(route("표본 검산")["agent"], "QUANT")

    def test_early_page_respects_market_admission_and_schedule_close(self):
        now = datetime.fromtimestamp(END // 1000, timezone.utc) + timedelta(seconds=4)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, research_sources=True)
        close = int(now.timestamp())//300*300000
        with patch.object(app.sources, "prime") as prime, patch("agents.analysis_app.monotonic", return_value=2):
            app.prime_sources(close-300000)
            app.pending.add("market")
            app.prime_sources(close)
            prime.assert_not_called()
            app.pending.remove("market")
            app.prime_sources(close)
            prime.assert_called_once_with(now, blocked=False)
            app.peers._wait = (52, "HTTP_RATE_LIMITED")
            app.prime_sources(close)
            prime.assert_called_with(now, blocked=True)

        def just_finished():
            app.peers._wait = (620, "HTTP_RATE_LIMITED")
            return False

        app.peers._wait = (0, None)
        app.market_waits = MarketWaits()
        with patch.object(Peers, "pending", new_callable=PropertyMock, side_effect=just_finished), \
                patch.object(app.sources, "prime") as prime, patch("agents.analysis_app.monotonic", return_value=10):
            app.prime_sources(close)
            prime.assert_called_once_with(now, blocked=True)

    def test_opt_in_shared_cooldown_and_public_boundary(self):
        with self.assertRaisesRegex(ValueError, "PUBLIC_READS_REQUIRED"):
            Research([], research_sources=True)
        now = NOW + timedelta(seconds=20)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, research_sources=True)
        bars = completed_bars("BTCUSDT", lambda _:market(), now=now, strict=True)
        app.publish_market("market", market_view(bars))
        app.next_attempt["news"] = float("inf")
        extra = dict(sources=sample({"market": app.latest}), source_coverage=dict(
            close_ms=app.latest["close_ms"], collecting=False, trades="READY", macro="READY"))
        with patch.object(app.peers, "start") as peers, patch.object(app.sources, "poll", return_value=extra) as poll, \
                patch("agents.analysis_app.monotonic", return_value=5):
            app.sources._wait["trades"] = (605, "HTTP_RATE_LIMITED")
            internal = app.report()
            self.assertEqual(internal["market_waits"]["bybit"]["remaining_seconds"], 600)
            peers.assert_called_once_with(now, blocked=True)
            poll.assert_called_once_with(now, app.latest, blocked=True)
        for data in (internal, {k:v for k,v in internal.items() if k != "peers"}):
            public = json.loads(_analysis_response(data, None)[0])
            self.assertNotIn("sources", public)
            self.assertEqual(public["source_coverage"], extra["source_coverage"])
            self.assertFalse(public["orders_enabled"])
            self.assertIn("sources", internal)
        app.market_waits.deadlines.clear()
        app.sources._wait.clear()
        def completed(now, primary, *, blocked):
            self.assertFalse(blocked)
            app.sources._wait["trades"] = (505, "HTTP_RATE_LIMITED")
            return dict(sources={}, source_coverage=dict(collecting=False, trades="RATE_LIMIT"))
        with patch.object(app.peers, "start") as peers, patch.object(app.sources, "poll", side_effect=completed), \
                patch("agents.analysis_app.monotonic", return_value=5):
            self.assertEqual(app.report()["market_waits"]["bybit"]["remaining_seconds"], 500)
            peers.assert_called_once_with(now, blocked=True)
