"""Owner-scoped reads of synthetic, archived BTC network observations."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as peer, analysis_team_dialogue as dialogue, analysis_team_session as session
from agents.analysis_committee_direction import History
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_chain_delta import pair
    from .test_paper_room_peer_frame import source
    from .test_paper_room_prints import CLOSE
    from .test_paper_room_review_memory import _append
    from .test_paper_room_whale_comparison import QUESTION as PRINTS, ask, journal, market, request
    from .test_paper_room_whale_share import whale
else:
    from test_paper_room_chain_delta import pair
    from test_paper_room_peer_frame import source
    from test_paper_room_prints import CLOSE
    from test_paper_room_review_memory import _append
    from test_paper_room_whale_comparison import QUESTION as PRINTS, ask, journal, market, request
    from test_paper_room_whale_share import whale


QUESTION = "직전 5분봉과 이번 5분봉의 BTC 블록을 비교해줘"
HELD = "직전 5분봉과 이번 5분봉의 BTC 블록 비교를 보류합니다."


def observations(count=2, *, prints=False, conflict=False):
    result = []
    for i, receipt in enumerate(pair(CLOSE+I+4001, count)):
        report = market(i, (100+i*100) if prints else 0, conflict=bool(i and conflict))
        report.setdefault("sources", {})["onchain"] = receipt
        report["source_coverage"] = dict(close_ms=CLOSE+i*I, onchain="READY")
        result.append(report)
    return result


class SavedBlocks(TestCase):
    def test_two_original_citations_receipt_times_and_only_new_block_totals(self):
        events = journal(*observations())
        before = canonical(events)
        self.assertEqual(route(QUESTION), dict(view="BRIEF", task="ASK", agent="WHALE"))
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            saved = dialogue.prepare(request(2, QUESTION), events)
            consult = session.research(dict(action="consult", agent="WHALE", source="BYBIT",
                                            close_ms=CLOSE+I, question=QUESTION), None, events)
        result, = saved["replies"]
        self.assertEqual(result["answer"], consult["answer"])
        self.assertEqual(result["reference"], whale(events[1]["data"])["opinion_id"])
        for fact in ("mempool.space BTC 블록", "직전 → 이번 (KST)", "분석 #1 · 2023-11-15 11:50 마감",
                     "분석 #2 · 2023-11-15 11:55 마감", "서버 수신 11:50:04.001", "서버 수신 11:55:04.001",
                     "분석 기준 11:55:10.000", "블록 899995~900000", "블록 899997~900002",
                     "공통 4개 · 새로 관측한 블록 2개 · 표본에서 빠진 블록 2개", "900001~900002만 합산",
                     "거래 403건", "수수료 40,003 sat", "출력액 16,000,000,003 sat", "거스름돈",
                     "5분간의 거래량", "의도는 알 수 없습니다", whale(events[0]["data"])["opinion_id"],
                     result["reference"]):
            self.assertIn(fact, result["answer"])
        self.assertEqual(before, canonical(events))
        events.append(dict(seq=3, kind="BRIEF", created_ms=events[-1]["created_ms"], data=saved))
        _append(events, market(2, 0), "research")
        self.assertEqual(dialogue.prepare(request(2, QUESTION), events), saved)
        self.assertEqual(dialogue.summary(events)["items"][0]["replies"], [result])
        self.assertIn(HELD, dialogue.prepare(request(1, QUESTION), events)["replies"][0]["answer"])

    def test_revised_mixed_round_preserves_prints_and_verifies_selected_opinion(self):
        first, second = observations(1, prints=True)
        events = []
        _append(events, first, "research", "review")
        _append(events, second, "revise")
        for q in ("WHALE에게 이전 5분봉 대비 현재 5분봉 비트코인의 블록 집계를 비교해주세요.",
                  "BTC 직전 5분봉과 이번 5분봉 블록 비교"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="WHALE", task="ASK"))
            self.assertIn("거래 201건", ask(events, q))
        prompt = QUESTION.replace("비교", "검산")
        self.assertEqual(route(prompt), dict(view="BRIEF", agent="WHALE", task="VERIFY"))
        result, = dialogue.prepare(dict(request(3, prompt), task="VERIFY"), events)["replies"]
        self.assertEqual(result["verification"], "MATCH")
        for fact in ("검산 대상은 선택한 회차", "분석 #1", "분석 #3", "900001만 합산"):
            self.assertIn(fact, result["answer"])
        self.assertNotIn("99백분위", result["answer"])
        self.assertIn("99백분위 0.099 → 0.198 BTC", ask(events, PRINTS))
        self.assertNotIn("sat", ask(events, PRINTS))
        self.assertNotIn("새로 관측", ask(events, "BTC 블록 집계"))

    def test_no_new_block_never_implies_zero_transactions(self):
        reply = ask(journal(*observations(0)), QUESTION)
        self.assertIn("공통 6개 · 새로 관측한 블록 0개", reply)
        self.assertIn("네트워크 거래가 없었다는 뜻은 아닙니다", reply)
        for term in ("거래 0건", "0 sat", "None"):
            self.assertNotIn(term, reply)

    def test_missing_late_skipped_or_superseded_never_substitutes_another_sample(self):
        first, second = observations()
        for reports in ((first,), (market(0), second), (first, market(1)), (first, market(0), second)):
            self.assertIn(HELD, ask(journal(*reports), QUESTION))
        late = journal(first, second)
        self.assertIn(HELD, answer(late[-1]["data"], "WHALE", QUESTION)["answer"])
        for i in (0, 1):
            events = deepcopy(late)
            events[i]["created_ms"] = CLOSE+(i+1)*I
            self.assertIn(HELD, ask(events, QUESTION))
        third = market(2, 0)
        third.update(sources=dict(onchain=pair(CLOSE+2*I+4001)[1]),
                     source_coverage=dict(close_ms=CLOSE+2*I, onchain="READY"))
        self.assertIn(HELD, ask(journal(first, third), QUESTION))

    def test_worker_failure_never_uses_uninterpreted_inputs_or_an_older_result(self):
        def worker(obs):
            if obs["agent"] == "WHALE":
                raise RuntimeError("private worker detail")
            return peer.calculate(obs)

        first, second = observations()
        events = journal(first, first, second)
        for i in (1, 2):
            data = events[i]["data"]
            data["opinions"] = peer.first_round(data["frame"], worker)
            self.assertEqual(whale(data)["status"], "ERROR")
            reply = ask(events, QUESTION)
            self.assertIn(HELD if i == 1 else "판단을 보류", reply)
            self.assertNotIn("private worker detail", reply)
            self.assertNotIn("sat", reply)

    def test_unlinked_windows_with_valid_individual_snapshots_are_withheld(self):
        first, second = observations()
        second["sources"]["onchain"]["blocks"][-1]["fees_sat"] += 1
        for reports in ((first, second), observations(7)):
            result = ask(journal(*reports), QUESTION)
            self.assertIn("공통 기록이나 블록 연결", result)
            self.assertNotIn("sat", result)

    def test_detached_or_tampered_records_rejected(self):
        original = journal(*observations())
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(deepcopy(original[1]["data"]), "WHALE", QUESTION, history=History(original, 2))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            ask(journal(*observations(conflict=True)), QUESTION)
        for i in (0, 1):
            for kind in ("citation", "input", "order"):
                events = deepcopy(original)
                data = events[i]["data"]
                if kind == "citation":
                    row = whale(data)
                    row["evidence"][-1] += " 확인"
                    row["opinion_id"] = identity({k:v for k,v in row.items() if k != "opinion_id"})
                elif kind == "input":
                    data["frame"]["inputs"]["onchain"]["received_ms"] += 1
                else:
                    events[i]["seq"] += 1
                with self.subTest(i=i, kind=kind), self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    answer(events[1]["data"], "WHALE", QUESTION, history=History(events, 2))

    def test_block_context_keeps_explicit_followup_tasks(self):
        for suffix, task in (
            ("수수료 변화에서 누락 자료는?", "GAPS"),
            ("변화 무효 조건", "CONDITIONS"),
            ("변화 반대 의견만", "COUNTER"),
            ("변화 검산", "VERIFY"),
        ):
            with self.subTest(suffix=suffix):
                self.assertEqual(route("WHALE BTC 블록 " + suffix),
                                 dict(view="BRIEF", agent="WHALE", task=task))

    def test_mixed_block_requests_never_substitute_a_saved_venue_or_symbol_comparison(self):
        events = journal(source())
        data = events[0]["data"]
        self.assertIn("+101.01bp", answer(data, "FLOW", "OKX와 Bybit 종가 차이")["answer"])
        for question in ("OKX " + QUESTION, QUESTION + ", OKX 기준", "ETH " + QUESTION,
                         "OKX " + QUESTION.replace("BTC", "비트코인").replace("비교", "검산")):
            with self.subTest(question=question):
                routed = route(question)
                task = "VERIFY" if "검산" in question else "ASK"
                self.assertEqual(routed, dict(view="BRIEF", agent="WHALE", task=task))
                body = dict(request(1, question), agent=routed["agent"], task=routed["task"])
                reply = dialogue.prepare(body, events)["replies"][0]["answer"]
                self.assertIn("확인할 수 없습니다", reply)
                self.assertNotIn("101.01bp", reply)
                self.assertNotIn("sat", reply)
        self.assertEqual(route("OKX BTC 블록 거래 제외 일반 체결 비교")["agent"], "FLOW")
        self.assertEqual(route("QUANT에게 " + QUESTION)["agent"], "QUANT")
        self.assertEqual(route("OKX " + QUESTION + " 주문해줘"), dict(view="LOCKED"))

    def test_unsupported_scope_cannot_claim_a_block_delta_or_quote_prints(self):
        events = journal(*observations(prints=True))
        for q in ("ETH " + QUESTION, QUESTION.replace("5분", "15분"), QUESTION.replace("이번", "어제"),
                  "OKX " + QUESTION, QUESTION + " 주문해줘", QUESTION.replace("블록", "블록 거래량")):
            with self.subTest(q=q):
                reply = ask(events, q)
                self.assertIn("확인할 수 없습니다", reply)
                self.assertNotIn("99백분위", reply)
                self.assertNotIn("sat", reply)
        self.assertEqual(route(QUESTION+" 주문해줘"), dict(view="LOCKED"))
