"""Owner questions on one immutable five-level snapshot, using local fixtures."""
from copy import deepcopy
from fractions import Fraction
from unittest import TestCase

from agents import analysis_peer_frame as peer, analysis_team_dialogue as dialogue
from agents import analysis_team_session as session
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route

if __package__:
    from .test_paper_room_depth_integration import observation
    from .test_paper_room_review_memory import _append
else:
    from test_paper_room_depth_integration import observation
    from test_paper_room_review_memory import _append


QUESTION = "5단계 호가에서 1 BTC 매수·매도 평균가는?"


def ask(data, question=QUESTION):
    return answer(data, "FLOW", question)["answer"]


def flow(data):
    return next(row for row in data["opinions"] if row["agent"] == "FLOW")


def publish(report, failed=False):
    def worker(obs):
        if failed and obs["agent"] == "FLOW":
            raise RuntimeError("do not expose")
        return peer.calculate(obs)

    frozen = peer.frame(report)
    return dict(frame=frozen, opinions=peer.first_round(frozen, worker))


class FlowSizeComparison(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.events = []
        _append(cls.events, observation(), "research", "review")
        cls.data = cls.events[0]["data"]

    def test_consult_and_brief_use_exact_partial_level_and_quote_side(self):
        self.assertEqual(route(QUESTION), dict(view="BRIEF", agent="FLOW", task="ASK"))
        before = canonical(self.events)
        item = dialogue.prepare(dict(round_seq=1, agent="FLOW", task="ASK", question=QUESTION, reply_seq=0),
                                self.events)
        reply, = item["replies"]
        direct = session.research(dict(action="consult", source="BYBIT", agent="FLOW", question=QUESTION,
                                       close_ms=self.data["close_ms"]), None, self.events)
        row = flow(self.data)
        self.assertEqual(direct["answer"], reply["answer"])
        self.assertEqual((reply["reference"], reply["status"], row["direction"]),
                         (row["opinion_id"], "PARTIAL", "WAIT"))
        text = reply["answer"]
        for fragment in ("Bybit BTCUSDT 무기한", "2023-11-15 11:50:05.000 KST",
                         "5단계 호가 잔량 · 매수 2 BTC, 매도 6 BTC",
                         "매수 평균가 100.25 USDT · 매도호가 3단계 사용",
                         "매도 평균가 99.7625 USDT · 매수호가 3단계 사용",
                         "수수료는 제외", "주문하지 않습니다", row["opinion_id"]):
            self.assertIn(fragment, text)
        # Independent arithmetic in units of 1/1000 BTC and 1/10 USDT.
        buy = Fraction(300*1001 + 600*1003 + 100*1004, 1000)
        sell = Fraction(125*999 + 375*998 + 500*997, 1000)
        for best, avg in ((1001, buy), (999, sell)):
            penalty = abs(avg/best - 1)*10_000
            self.assertIn(f"{best/10} USDT 대비 {float(penalty):.8g}bp", text)
        self.assertEqual(canonical(self.events), before)

    def test_small_and_exact_boundaries_are_distinct_from_shortfalls(self):
        for size, side, expected in (("0.000001", "매도", "99.9 USDT · 매수호가 1단계 사용"),
                                     ("0.3", "매수", "100.1 USDT · 매도호가 1단계 사용"),
                                     ("2", "매도", "99.68625 USDT · 매수호가 5단계 사용"),
                                     ("6", "매수", "100.495 USDT · 매도호가 5단계 사용")):
            text = ask(self.data, f"FLOW에게 Bybit BTCUSDT 호가에서 {size} BTC {side} 평균가는?")
            self.assertIn(f"{side} 평균가 {expected}", text)
            self.assertEqual(text.count("평균가 "), 1)
            if size.startswith("0."):
                self.assertIn("대비 0bp", text)
        for size in ("2.000001", "6.5"):
            text = ask(self.data, QUESTION.replace("1 BTC", size + " BTC"))
            self.assertIn("계산을 보류", text)
            self.assertIn("매도 기준 매수호가 잔량이", text)
            self.assertIn("0.000001 BTC 부족" if size == "2.000001" else "매도호가 잔량이 0.5 BTC 부족", text)
            self.assertNotIn("USDT 대비", text)
            self.assertNotIn("매수 평균가", text)

    def test_each_saved_round_is_bound_to_its_own_book(self):
        records = deepcopy(self.events)
        ask_first = dialogue.prepare(dict(agent="FLOW", task="ASK", round_seq=1,
                                          reply_seq=0, question=QUESTION), records)
        latest = observation()
        latest["sources"].pop("depth")
        _append(records, latest, "research")
        self.assertIn("자료가 없어 평균가 계산을 보류", ask(records[-1]["data"]))
        again = dialogue.prepare(dict(agent="FLOW", task="ASK", round_seq=1,
                                      reply_seq=0, question=QUESTION), records)
        self.assertEqual(ask_first, again)
        failure = ask(publish(observation(), failed=True))
        self.assertIn("분석 오류", failure)
        self.assertNotIn("do not expose", failure)
        self.assertNotIn("USDT 대비", failure)

    def test_wrong_venue_contract_unit_or_precision_never_uses_the_btc_price(self):
        queries = [QUESTION.replace("1 BTC", part) for part in
                   ("0 BTC", "-1 BTC", "1 ETH", "2 USDT", "1e-3 BTC", "1 .5 BTC", "0. 1 BTC",
                    "1 2 BTC", "1.0000001 BTC", "１ BTC", "1 BTC와 2 BTC", "100000000 BTC")]
        queries.extend(prefix + QUESTION for prefix in ("OKX ", "ETH ", "BTC 현물 ", "어제 ", "지금 ", "개인 "))
        queries.append(QUESTION + " 매수해줘.")
        for q in queries:
            with self.subTest(q=q):
                text = ask(self.data, q)
                self.assertIn("확인할 수 없습니다", text)
                self.assertNotIn("100.25", text)
                self.assertNotIn("KST", text)
        self.assertIn("주문을 실행", ask(self.data, queries[-1]))
        self.assertIn("개인 모의 원장", ask(self.data, "개인 체결 호가 1 BTC 매수 평균가는?"))
        self.assertIn("최우선 매수", ask(self.data, "5단계 호가 잔량은?"))
        self.assertNotIn("매수 평균가", replies(self.data, "FLOW", "COUNTER", QUESTION)[0]["answer"])

    def test_rehashed_malformed_inputs_and_mismatched_originals_are_rejected(self):
        for fault in ("asof", "crossed", "future", "depth_id", "quote", "evidence"):
            with self.subTest(fault=fault):
                data = deepcopy(self.data)
                frozen = data["frame"]
                book = frozen["inputs"]["depth"]
                if fault == "asof":
                    data["asof"] = "2020-01-01T00:00:00+00:00"
                elif fault == "crossed":
                    book["asks"][0][0] = "99.8"
                elif fault == "future":
                    book["received_ms"] = frozen["asof_ms"] + 1
                elif fault == "depth_id":
                    book["asks"][1][0] = "100.2"
                elif fault == "quote":
                    flow(data)["metrics"]["depth"]["best_bid"] = 98.
                else:
                    flow(data)["evidence"][-1] = "바꾼 호가"
                frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
                if fault != "depth_id":
                    flow(data)["input_ids"]["depth"] = identity(book)
                for row in data["opinions"]:
                    row["frame_id"] = frozen["id"]
                    row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    ask(data)
