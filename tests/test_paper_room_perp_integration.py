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
from agents.analysis_prints import parse as parse_prints
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_review_memory import _append
    from .test_paper_room_team_controls import report
    from .test_paper_room_depth import book
    from .test_paper_room_depth_integration import meeting, observation
    from .test_paper_room_perp import ticker
    from .test_paper_room_prints import page
    from .test_paper_room_sources import CLOSE, prints, response, sample
else:
    from test_paper_room import candles
    from test_paper_room_review_memory import _append
    from test_paper_room_team_controls import report
    from test_paper_room_depth import book
    from test_paper_room_depth_integration import meeting, observation
    from test_paper_room_perp import ticker
    from test_paper_room_prints import page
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

    def test_poll_receipts_enter_the_current_frame_together(self):
        # Use poll's actual coverage header and the same completed BTC candle.
        data = self.collect(CLOSE)
        bars = candles(55)
        for i, row in enumerate(bars):
            row.update(timestamp_ms=CLOSE-(55-i)*I, open=100., high=100., low=100., close=100.)
        bars[-1]["volume"] = .003
        current = dict(report(bars), asof=self.now.isoformat(), **data)
        inputs = session.frame(current)["inputs"]
        self.assertEqual(set(data["sources"]), {"trades", "macro", "depth", "perp"})
        for key, receipt in data["sources"].items():
            self.assertEqual(data["source_coverage"][key], "READY")
            self.assertEqual(inputs[key], receipt)


class CoverageAdmission(TestCase):
    def setUp(self):
        self.current = paired()
        self.close = self.current["market"]["close_ms"]
        feeds = self.current["sources"]
        feeds["trades"] = parse_prints(page(), self.close+2000)
        feeds["treasury"] = dict(source="UST", date=feeds["macro"]["effective_date"],
                                 updated_ms=self.close, received_ms=self.close+3000,
                                 two_pct=4.85, ten_pct=5.07)
        self.feeds = set(feeds)
        self.coverage = dict.fromkeys(feeds, "READY")
        self.coverage.update(close_ms=self.close, collecting=False)

    def accepted(self, header):
        return self.feeds.intersection(session.frame(dict(self.current, source_coverage=header))["inputs"])

    def test_missing_optional_header_fields_remain_compatible_but_shared_conflicts_do_not(self):
        legacy = session.frame(self.current)
        self.assertEqual(self.feeds.intersection(legacy["inputs"]), self.feeds-{"treasury"})
        for header in ({}, {"perp": "READY"}, {"close_ms": self.close}, {"treasury": "READY"}):
            self.assertEqual(session.frame(dict(self.current, source_coverage=header)), legacy)
        self.assertEqual(self.accepted(self.coverage), self.feeds)
        for header in (None, [], "READY", dict(self.coverage, collecting=1),
                       *(dict(self.coverage, close_ms=c) for c in
                         (None, True, float(self.close), str(self.close), self.close-I, self.close+I))):
            with self.subTest(header=header):
                self.assertEqual(self.accepted(header), set())
        # Separate peers, ledger and BTC calculations survive a source conflict.
        invalid = dict(self.current, source_coverage=dict(self.coverage, close_ms=self.close-I))
        self.assertEqual(session.frame(invalid), session.frame(dict(self.current, sources={})))

    def test_only_explicit_non_ready_feeds_are_withheld_during_collection(self):
        for key in sorted(self.feeds):
            for value in ("COLLECTING", "WAITING", "FAILED", "EXPIRED", "INVALID", "RATE_LIMIT",
                          "EMPTY", "ready", None, False, [], {}):
                with self.subTest(key=key, status=value):
                    header = dict(self.coverage, collecting=value=="COLLECTING", **{key:value})
                    self.assertEqual(self.accepted(header), self.feeds-{key})
        self.assertEqual(self.accepted(dict(depth="WAITING", collecting=True)),
                         self.feeds-{"treasury", "depth"})
        for origin in ("PRE_CLOSE", "UNKNOWN", None):
            self.assertEqual(self.accepted(dict(self.coverage, trades_origin=origin)), self.feeds-{"trades"})

    def test_conflicting_new_snapshot_does_not_reuse_prices_or_rewrite_stored_evidence(self):
        events = []
        _append(events, self.current, "research")
        original = btc.canonical(events)
        expected = project(events, session.summary(events))["evidence"]["inputs"]
        for key in ("depth", "trades", "perp"):
            self.assertIn(key, expected)
        later = dict(self.current, source_coverage=dict(self.coverage, trades="INVALID",
                                                       perp="FAILED", depth="RATE_LIMIT"))
        self.assertEqual(self.feeds.intersection(session.frame(later, events=events)["inputs"]),
                         {"macro", "treasury"})
        _append(events, later, "review")
        self.assertEqual(btc.canonical(events[:1]), original)
        self.assertEqual(project(events, session.summary(events))["evidence"]["inputs"], expected)
        _append(events, later, "research")
        self.assertEqual(self.feeds.intersection(project(events, session.summary(events))["evidence"]["inputs"]),
                         {"macro", "treasury"})
        self.assertFalse(events[1]["data"]["review"]["orders_enabled"])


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


