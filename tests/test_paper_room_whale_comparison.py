"""Two independent WHALE samples from synthetic, owner-scoped meetings only."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as peer, analysis_team_dialogue as dialogue, analysis_team_session as session
from agents.analysis_committee_direction import History
from agents.analysis_prints import confirm, parse, split_page
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_prints import CLOSE, page
    from .test_paper_room_review_memory import _append
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
    from .test_paper_room_whale_share import whale
else:
    from test_paper_room_prints import CLOSE, page
    from test_paper_room_review_memory import _append
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report
    from test_paper_room_whale_share import whale


QUESTION = "WHALE에게 직전 5분봉과 이번 5분봉의 체결 크기 분포를 비교해줘."


def market(offset, count=100, *, before=False, size=None, conflict=False):
    bars = flat()
    for step in range(offset):
        bars.append(dict(bars[-1], timestamp_ms=CLOSE + step*I))
    if conflict:
        bars[-2]["volume"] += 1
    current = report(bars)
    if count:
        close = current["market"]["close_ms"]
        raw = page(count)
        for item in raw["result"]["list"]:
            item["time"] = str(int(item["time"]) + offset*I)
            if size:
                item["size"] = size
        if before:
            _, active = split_page(dict(raw, time=close-1), close-1)
            receipt = confirm(active, close, close+1000, close+2000)
        else:
            receipt = parse(dict(raw, time=close+1000), close+2000)
        current["sources"] = dict(trades=receipt)
    return current


def journal(*reports):
    events = []
    for current in reports:
        _append(events, current, "research")
    return events


def request(seq, question=QUESTION):
    return dict(round_seq=seq, task="ASK", agent="WHALE", question=question, reply_seq=0)


def ask(events, question=QUESTION):
    return dialogue.prepare(request(len(events), question), events)["replies"][0]["answer"]


class WhaleComparison(TestCase):
    def test_ask_and_consult_cite_selected_round_and_exact_prior_before_review(self):
        self.assertEqual(route(QUESTION), dict(view="BRIEF", task="ASK", agent="WHALE"))
        events = journal(market(0, before=True), market(1, 200))
        before = canonical(events)
        saved = dialogue.prepare(request(2), events)
        result, = saved["replies"]
        consulted = session.research(dict(action="consult", agent="WHALE", source="BYBIT",
                                          close_ms=CLOSE+I, question=QUESTION), None, events)
        self.assertEqual(result["answer"], consulted["answer"])
        self.assertEqual(result["reference"], whale(events[1]["data"])["opinion_id"])
        self.assertEqual(result["status"], "PARTIAL")
        for fact in ("분석 #1", "분석 #2", "2023-11-15 11:50 마감 · 100건", "11:49:59.900~11:49:59.999",
                     "마감 전 수신 후 대조", "11:55 마감 · 200건", "마감 후 수신", "KST",
                     "중앙값 0.0505 → 0.1005 BTC (+0.05 BTC)", "99백분위 0.099 → 0.198 BTC (+0.099 BTC)",
                     "최대 0.1 → 0.2 BTC (+0.1 BTC)", "부분 표본", "매매 의도", whale(events[0]["data"])["opinion_id"]):
            self.assertIn(fact, result["answer"])
        self.assertEqual(before, canonical(events))
        events.append(dict(seq=3, kind="BRIEF", created_ms=events[1]["created_ms"], data=saved))
        _append(events, market(2), "research")
        self.assertIn("(-0.05 BTC)", ask(events))
        self.assertEqual(dialogue.prepare(request(2), events), saved)
        self.assertEqual(dialogue.summary(events)["items"][0]["replies"], [result])
        self.assertIn("보류", dialogue.prepare(request(1), events)["replies"][0]["answer"])

    def test_revise_and_exact_decimal_ties(self):
        events = []
        _append(events, market(0, size="0.000000000001"), "research", "review")
        _append(events, market(1, size="0.000000000001"), "revise")
        reply = ask(events)
        self.assertIn("분석 #1", reply)
        self.assertIn("분석 #3", reply)
        self.assertIn("0.000000000001 → 0.000000000001 BTC", reply)
        self.assertEqual(reply.count("(동일)"), 3)

    def test_missing_short_late_or_superseded_previous_sample_never_falls_back(self):
        first, second = market(0), market(1)
        legacy = market(0)
        for key in ("min_price", "max_price"):
            del legacy["sources"]["trades"][key]
        for reports in ((first, market(1, 99)), (market(0, 99), second),
                        (first, market(2)), (legacy, second),
                        (first, market(0, 0), second)):
            with self.subTest(count=len(reports)):
                reply = ask(journal(*reports))
                self.assertIn("보류", reply)
                self.assertNotIn("BTC (", reply)
        events = journal(first, second)
        events[0]["created_ms"] = CLOSE + I
        self.assertIn("보류", ask(events))
        self.assertIn("보류", answer(events[1]["data"], "WHALE", QUESTION)["answer"])

    def test_conflicting_overlap_or_changed_prior_citation_rejected(self):
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            ask(journal(market(0), market(1, conflict=True)))
        events = journal(market(0), market(1))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(deepcopy(events[1]["data"]), "WHALE", QUESTION, history=History(events, 2))
        earlier = whale(events[0]["data"])
        earlier["evidence"] = ["임의로 바꾼 이전 발언"]
        earlier["opinion_id"] = identity({k: v for k, v in earlier.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            ask(events)

    def test_latest_prior_whale_failure_is_not_replaced_by_a_flow_sample(self):
        def worker(obs):
            if obs["agent"] == "WHALE":
                raise RuntimeError("private worker detail")
            return peer.calculate(obs)

        first = market(0)
        events = journal(first)
        with patch.object(session, "first_round", lambda frozen: peer.first_round(frozen, worker)):
            failed = session.research(dict(agent="ALL", source="BYBIT", close_ms=CLOSE,
                                           action="research"), first, events)
        self.assertEqual(whale(failed)["status"], "ERROR")
        events.append(dict(seq=2, kind="RESEARCH", created_ms=events[0]["created_ms"], data=failed))
        _append(events, market(1), "research")
        reply = ask(events)
        self.assertIn("보류", reply)
        self.assertNotIn("중앙값", reply)
        self.assertNotIn("private worker detail", reply)

    def test_unsupported_scopes_and_prior_single_sample_answer(self):
        events = journal(market(0), market(1))
        for q in ("ETH " + QUESTION, "OKX " + QUESTION, QUESTION.replace("5분", "15분"),
                  QUESTION + " 주문해줘.", QUESTION.replace("이번", "어제")):
            with self.subTest(q=q):
                reply = ask(events, q)
                self.assertIn("비교할 수 없습니다", reply)
                self.assertNotIn("중앙값", reply)
        self.assertIn("99백분위", ask(events, "이번 5분봉의 체결 크기 분포는?"))
        self.assertIn("0.505%", ask(events, "5분봉 거래량 중 체결 표본 비중은?"))
