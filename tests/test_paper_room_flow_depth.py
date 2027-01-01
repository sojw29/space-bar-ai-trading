"""Owner questions on immutable five-level snapshots, using local fixtures."""
from copy import deepcopy
from fractions import Fraction
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as peer, analysis_team_dialogue as dialogue
from agents import analysis_team_session as session
from agents.analysis_committee_direction import History
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_depth_integration import observation
    from .test_paper_room_review_memory import _append
    from .test_paper_room_whale_comparison import journal, market
else:
    from test_paper_room_depth_integration import observation
    from test_paper_room_review_memory import _append
    from test_paper_room_whale_comparison import journal, market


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


ADJACENT = "직전 5분봉과 이번 5분봉의 호가 불균형과 스프레드를 비교해줘."


def quoted(offset, *, changed=False, conflict=False):
    current = market(offset, 0, conflict=conflict)
    book = observation(extras=False)["sources"]["depth"]
    for key in ("snapshot_ms", "provider_ms", "received_ms"):
        book[key] += offset * (I + 123)
    if changed:
        book["bids"][0] = ["99.95", "4.125"]
        book["asks"][0][0] = "100.05"
    current["sources"] = dict(depth=book)
    return current


def question(seq, text=ADJACENT, task="ASK"):
    return dict(round_seq=seq, agent="FLOW", task=task, question=text, reply_seq=0)


def comparison(events, text=ADJACENT):
    return dialogue.prepare(question(len(events), text), events)["replies"][0]["answer"]