def regular(n, *, previous=False):
    market = report(candles(n))
    end = market["market"]["close_ms"]
    raw = ticker(end)
    if previous:
        raw["time"] += 5500
        raw["result"]["list"][0].update(openInterest="20.000", openInterestValue="1998.00")
    market["sources"] = dict(perp=parse(raw, raw["time"]+100))
    return market


def specialist(data, name="FLOW"):
    return next(o for o in data["opinions"] if o["agent"] == name)


class BasisChange(TestCase):
    question = "직전 관측 대비 괴리율 변화"

    def quotes(self, before="100", after="99.9", n=69):
        events = []
        a, b = regular(n-1, previous=True), regular(n)
        a["sources"]["perp"]["index_price"] = before
        b["sources"]["perp"]["index_price"] = after
        _append(events, a, "research", "review")
        _append(events, b, "revise", "review")
        return events

    def test_two_index_denominators_signed_basis_and_actual_observation_interval(self):
        events = self.quotes()
        original = btc.canonical(events)
        data = events[2]["data"]
        with patch.object(sources, "_fetch", side_effect=AssertionError):
            for q in (self.question, "Bybit BTCUSDT 무기한 직전 관측 대비 표시가격과 지수가격의 괴리율 증감은?",
                      "FLOW에게 직전 관측 대비 BTC 괴리율 변화 알려줘"):
                self.assertEqual(route(q), dict(view="BRIEF", agent="FLOW", task="ASK"))
                result = answer(data, "FLOW", q, review=events[3]["data"]["review"])
                self.assertEqual(result["reference"], specialist(data)["opinion_id"])
                for fragment in ("직전 분석 #1", "12:55:07.000 KST · 표시가격 99.9 USDT · 지수가격 100 USDT · -10 bp",
                                 "13:00:01.500 KST · 표시가격 99.9 USDT · 지수가격 99.9 USDT · +0 bp",
                                 "실제 관측 간격 294.500초", "괴리율 증감 +10 bp"):
                    self.assertIn(fragment, result["answer"])
                self.assertNotIn("%", result["answer"])
                self.assertNotIn("0.003 BTC", result["answer"])
        self.assertEqual(original, btc.canonical(events))

    def test_signed_changes_and_settlement_boundary(self):
        for before, after, delta in (("100", "100", "+0"), ("100", "90", "+1110"), ("90", "100", "-1110")):
            data = self.quotes(before, after)[2]["data"]
            self.assertIn(f"괴리율 증감 {delta} bp", answer(data, "FLOW", self.question)["answer"])
        # The two instantaneous prices still exist on either side of the
        # scheduled funding boundary. This does not join two funding periods.
        data = self.quotes(n=117)[2]["data"]
        body = answer(data, "FLOW", self.question)["answer"]
        self.assertIn("괴리율 증감 +10 bp", body)
        self.assertIn("예정 정산 시각이 지났습니다", body)
        self.assertIn("정산 예정 시각이 달라", answer(data, "FLOW", "직전 관측 대비 펀딩비율 변화")["answer"])

    def test_unpaired_mixed_or_wrong_scope_has_no_numbers(self):
        events = self.quotes()
        missing = answer(events[0]["data"], "FLOW", self.question)["answer"]
        self.assertIn("연속된 두 마감", missing)
        self.assertNotIn(" bp", missing)
        data = events[2]["data"]
        for q in ("ETH 괴리율 변화", "OKX BTC 괴리율 변화", "BTC 현물 괴리율 변화",
                  "어제 괴리율 변화", "5분 전 괴리율 변화", "1시간 괴리율 차이", "괴리율 변화율",
                  "괴리율과 OI 증감", "호가와 괴리율 변화", "펀딩비율과 괴리율 변화"):
            body = answer(data, "FLOW", q)["answer"]
            self.assertNotIn("bp", body, q)
            self.assertNotIn("%", body, q)
            self.assertNotIn("0.003 BTC", body, q)

    def test_preserve_legacy_consult_and_new_reference_after_reload(self):
        events = self.quotes()
        data = events[2]["data"]
        request = dict(action="consult", source="BYBIT", close_ms=data["close_ms"], agent="FLOW",
                       question=self.question)
        reference = specialist(data)["opinion_id"]
        prior = "FLOW 규칙 기반 답변 · 표시가격과 지수가격의 두 시점 간 증감은 확인할 수 없습니다. 의견 ID " + reference
        legacy = dict(agent="FLOW", source="BYBIT", close_ms=data["close_ms"], asof=data["asof"], initial_seq=3,
                      question=self.question, answer=prior, reference=reference)
        stamp = events[-1]["created_ms"]
        events.append(dict(kind="CONSULT", seq=5, created_ms=stamp+1, data=legacy))
        newer = session.research(request, None, events)
        events.append(dict(kind="CONSULT", seq=6, created_ms=stamp+2, data=newer))
        first, second = session.summary(json.loads(btc.canonical(events)))["questions"]
        self.assertEqual(first["answer"], prior)
        self.assertEqual(first["reference"], second["reference"])
        self.assertIn("괴리율 증감 +10 bp", second["answer"])


