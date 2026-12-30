"""Public perpetual evidence may affect FLOW's explanation only."""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_sources as sources, analysis_team as btc, analysis_team_session as session
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_perp import parse, URL
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_depth import book
    from .test_paper_room_depth_integration import meeting, observation
    from .test_paper_room_perp import ticker
    from .test_paper_room_sources import CLOSE, prints, response, sample
else:
    from test_paper_room_depth import book
    from test_paper_room_depth_integration import meeting, observation
    from test_paper_room_perp import ticker
    from test_paper_room_sources import CLOSE, prints, response, sample


def paired():
    current = observation()
    close = current["market"]["close_ms"]
    current["sources"]["perp"] = parse(ticker(close), close+1700)
    return current


class PublicTicker(TestCase):
    def test_uses_bounded_read_and_publishes_no_raw_perpetual_receipts(self):
        with patch.object(sources, "build_opener") as builder:
            read = builder.return_value.open
            raw = ticker(CLOSE)
            read.return_value = response(URL, json.dumps(raw).encode())
            self.assertEqual(sources._fetch("perp"), raw)
            req, = read.call_args.args
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.full_url, "https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT")
            self.assertEqual(dict(req.header_items()), {"Accept": "application/json"})
            read.return_value = response(URL, b" "*65537)
            with self.assertRaisesRegex(ValueError, "SOURCE_TOO_LARGE"):
                sources._fetch("perp")
        current = paired()
        current["source_coverage"] = {"perp": "READY"}
        public = json.loads(_analysis_response(current, [])[0])
        self.assertNotIn("sources", public)
        self.assertEqual(public["source_coverage"], {"perp": "READY"})
        self.assertNotIn("funding_rate", json.dumps(public))

    def setUp(self):
        self.now = datetime.fromtimestamp(CLOSE/1000+30, timezone.utc)
        self.service = sources.Sources(lambda: self.now, depth=True, perp=True)
        self.pending = {}
        self.calls = []
        self.tick = 0
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.tick))
        self.enterContext(patch.object(sources, "Thread", side_effect=self.queue))

    def queue(self, *, target, args, name, daemon):
        key = args[0]
        if key != "macro":
            self.assertFalse(set(self.pending)-{"macro"})
        self.pending[key] = (target, args)
        return type("Queued", (), {"start": lambda _: None})()

    def collect(self, close, error=None, *, block=False):
        self.now = datetime.fromtimestamp(close/1000+30, timezone.utc)
        primary = dict(bars=[dict(timestamp_ms=close-I, open=100., high=100., low=100., close=100., volume=.003)])
        def fetch(key):
            if key != "macro":
                self.calls.append(key)
            if key == error:
                raise HTTPError(URL, 429, "limited", {"Retry-After":"600"}, BytesIO())
            if key == "perp":
                raw = ticker(close)
                raw["time"] = close+29500
                return raw
            if key == "depth":
                data = book()
                data.update(time=close+29500)
                data["result"].update(cts=close+29470, ts=close+29490)
                return data
            return prints(close) if key == "trades" else sample()
        with patch.object(sources, "_fetch", side_effect=fetch):
            for _ in range(5):
                result = self.service.poll(self.now, primary, blocked=block)
                if not self.pending:
                    return result
                for key in list(self.pending):
                    job, args = self.pending.pop(key)
                    job(*args)
        self.fail("ticker polling did not settle")

    def test_bybit_reads_are_serial_single_attempt_and_share_one_retry_deadline(self):
        first = self.collect(CLOSE, error="perp")
        self.assertEqual(self.calls, ["trades", "depth", "perp"])
        self.assertEqual(first["source_coverage"]["perp"], "RATE_LIMIT")
        self.assertIn("depth", first["sources"])
        self.assertEqual(self.service.wait, (600, "HTTP_RATE_LIMITED"))
        self.tick = 300
        blocked = self.collect(CLOSE+I)
        for key in ("trades", "depth", "perp"):
            self.assertEqual(blocked["source_coverage"][key], "RATE_LIMIT")
        self.assertEqual(len(self.calls), 3)
        self.tick = 600
        good = self.collect(CLOSE+2*I)
        self.assertEqual(good["source_coverage"]["perp"], "READY")
        self.assertEqual(self.collect(CLOSE+2*I), good)
        self.assertEqual(self.calls, ["trades", "depth", "perp"]*2)
        self.assertNotIn("perp", self.collect(CLOSE+3*I, block=True)["sources"])

    def test_depth_backoff_prevents_ticker_without_replacing_the_previous_receipt(self):
        initial = self.collect(CLOSE)
        self.assertIn("perp", initial["sources"])
        later = self.collect(CLOSE+I, error="depth")
        self.assertNotIn("perp", later["sources"])
        self.assertEqual(later["source_coverage"]["perp"], "RATE_LIMIT")
        self.assertEqual(self.calls, ["trades", "depth", "perp", "trades", "depth"])


