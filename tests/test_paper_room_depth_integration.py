"""A post-close quote is FLOW evidence only, never an order or an extra vote."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team as btc, analysis_team_session as session
from agents.analysis_audit_score import target
from agents.analysis_depth import parse
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_depth import book
    from .test_paper_room_source_frame import sample, source
else:
    from test_paper_room_depth import book
    from test_paper_room_source_frame import sample, source


def observation(*, extras=True):
    data = source()
    close = data["market"]["close_ms"]
    raw = book()
    raw.update(time=close+5100)
    raw["result"].update(ts=close+5000, cts=close+4999)
    data["sources"] = sample(data) if extras else {}
    data["sources"]["depth"] = parse(raw, close+5200)
    return data


def meeting(current):
    close = current["market"]["close_ms"]
    return session.research(dict(action="research", agent="ALL", source="BYBIT", close_ms=close), current, [])


class DepthRound(TestCase):
    def test_only_flow_receives_the_book_without_extra_votes_or_execution_authority(self):
        current = observation()
        before = deepcopy(current)
        receipt = before["sources"].pop("depth")
        baseline = session.first_round(session.frame(before), session.calculate)
        data = meeting(current)
        for old, new in zip(baseline, data["opinions"], strict=True):
            self.assertEqual(new["agent_id"], old["agent_id"])
            if new["agent"] != "FLOW":
                for key in ("input_ids", "metrics", "direction", "evidence", "counter", "status"):
                    self.assertEqual(old[key], new[key], (key, old["agent"]))
                continue
            self.assertEqual(new["input_ids"]["depth"], btc.identity(receipt))
            self.assertEqual(new["metrics"], dict(old["metrics"], depth=new["metrics"]["depth"]))
            self.assertTrue({"prints", "depth", "peer"} <= new["metrics"].keys())
            self.assertEqual((new["status"], new["direction"]), ("PARTIAL", "WAIT"))
            self.assertNotIn("호가와 스프레드", new["missing"])
        self.assertNotIn("depth", btc.ROLES["FLOW"].sources)
        close = data["close_ms"]
        initial = dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=data)
        sequence = [initial]
        frozen = btc.canonical(data)
        current.pop("sources")
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            verdict = session.research(dict(action="review", agent="ALL", source="BYBIT", close_ms=close),
                                       current, sequence)
            self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW": "MATCH"})
        self.assertEqual(frozen, btc.canonical(data))
        result, prior = verdict["review"], review(baseline)
        for key in ("votes", "decision", "shield_veto", "families", "entry_blocked"):
            self.assertEqual(result[key], prior[key])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"])
        self.assertEqual(len(result["exchanges"]), len(prior["exchanges"]))
        turns = [r for r in result["exchanges"] if "FLOW" in (r["speaker"], r["target"])]
        self.assertEqual([r["speaker"] for r in turns[:2]], ["ATLAS", "FLOW"])
        self.assertIn("5단계 호가", turns[0]["text"])
        self.assertIn("잔량", turns[1]["text"])
        self.assertIn("취소", turns[1]["text"])
        sequence.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        self.assertEqual(target(sequence[1], {1: initial})["status"], "ELIGIBLE")
        ui = project(sequence, session.summary(sequence))["evidence"]["inputs"]["depth"]
        self.assertEqual((ui["count"], ui["status"], ui["id"]), (5, "READY", btc.identity(receipt)))
        self.assertNotIn("bids", ui)
        data["frame"]["inputs"]["depth"]["asks"][2][1] = "1"
        self.assertEqual(project(sequence, session.summary(sequence)), {})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.verify_saved(data, ["FLOW"])

    def test_mixed_topics_cite_the_correct_sample_and_keep_unknowns_explicit(self):
        data = meeting(observation())
        def ask(text):
            return answer(data, "FLOW", text)["answer"]
        question = "호가 잔량과 펀딩비 및 OI는?"
        self.assertEqual(route(question)["agent"], "FLOW")
        text = ask(question)
        self.assertIn("5단계 호가", text)
        self.assertIn("펀딩비·미결제약정 자료가 없어", text)
        self.assertEqual(route("BTC 스프레드")["agent"], "FLOW")
        self.assertIn("5단계 호가", ask("스프레드"))
        combined = ask("BTC 호가와 체결량")
        self.assertIn("Bybit BTCUSDT 무기한", combined)
        self.assertIn("테이커 매수 50건", combined)
        self.assertIn("최우선 매수", combined)
        self.assertIn("테이커 매수 50건", ask("체결 표본"))
        self.assertNotIn("5단계 호가", ask("체결 표본"))
        for query in ("OKX 호가", "이더리움 잔량과 호가", "SOLUSDT 오더북", "바이낸스 호가", "펀딩비와 OI",
                      "XRP 호가 보여줘", "빗썸 호가가 어때?", "코인베이스 매수 호가", "BTC 현물 호가", "ETH 스프레드"):
            self.assertNotIn("5단계 호가", ask(query))
            self.assertIn("자료가 없어", ask(query))
        peer = ask("OKX와 Bybit의 종가 차이는?")
        self.assertIn("OKX 대비", peer)
        self.assertNotIn("최우선 매수", peer)
        self.assertIn("개인 모의 원장", ask("개인 매수 체결과 호가 내역"))

    def test_no_book_on_disputed_stale_future_or_malformed_data(self):
        current = observation()
        close = current["market"]["close_ms"]
        old = deepcopy(current)
        old["sources"].pop("depth")
        for shift in (I, -I, 6000):
            report = deepcopy(current)
            for field in ("snapshot_ms", "provider_ms", "received_ms"):
                report["sources"]["depth"][field] += shift
            self.assertEqual(session.frame(report), session.frame(old))
        current["sources"]["depth"]["asks"][0][0] = "99.9"
        self.assertEqual(session.frame(current), session.frame(old))
        disputed = observation()
        disputed["observations"]["bybit"]["chart_check"]["differences"] = 1
        inputs = session.frame(disputed)["inputs"]
        self.assertFalse({"depth", "trades"} & inputs.keys())
        self.assertIn("macro", inputs)
        no_book = meeting(old)
        self.assertIn("자료가 없어", answer(no_book, "FLOW", "호가")["answer"])
        self.assertEqual(no_book["close_ms"], close)

    def test_book_alone_has_no_prints_and_is_not_inherited_by_a_later_frame(self):
        current = observation(extras=False)
        current.pop("peers")
        data = meeting(current)
        flow = next(row for row in data["opinions"] if row["agent"] == "FLOW")
        self.assertEqual(flow["input_ids"].keys(), {"bars", "depth"})
        self.assertIn("5단계 호가", answer(data, "FLOW", "호가")["answer"])
        self.assertIn("표본이 부족", answer(data, "FLOW", "체결 표본")["answer"])
        events = [dict(seq=1, kind="RESEARCH", created_ms=data["frame"]["asof_ms"], data=data)]
        current["sources"].clear()
        self.assertNotIn("depth", session.frame(current, events=events)["inputs"])
        self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW": "MATCH"})