class FundingChange(TestCase):
    question = "직전 관측 대비 펀딩비율 변화"

    def quotes(self, before="0.00001", after="0.00000683", n=69):
        events = []
        a, b = regular(n-1, previous=True), regular(n)
        a["sources"]["perp"]["funding_rate"] = before
        b["sources"]["perp"]["funding_rate"] = after
        _append(events, a, "research", "review")
        _append(events, b, "revise", "review")
        return events

    def test_exact_percentage_points_from_saved_quotes_only(self):
        events = self.quotes()
        original = btc.canonical(events)
        data = events[2]["data"]
        with patch.object(sources, "_fetch", side_effect=AssertionError):
            for question in (self.question, "Bybit BTCUSDT 무기한 직전 관측 대비 펀딩비율 변화는?",
                             "FLOW에게 직전 관측 대비 BTC 펀딩률 증감 알려줘"):
                self.assertEqual(route(question)["agent"], "FLOW")
                reply = answer(data, "FLOW", question, review=events[3]["data"]["review"])
                self.assertEqual(reply["reference"], specialist(data)["opinion_id"])
                for token in ("직전 분석 #1", "12:55:07.000 KST +0.001%", "13:00:01.500 KST +0.000683%",
                              "정산 예정 2023-11-15 17:00:00.000 KST", "294.500초", "펀딩비율 증감 -0.000317%p",
                              "확정 펀딩비나 개인 정산액은 확인할 수 없습니다"):
                    self.assertIn(token, reply["answer"])
                self.assertNotIn("0.003 BTC", reply["answer"])
        self.assertEqual(original, btc.canonical(events))

    def test_zero_and_sign_crossing_do_not_use_relative_returns(self):
        for before, after, delta in (("0", "0", "+0"), ("-0.00000001", "0.00000002", "+0.000003")):
            data = self.quotes(before, after)[2]["data"]
            self.assertIn(f"펀딩비율 증감 {delta}%p", answer(data, "FLOW", self.question)["answer"])

    def test_do_not_substitute_oi_or_cross_contract_time_and_settlement_boundaries(self):
        events = self.quotes()
        first = answer(events[0]["data"], "FLOW", self.question)["answer"]
        self.assertIn("연속된 두 마감", first)
        self.assertNotIn("%", first)
        boundary = self.quotes(n=117)[2]["data"]
        self.assertIn("oi_change", specialist(boundary)["metrics"])
        result = answer(boundary, "FLOW", self.question)["answer"]
        self.assertIn("정산 예정 시각이 달라", result)
        self.assertNotIn("%", result)
        for q in ("OKX 펀딩비율 변화", "ETHUSDT 펀딩비율 변화", "BTC 현물 펀딩비율 변화", "내 계좌 펀딩비율 변화",
                  "확정 펀딩비율 변화", "5분 전 펀딩비율 변화", "1시간 펀딩비율 차이", "펀딩비율 변화율",
                  "펀딩비율과 OI 변화", "펀딩비율 변화와 기준가", "호가와 펀딩비율 증감", "펀딩비율 추이"):
            result = answer(events[2]["data"], "FLOW", q)["answer"]
            self.assertNotIn("%", result, q)
            self.assertNotIn("0.003 BTC", result, q)

    def test_recheck_timestamps_and_full_flow_evidence(self):
        saved = self.quotes()[2]["data"]
        for altered in ("prior", "current", "asof", "vote"):
            data = deepcopy(saved)
            inputs = data["frame"]["inputs"]
            if altered == "prior":
                inputs["oi_change"]["receipt"]["funding_rate"] = "0.00002"
            elif altered == "current":
                inputs["perp"]["received_ms"] += I
            elif altered == "asof":
                data["asof"] = "2023-11-15T04:00:11+00:00"
            else:
                flow = specialist(data)
                flow["summary"] = "altered"
                flow["opinion_id"] = btc.identity({k:v for k,v in flow.items() if k != "opinion_id"})
            for question in (self.question, BasisChange.question):
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH", msg=altered):
                    answer(data, "FLOW", question)