class FlowDepthChanges(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.events = journal(quoted(0), quoted(1, changed=True))

    def test_post_close_comparison_preserves_both_opinions_and_replays_without_later_data(self):
        self.assertEqual(route(ADJACENT), dict(view="BRIEF", agent="FLOW", task="ASK"))
        events = deepcopy(self.events)
        before = canonical(events)
        stored = dialogue.prepare(question(2), events)
        reply, = stored["replies"]
        first, second = (flow(e["data"]) for e in events)
        direct = session.research(dict(action="consult", source="BYBIT", close_ms=second["close_ms"],
                                       agent="FLOW", question=ADJACENT), None, events)
        self.assertEqual(reply["answer"], direct["answer"])
        self.assertEqual((reply["reference"], reply["status"], first["direction"], second["direction"]),
                         (second["opinion_id"], "PARTIAL", "WAIT", "WAIT"))
        for fact in ("Bybit BTCUSDT 무기한 · 5단계 호가 비교 (KST)",
                     "직전 분석 #1 · 2023-11-15 11:50 마감 · 11:50:05.000 관측",
                     "이번 분석 #2 · 2023-11-15 11:55 마감 · 11:55:05.123 관측",
                     "최우선 매수 99.9, 매도 100.1 USDT", "매수 잔량 2 BTC, 매도 잔량 6 BTC",
                     "불균형 -50%, 중간가 대비 스프레드 20 bp", "관측 간격 300.123초",
                     "매수 잔량 증감 +4 BTC, 매도 잔량 증감 +0 BTC",
                     "불균형 증감 +50%p, 스프레드 증감 -10 bp", "주문 의도",
                     first["opinion_id"], second["opinion_id"]):
            self.assertIn(fact, reply["answer"])
        self.assertEqual(before, canonical(events))
        events.append(dict(seq=3, kind="BRIEF", created_ms=events[1]["created_ms"], data=stored))
        _append(events, quoted(2), "research")
        self.assertIn("불균형 증감 -50%p, 스프레드 증감 +10 bp", comparison(events))
        self.assertEqual(dialogue.prepare(question(2), events), stored)
        self.assertEqual(dialogue.summary(events)["items"][0]["replies"], [reply])
        self.assertIn("비교를 보류", dialogue.prepare(question(1), events)["replies"][0]["answer"])

    def test_verify_revision_includes_the_two_exact_publications(self):
        events = []
        _append(events, quoted(0), "research", "review")
        _append(events, quoted(1), "revise")
        text = "FLOW에게 Bybit BTCUSDT 무기한 직전 5분봉과 이번 5분봉의 5단계 호가 잔량을 검산해줘."
        self.assertEqual(route(text), dict(view="BRIEF", agent="FLOW", task="VERIFY"))
        reply, = dialogue.prepare(question(3, text, "VERIFY"), events)["replies"]
        self.assertEqual(reply["verification"], "MATCH")
        for fact in ("직전 분석 #1", "이번 분석 #3", "불균형 증감 +0%p, 스프레드 증감 +0 bp"):
            self.assertIn(fact, reply["answer"])

    def test_delta_survives_identical_float_metrics(self):
        earlier, later = quoted(0), quoted(1)
        for item, size in ((earlier, "90000000"), (later, "90000000.000001")):
            book = item["sources"]["depth"]
            book["bids"][0][1] = size
            book["asks"][-1][1] = "2.999999"
        events = journal(earlier, later)
        old, new = (flow(e["data"])["metrics"]["depth"] for e in events)
        self.assertEqual(old["imbalance_pct"], new["imbalance_pct"])
        text = comparison(events)
        self.assertIn("매수 잔량 증감 +0.000001 BTC", text)
        self.assertIn("불균형 증감 +0.0000000000000000001481480975%p", text)

    def test_absent_late_superseded_and_failed_samples_never_fall_back(self):
        late = deepcopy(self.events)
        late[0]["created_ms"] = late[1]["data"]["close_ms"]
        def worker(obs):
            if obs["agent"] == "FLOW":
                raise RuntimeError("private worker detail")
            return peer.calculate(obs)

        with patch.object(session, "first_round", lambda frozen: peer.first_round(frozen, worker)):
            first = quoted(0)
            failed = session.research(dict(agent="ALL", source="BYBIT", close_ms=first["market"]["close_ms"],
                                           action="research"), first, self.events[:1])
        self.assertEqual(flow(failed)["status"], "ERROR")
        superseded = deepcopy(self.events[:1])
        superseded.append(dict(seq=2, kind="RESEARCH", created_ms=superseded[0]["created_ms"], data=failed))
        _append(superseded, quoted(1), "research")
        for events in (late, superseded, journal(quoted(0), quoted(2)), journal(quoted(0), market(1, 0)),
                       journal(quoted(0), market(0, 0), quoted(1))):
            text = comparison(events)
            self.assertIn("연속된 두 마감봉", text)
            self.assertIn("비교를 보류합니다", text)
            self.assertNotIn("증감", text)
            self.assertNotIn("private worker detail", text)
        self.assertIn("비교를 보류", ask(self.events[1]["data"], ADJACENT))

    def test_invalid_and_mixed_scopes_never_quote_values(self):
        for invalid in ("ETH " + ADJACENT, "OKX " + ADJACENT, "BTC 현물 " + ADJACENT,
                        ADJACENT.replace("5분", "15분"), ADJACENT.replace("이번", "어제"),
                        ADJACENT.replace("호가", "50단계 호가"), ADJACENT + " 주문해줘.",
                        ADJACENT.replace("스프레드", "펀딩비율"), "호가 불균형과 스프레드를 비교해줘."):
            with self.subTest(invalid=invalid):
                text = comparison(self.events, invalid)
                self.assertIn("비교할 수 없습니다", text)
                self.assertNotIn("잔량 증감", text)
                self.assertNotIn("KST", text)
        self.assertIn("매수 평균가", comparison(self.events, QUESTION))
        self.assertIn("최우선 매수", comparison(self.events, "5단계 호가 잔량은?"))

    def test_conflicting_bars_rehashed_counter_and_foreign_binding_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            comparison(journal(quoted(0), quoted(1, conflict=True)))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(deepcopy(self.events[1]["data"]), "FLOW", ADJACENT, history=History(self.events, 2))
        for index in (0, 1):
            events = deepcopy(self.events)
            row = flow(events[index]["data"])
            row["counter"][0] = "바꾼 반대 근거"
            row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                comparison(events)
