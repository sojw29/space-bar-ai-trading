"""Synthetic Bybit prints on one frozen meeting. No external prices or orders."""
from copy import deepcopy
from unittest import TestCase

from agents import analysis_peer_frame as peer, analysis_team_session as session
from agents.analysis_prints import confirm, parse, split_page
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer, whale_share_question
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room_depth_integration import observation
    from .test_paper_room_prints import CLOSE, page
    from .test_paper_room_review_memory import _append
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_depth_integration import observation
    from test_paper_room_prints import CLOSE, page
    from test_paper_room_review_memory import _append
    from test_paper_room_team_controls import report


QUESTION = "5분봉 거래량 중 체결 표본 비중은?"


def snapshot(count=100, *, before=False):
    current = observation(extras=False)
    if before:
        _, sample = split_page(dict(page(count), time=CLOSE-1), CLOSE-1)
        receipt = confirm(sample, CLOSE, CLOSE+1000, CLOSE+2000)
    else:
        receipt = parse(page(count), CLOSE+2000)
    current["sources"]["trades"] = receipt
    return current


def recorded(report, failed=None):
    def worker(obs):
        if obs["agent"] == failed:
            raise RuntimeError("Synthetic failure")
        return peer.calculate(obs)

    frozen = peer.frame(report)
    return dict(frame=frozen, opinions=peer.first_round(frozen, worker))


def whale(data):
    return next(row for row in data["opinions"] if row["agent"] == "WHALE")


def ask(data, question=QUESTION):
    return answer(data, "WHALE", question)["answer"]