class AdjacentQuotes(TestCase):
    def setUp(self):
        self.events = []
        self.a, self.b = regular(68, previous=True), regular(69)
        _append(self.events, self.a, "research", "review")

    def test_commit_before_close_evidence_and_recomputation_after_revise(self):
        original = btc.canonical(self.events)
        one = session.first_round(session.frame(self.b), session.calculate)
        _append(self.events, self.b, "revise", "review")
        self.assertEqual(original, btc.canonical(self.events[:2]))
        data = self.events[2]["data"]
        item = data["frame"]["inputs"]["oi_change"]
        self.assertEqual(set(item), {"previous_seq", "close_ms", "asof_ms", "created_ms", "receipt"})
        self.assertEqual(item["receipt"], self.a["sources"]["perp"])
        self.assertEqual(item["previous_seq"], 1)
        self.assertEqual(item["created_ms"], self.events[0]["created_ms"])
        for row, old in zip(data["opinions"], one, strict=True):
            self.assertEqual(row["agent_id"], old["agent_id"])
            if row["agent"] == "FLOW":
                self.assertEqual(row["input_ids"]["oi_change"], btc.identity(item))
                continue
            for field in ("input_ids", "direction", "evidence", "metrics", "status", "counter"):
                self.assertEqual(row[field], old[field], (field, row["agent"]))
        actual = specialist(data)
        self.assertEqual((actual["direction"], actual["status"]), ("WAIT", "PARTIAL"))
        change = actual["metrics"]["oi_change"]
        self.assertEqual((change["delta_btc"], change["delta_pct"], change["elapsed_ms"]), (.003, .015, 294500))
        after, before = self.events[-1]["data"]["review"], review(one)
        for key in ("decision", "votes", "families", "shield_veto", "entry_blocked"):
            self.assertEqual(after[key], before[key], key)
        self.assertFalse(after["orders_enabled"] or after["used_for_book"])
        response, = [r for r in after["exchanges"] if r["speaker"] == "FLOW"]
        self.assertEqual(response["reference"], actual["opinion_id"])
        for token in ("+0.003 BTC", "294.500초", "직전 분석 #1"):
            self.assertIn(token, response["text"])
        shown = project(self.events, session.summary(self.events))["evidence"]["inputs"]["oi_change"]
        self.assertEqual((shown["status"], shown["id"], shown["count"]), ("READY", btc.identity(item), 1))
        self.assertNotIn("receipt", shown)
        self.assertEqual(target(self.events[-1], {e["seq"]:e for e in self.events[:-1]})["status"], "ELIGIBLE")
        self.a["sources"].clear()
        self.b["sources"].clear()
        with patch.object(sources, "_fetch", side_effect=AssertionError):
            self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW": "MATCH"})

    def test_latest_prior_revised_round_and_no_recursive_history(self):
        _append(self.events, self.b, "revise", "review", "finish")
        third = regular(70)
        _append(self.events, third, "research", "review")
        data = self.events[-2]["data"]
        previous = data["frame"]["inputs"]["oi_change"]
        self.assertEqual(previous["previous_seq"], 3)
        self.assertEqual(previous["receipt"], self.b["sources"]["perp"])
        self.assertNotIn("oi_change", btc.canonical(previous))
        self.assertEqual(specialist(data)["metrics"]["oi_change"]["delta_btc"], 0)
        self.assertIn("oi_change", project(self.events, session.summary(self.events))["evidence"]["inputs"])

    def test_owner_journal_only_and_no_future_or_stale_link(self):
        other = session.frame(self.b)
        self.b["sources"]["oi_change"] = self.events[0]["data"]
        self.assertEqual(other, session.frame(self.b))
        self.assertNotIn("oi_change", session.frame(regular(70), events=self.events)["inputs"])
        self.assertNotIn("oi_change", session.frame(self.a, events=self.events)["inputs"])
        close = other["close_ms"]
        for stamp in (close, close+1, self.events[0]["created_ms"]-1, False):
            altered = deepcopy(self.events[:1])
            altered[0]["created_ms"] = stamp
            self.assertEqual(session.frame(self.b, events=altered), other)
        self.events[0]["created_ms"] = close-1
        self.assertIn("oi_change", session.frame(self.b, events=self.events[:1])["inputs"])
        self.b["sources"].clear()
        self.assertNotIn("oi_change", session.frame(self.b, events=self.events)["inputs"])

    def test_reject_modified_history_without_losing_current_quote(self):
        for key in ("seq", "clock", "receipt", "metric", "overlap", "substitution"):
            first = deepcopy(self.events[:1])
            data = first[0]["data"]
            if key == "seq":
                first[0]["seq"] = 2
            elif key == "clock":
                data["asof"] = self.b["asof"]
            elif key == "receipt":
                data["frame"]["inputs"]["perp"]["oi_btc"] = "999"
            elif key == "overlap":
                changed = deepcopy(self.a["market"]["bars"])
                changed[-2]["volume"] += 1
                altered = dict(report(changed), sources=self.a["sources"])
                first = []
                _append(first, altered, "research")
            else:
                flow = specialist(data)
                flow["metrics"]["perp"]["oi_btc"] = 900
                if key == "substitution":
                    flow["opinion_id"] = btc.identity({k:v for k,v in flow.items() if k != "opinion_id"})
            self.assertEqual(session.frame(self.b, events=first), session.frame(self.b), key)

    def test_display_and_answers_check_computed_change_not_just_reissued_opinion_id(self):
        _append(self.events, self.b, "revise")
        for field in ("value", "citation", "link"):
            events = deepcopy(self.events)
            data = events[-1]["data"]
            row = specialist(data)
            if field == "value":
                row["metrics"]["oi_change"]["delta_btc"] = 999.
            elif field == "citation":
                row["evidence"][-1] = "altered"
            else:
                events[0]["created_ms"] += 1
            row["opinion_id"] = btc.identity({k:v for k,v in row.items() if k != "opinion_id"})
            self.assertFalse(project(events, session.summary(events)), field)
            if field != "link":
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    answer(data, "FLOW", "OI 변화")

    def test_direct_questions_have_market_period_and_input_scope(self):
        _append(self.events, self.b, "revise", "review")
        data = self.events[2]["data"]
        for text in ("미결제약정이 얼마나 늘었어?", "직전 관측 대비 BTC OI 증감률은?", "미결제약정 변화 알려줘",
                     "직전 5분봉 미결제약정 변화", "Bybit BTCUSDT 미결제약정 증감"):
            self.assertEqual(route(text)["agent"], "FLOW", text)
            answer_text = answer(data, "FLOW", text)["answer"]
            for token in ("직전 분석 #1", "+0.003 BTC", "+0.015%", "294.500초"):
                self.assertIn(token, answer_text, text)
        for text in ("어제 OI 변화", "1시간 OI 변화", "5분 전 OI 증감", "ETH OI 변화", "바이낸스 OI 증감",
                     "OKX OI 변화", "펀딩비율 추이", "펀딩비와 미결제약정 증감"):
            self.assertNotIn("0.003 BTC", answer(data, "FLOW", text)["answer"], text)
        for key in ("perp", "oi_change"):
            altered = deepcopy(data)
            row = specialist(altered)
            del row["input_ids"][key]
            row["opinion_id"] = btc.identity({k:v for k,v in row.items() if k != "opinion_id"})
            with self.assertRaisesRegex(ValueError, "INCONSISTENT_EVIDENCE"):
                review(altered["opinions"])
        data["frame"]["inputs"]["oi_change"]["receipt"]["oi_btc"] = "7"
        self.assertFalse(project(self.events, session.summary(self.events)))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "FLOW", "OI 변화")