class TickerRound(TestCase):
    def test_perpetual_receipt_is_confined_to_flow_and_survives_review_and_replay(self):
        current = paired()
        close = current["market"]["close_ms"]
        other = deepcopy(current)
        receipt = other["sources"].pop("perp")
        prior = session.first_round(session.frame(other), session.calculate)
        data = meeting(current)
        for a, b in zip(prior, data["opinions"], strict=True):
            self.assertEqual(a["agent_id"], b["agent_id"])
            if b["agent"] == "FLOW":
                self.assertEqual(b["input_ids"]["perp"], btc.identity(receipt))
                self.assertEqual(b["metrics"], dict(a["metrics"], perp=b["metrics"]["perp"]))
                self.assertEqual((b["status"], b["direction"]), ("PARTIAL", "WAIT"))
            else:
                for key in ("metrics", "input_ids", "evidence", "direction", "counter", "status"):
                    self.assertEqual(a[key], b[key], (key, a["agent"]))
        self.assertNotIn("perp", btc.ROLES["FLOW"].sources)
        original = btc.canonical(data)
        event = dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=data)
        events = [event]
        current.pop("sources")
        with patch.object(sources, "_fetch", side_effect=AssertionError):
            verdict = session.research(dict(action="review", agent="ALL", close_ms=close, source="BYBIT"),
                                       current, events)
            self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW":"MATCH"})
        self.assertEqual(btc.canonical(data), original)
        result, before = verdict["review"], review(prior)
        for key in ("votes", "decision", "shield_veto", "families", "entry_blocked"):
            self.assertEqual(result[key], before[key])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"])
        self.assertEqual(len(result["exchanges"]), len(before["exchanges"]))
        reply, = [r for r in result["exchanges"] if r["speaker"]=="FLOW" and r["target"]=="ATLAS"]
        for s in ("펀딩비율", "20.003 BTC", "5단계 호가", "취소", "정산 전"):
            self.assertIn(s, reply["text"])
        events.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        self.assertEqual(target(events[1], {1:event})["status"], "ELIGIBLE")
        shown = project(events, session.summary(events))["evidence"]["inputs"]["perp"]
        self.assertEqual((shown["status"], shown["count"], shown["id"]), ("READY", 1, btc.identity(receipt)))
        self.assertNotIn("funding_rate", shown)
        self.assertNotIn("perp", session.frame(current, events=events)["inputs"])
        # Even a self-consistent opinion ID cannot substitute a different receipt.
        broken = deepcopy(data)
        altered = next(r for r in broken["opinions"] if r["agent"] == "FLOW")
        altered["input_ids"]["perp"] = "a"*64
        altered["opinion_id"] = btc.identity({k:v for k,v in altered.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(broken, "FLOW", "펀딩비")
        del altered["input_ids"]["perp"]
        altered["opinion_id"] = btc.identity({k:v for k,v in altered.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "INCONSISTENT_EVIDENCE"):
            review(broken["opinions"])
        data["frame"]["inputs"]["perp"]["oi_btc"] = "222"
        self.assertFalse(project(events, session.summary(events)))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.verify_saved(data, ["FLOW"])

    def test_topics_are_separate_and_never_substituted_for_another_market(self):
        data = meeting(paired())
        def ask(t):
            return answer(data, "FLOW", t)["answer"]
        for text in ("비트코인 펀딩비 얼마야?", "BTC OI", "FLOW OI 값", "OI, funding rate", "표시가격과 지수가격 괴리",
                     "FLOW 지수가 대비 괴리율", "BTC 선물 마크 가격", "O.I.", "Bybit BTCUSDT 기준가"):
            self.assertEqual(route(text)["agent"], "FLOW")
            self.assertIn("+0.000683%", ask(text), text)
            self.assertIn("20.003 BTC", ask(text))
            self.assertNotIn("최우선 매수", ask(text))
        combined = ask("BTC 호가, 체결량, 펀딩비와 OI, 강제 청산 통계")
        for key in ("5단계 호가", "테이커 매수 50건", "+0.000683%", "20.003 BTC", "강제 청산 통계 자료가 없어"):
            self.assertIn(key, combined)
        for text in ("XRP 펀딩비", "OKX BTC 미결제약정", "코인베이스 OI", "오늘 내 계좌 펀딩비", "BTC 현물 OI",
                     "ETHUSDT funding rate", "어제 확정 펀딩비", "호가만", "체결 표본", "OKX와 종가 차이",
                     "FLOW XRP 기준가", "FLOW 바이낸스 마크 가격", "FLOW XRP O.I.", "빗썸 지수가", "ETH 괴리율",
                     "XRP 분석 근거", "FLOW BNB", "바이낸스 선물 수급 근거", "현물 분석 근거"):
            self.assertNotIn("+0.000683%", ask(text), text)
            self.assertNotIn("20.003 BTC", ask(text))
        self.assertEqual(route("지금 달러 지수가 어떻게 돼?")["agent"], "NOVA")
        self.assertIn("개인 지급액", ask("내 계좌에서 펀딩비 얼마나 차감됐어?"))
        self.assertIn("증감을 계산할 수 없습니다", ask("Bybit BTC 미결제약정 증가했어?"))
        self.assertIn("테이커 매수 50건", ask("체결 표본"))
        self.assertIn("5단계 호가", ask("호가만"))

    def test_future_or_disputed_ticker_is_removed_while_previous_evidence_survives(self):
        valid = paired()
        past = deepcopy(valid)
        past["sources"].pop("perp")
        previous = session.frame(past)
        for key, value in (("provider_ms", previous["asof_ms"]+1), ("received_ms", previous["asof_ms"]+1),
                           ("funding_rate", "0.55"), ("oi_value_usdt", "1999.00")):
            bad = deepcopy(valid)
            bad["sources"]["perp"][key] = value
            self.assertEqual(session.frame(bad), previous, key)
        valid["observations"]["bybit"]["chart_check"]["differences"] = 1
        self.assertFalse({"depth", "trades", "perp"} & session.frame(valid)["inputs"].keys())
        del past["sources"]["trades"]
        legacy = meeting(past)
        self.assertIn("자료가 없어", answer(legacy, "FLOW", "미결제약정")["answer"])
        self.assertIn("‘Bybit BTCUSDT 호가’를 물어보세요.", answer(legacy, "FLOW", "XRP 호가도 보여줘")["answer"])

    def test_ticker_without_book_includes_no_synthetic_depth(self):
        current = paired()
        del current["peers"]
        current["sources"] = dict(perp=current["sources"]["perp"])
        data = meeting(current)
        flow = next(r for r in data["opinions"] if r["agent"]=="FLOW")
        self.assertEqual(flow["input_ids"].keys(), {"bars", "perp"})
        reply = answer(data, "FLOW", "미결제약정과 호가는?")["answer"]
        self.assertIn("20.003 BTC", reply)
        self.assertIn("호가 차이 자료가 없어", reply)
        self.assertNotIn("최우선 매수", reply)