class WhaleShare(TestCase):
    def test_brief_and_consult_share_only_the_selected_round_without_touching_it(self):
        self.assertEqual(route(QUESTION), dict(view="BRIEF", agent="WHALE", task="ASK"))
        events = []
        _append(events, snapshot(), "research")
        original = events[0]["data"]
        prior = canonical(events)
        direct = session.research(dict(action="consult", agent="WHALE", question=QUESTION,
                                       close_ms=CLOSE, source="BYBIT"), None, events)
        self.assertEqual(canonical(events), prior)
        # A second publication is offered another page but must retain the
        # first sample at this close. A later candle has an independent page.
        _append(events, snapshot(200), "research")
        bars = original["frame"]["inputs"]["bars"]
        later = report([*bars, dict(bars[-1], timestamp_ms=CLOSE)])
        raw = page(200)
        raw["time"] += INTERVAL_MS
        for trade in raw["result"]["list"]:
            trade["time"] = str(int(trade["time"])+INTERVAL_MS)
        later["sources"] = dict(trades=parse(raw, CLOSE+INTERVAL_MS+2000))
        _append(events, later, "research")
        prior = canonical(events)
        body = dict(agent="WHALE", task="ASK", round_seq=1, reply_seq=0, question=QUESTION)
        reply, = prepare(body, events)["replies"]
        self.assertEqual(reply["answer"], direct["answer"])
        self.assertEqual(reply["reference"], whale(original)["opinion_id"])
        self.assertEqual(reply["status"], "PARTIAL")
        self.assertEqual(whale(original)["direction"], "WAIT")
        self.assertNotIn("bars", whale(original)["input_ids"])
        for token in ("Bybit BTCUSDT", "2023-11-15 11:50 KST", "1000 BTC", "마감 후 수신한",
                      "100건", "5.05 BTC", "0.505%", "블록 거래", "매매 의도"):
            self.assertIn(token, reply["answer"])
        same, = prepare(dict(body, round_seq=2), events)["replies"]
        self.assertIn("0.505%", same["answer"])
        fresh, = prepare(dict(body, round_seq=3), events)["replies"]
        self.assertIn("2.01%", fresh["answer"])
        self.assertEqual(canonical(events), prior)

    def test_confirmed_before_close_and_unrelated_failure(self):
        data = recorded(snapshot(before=True), failed="FLOW")
        reply = ask(data, "WHALE에게 Bybit BTCUSDT 5분봉 거래량 대비 체결 표본의 비율을 알려줘.")
        self.assertIn("마감 전 수신 후 확정봉과 대조한", reply)
        self.assertIn("0.505%", reply)

    def test_declines_missing_unverified_or_legacy_evidence(self):
        for data in (recorded(snapshot(99)), recorded(observation(extras=False)),
                     recorded(observation()), recorded(snapshot(), failed="WHALE")):
            with self.subTest(status=whale(data)["status"]):
                self.assertIn("보류", ask(data))
                self.assertNotIn("%", ask(data))
        legacy = recorded(observation())
        self.assertIn("가격 범위", ask(legacy))
        self.assertIn("99백분위", ask(legacy, "체결 표본의 크기 분포는?"))
        # This fixture also includes paired sources, which already require
        # the frozen frame before any specialist is allowed to answer.
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            ask(dict(opinions=legacy["opinions"]))

    def test_recovery_distinguishes_small_missing_and_failed_samples(self):
        for data, fragment in ((recorded(snapshot(99)), "99건"),
                               (recorded(observation(extras=False)), "체결 표본이 없습니다"),
                               (recorded(observation()), "가격 범위"),
                               (recorded(snapshot(), failed="WHALE"), "분석 오류")):
            with self.subTest(fragment=fragment):
                reply = ask(data)
                self.assertIn(fragment, reply)
                self.assertIn("재분석", reply)
                self.assertNotIn("%", reply)
                self.assertNotIn("약 ", reply)

    def test_one_closed_bar_one_instrument_only(self):
        data = recorded(snapshot())
        for q in ("OKX " + QUESTION, "ETHUSDT " + QUESTION, "어제 " + QUESTION, "1" + QUESTION,
                  "1시간봉 거래량 중 체결 표본 비율은?", "BTC와 SOL " + QUESTION,
                  "5분봉 거래량 중 매수 체결 표본 비중은?", QUESTION + " 매수해줘."):
            with self.subTest(question=q):
                self.assertTrue(whale_share_question(q))
                self.assertIn("확인할 수 없습니다", ask(data, q))
                self.assertNotIn("%", ask(data, q))
        self.assertFalse(whale_share_question("대형 체결 표본의 99백분위는?"))
        self.assertFalse(whale_share_question("5분봉 거래량은?"))
        self.assertIn("개인 모의 원장", ask(data, "내 모의 " + QUESTION))

    def test_decimals_do_not_round_up_partial_to_full(self):
        current = snapshot()
        bar = current["market"]["bars"][-1]
        for volume, answer_pct in ((5.05, "100%"), (5.0500000001, "99.999999%")):
            bar["volume"] = volume
            self.assertIn(answer_pct, ask(recorded(current)))
        for volume in (0., 5.049999999):
            bar["volume"] = volume
            self.assertNotIn("%", ask(recorded(current)))

    def test_matching_opinion_hash_alone_cannot_authorize_a_percentage(self):
        data = recorded(snapshot())
        for change in ("timestamp", "price", "volume", "evidence", "binding"):
            with self.subTest(change=change):
                altered = deepcopy(data)
                frozen = altered["frame"]
                inputs = frozen["inputs"]
                if change == "timestamp":
                    inputs["trades"]["rows"][0][0] = CLOSE
                elif change == "price":
                    inputs["trades"]["max_price"] = "101"
                elif change == "volume":
                    inputs["bars"][-1]["volume"] = 0.
                elif change == "evidence":
                    whale(altered)["evidence"] = ["변경된 설명"]
                else:
                    inputs["bars"][-1]["volume"] = 9999.
                frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
                for row in altered["opinions"]:
                    row["frame_id"] = frozen["id"]
                    if change != "binding":
                        row["input_ids"] = {k: identity(inputs[k]) for k in row["input_ids"]}
                    row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    ask(altered)
