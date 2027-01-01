"""Frozen MEMORY answers distinguish admission checks from actual paper orders."""
from unittest import TestCase
from unittest.mock import patch

if __package__:
    from .test_paper_room_trade_review import _Tape, _append, _committee, candles, fixture
else:
    from test_paper_room_trade_review import _Tape, _append, _committee, candles, fixture

from agents.analysis_paper_session import Personal, attach_check
from agents.analysis_risk_policy import change, state
from agents.analysis_team import canonical
from agents.analysis_team_dialogue import prepare, summary
from agents.analysis_team_instructions import route
from agents.analysis_team_session import research


class ScreeningAnswers(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def ask(self, seq, topic="주문 거부 이유", agent="MEMORY"):
        t = self.t
        q = f"7인 제출 #{seq}의 {topic}는?"
        self.assertEqual(route(q), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        body = dict(action="consult", agent=agent, source="BYBIT", close_ms=t.close, question=q)
        return research(body, None, t.events)["answer"]

    def test_archive_screening_replays_the_previous_book_not_its_same_bar_siblings(self):
        t = self.t
        t.buy()
        t.submit()  # blocked by the pending order
        t.command("paper_cancel")
        t.submit()  # eligible quote, but the slot was already used
        t.at(57)
        empty = []
        _append(empty, t.market, "research")
        t.events.append(dict(empty[0], seq=6))
        before = canonical(t.events)
        for seq, expected, omitted in (
                (1, "개인 모의 매수 #2", "선행 매수|대기 주문 존재"),
                (3, "대기 주문 존재", "선행 매수|사용자 취소|USDT"),
                (5, "같은 마감 봉의 진입 제한 · 선행 매수 #2", "대기 주문 존재|사용자 취소|USDT")):
            q = f"당시 보관함 기준 7인 제출 #{seq}의 주문 심사 결과는?"
            request = dict(agent="MEMORY", task="ASK", question=q, round_seq=6, reply_seq=0)
            message = prepare(request, t.events)["replies"][0]["answer"]
            self.assertIn("당시 보관함 기준 · 개인 모의 원장", message)
            self.assertIn(f"7인 제출 #{seq}", message)
            self.assertIn(expected, message)
            self.assertNotRegex(message, omitted)
            self.assertNotIn(expected, self.ask(seq))
        self.assertEqual(canonical(t.events), before)
        t.events[4]["data"]["paper_check"]["reason"] = "PRIVATE_MESSAGE"
        message = prepare(request, t.events)["replies"][0]["answer"]
        self.assertIn("근거를 확인할 수 없습니다", message)
        self.assertNotRegex(message, "PRIVATE|선행 매수|통과")
        del t.events[4]["data"]["audit_bars"]
        message = prepare(request, t.events)["replies"][0]["answer"]
        self.assertIn("당시 보관함에서", message)
        self.assertNotRegex(message, "연결된 주문|선행 매수|통과")

    def test_wait_and_short_were_not_screened_or_denied(self):
        for side, label in (("WAIT", "관망"), ("SHORT", "하락")):
            with self.subTest(side=side):
                t = self.t = _Tape()
                if side == "WAIT":
                    t.bars[54]["volume"] = 1.
                else:
                    for row in t.bars:
                        row.update(open=200-row["open"], close=200-row["close"],
                                   high=200-row["low"], low=200-row["high"])
                t.at(55)
                _committee(t.events, t.market)
                submission = t.events[-1]["data"]
                self.assertEqual(submission["rows"]["COMMANDER"]["decision"], side)
                self.assertNotIn("paper_check", submission)
                t.audit()
                t.at(65)
                _append(t.events, t.market, "research")
                before = canonical(t.events)
                reply = self.ask(2, "주문 심사 결과")
                self.assertEqual(self.ask(2), reply)
                for text in ("제출 #2", "연결된 주문이 없습니다", "최종 판단은 " + label, "심사 대상이 아닙니다"):
                    self.assertIn(text, reply)
                self.assertNotRegex(reply, "근거를 확인할 수 없습니다|거부|통과|USDT|SHIELD")
                self.assertNotIn("최종 판단", self.ask(2, agent="AUDITOR"))
                self.assertEqual(canonical(t.events), before)

    def test_legacy_error_sentinel_never_becomes_a_completed_wait(self):
        t = self.t
        t.bars[54]["volume"] = 1.
        t.at(55)
        _committee(t.events, t.market)
        data = t.events[-1]["data"]
        del data["audit_bars"]
        data["rows"]["COMMANDER"]["status"] = "ERROR"
        t.at(65)
        _append(t.events, t.market, "research")
        reply = self.ask(2)
        self.assertIn("사전 심사 근거를 확인할 수 없습니다", reply)
        self.assertNotRegex(reply, "관망|심사 대상이 아닙니다|통과|SHIELD")

    def test_cancelled_buy_blocks_same_bar_without_transferring_the_order(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        t.submit()
        t.at(57)
        _append(t.events, t.market, "research")
        prior = canonical(t.events)
        expected = self.ask(4)
        for phrase in ("제출 #4", "제출 당시 사전 심사 통과", "같은 마감 봉의 진입 제한 · 선행 매수 #2",
                       "사용자 의도", "의견 ID"):
            self.assertIn(phrase, expected)
        self.assertNotRegex(expected, "USDT|사용자 취소")
        self.assertEqual(self.ask(4, "주문 심사 결과"), expected)
        self.assertEqual(self.ask(4, "주문 상태"), expected)
        self.assertNotIn("선행 매수", self.ask(4, agent="AUDITOR"))
        actual = self.ask(1)
        self.assertIn("개인 모의 매수 #2", actual)
        self.assertIn("사용자 취소", actual)
        self.assertNotIn("선행 매수", actual)
        payload = dict(agent="MEMORY", task="ASK", round_seq=5, reply_seq=0,
                       question="7인 제출 #4의 주문 거부 이유는?")
        msg = prepare(payload, t.events)
        self.assertEqual(msg["replies"][0]["answer"], expected)
        self.assertEqual(canonical(t.events), prior)
        t.append("BRIEF", msg)
        t.append("RISK_STOP", {})
        self.assertEqual(prepare(payload, t.events)["replies"], msg["replies"])
        self.assertEqual(summary(t.events)["items"][-1]["replies"], msg["replies"])

    def test_later_same_timestamp_veto_cannot_rewrite_prior_submission(self):
        t = self.t
        t.submit()
        _append(t.events, dict(t.market, observations={}), "research", "review", "finish")
        t.personal = Personal(t.events)
        t.submit()
        t.at(57)
        _append(t.events, t.market, "research")
        self.assertIn("진입 제한 기록은 없습니다", self.ask(1))
        self.assertIn("SHIELD 거부 기록 #2", self.ask(5))

    def test_current_candle_submission_cannot_disclose_a_newer_screening(self):
        t = self.t
        t.submit()
        t.bars = t.bars[1:]
        t.bars[54]["volume"] = 4000.
        t.at(55)
        t.append("RISK_STOP", {})
        t.submit()
        _append(t.events, t.market, "research")
        self.assertIn("사전 심사 통과", self.ask(1))
        self.assertIn("해당 제출을 확인할 수 없습니다", self.ask(3))
        self.assertNotIn("관리자 긴급 정지", self.ask(3))

    def test_missing_invalid_or_denied_quote_cannot_be_read_as_approval(self):
        t = self.t
        t.submit()
        del t.events[-1]["data"]["paper_check"]
        t.submit()
        t.events[-1]["data"]["paper_check"]["reason"] = "PRIVATE_TEXT"
        limits = dict(state([])["limits"], exposure_bps=1)
        t.append("RISK_SET", change(dict(action="risk_set", limits=limits), t.events, None, None))
        t.submit()
        t.append("RISK_STOP", {})
        t.submit()
        t.at(57)
        _append(t.events, t.market, "research")
        for seq in (1, 2):
            reply = self.ask(seq)
            self.assertIn("근거를 확인할 수 없습니다", reply)
            self.assertNotRegex(reply, "PRIVATE|통과|거부 기록")
        self.assertIn("SHIELD 거부 · 공개 관측 원장 · 진입 비용 한도 초과", self.ask(4))
        self.assertIn("관리자 긴급 정지", self.ask(6))
        self.assertNotIn("공개 관측 원장", self.ask(6))

    def test_position_open_names_only_the_book_that_blocked_entry(self):
        # The observer enters automatically and closes on its time limit.
        # The owner's separate book advances only on an explicit sync.
        for n, personal in ((57, False), (68, True)):
            with self.subTest(personal=personal):
                t = self.t = _Tape()
                t.bars = candles(70)
                t.bars[n-1]["volume"] = 4000.
                if personal:
                    t.buy()
                    t.at(57)
                    t.command("paper_sync")
                t.at(n)
                self.assertEqual(t.personal.book.snapshot()["quantity"] > 0, personal)
                self.assertEqual(t.market["observations"]["bybit"]["ledger"]["quantity"] > 0, not personal)
                data = fixture(t.bars[:n])[1]["data"]
                attach_check(data, t.market, t.events, t.now)
                seq = t.append("SUBMIT", data)
                self.assertEqual(data["paper_check"]["reasons"], ["POSITION_OPEN"])
                t.at(n+1)
                _append(t.events, t.market, "research")
                reply = self.ask(seq)
                origin = "개인 모의 원장" if personal else "공개 관측 원장"
                marker = origin + " · 기존 포지션 보유로 추가 매수 금지"
                self.assertIn(marker, reply)
                self.assertEqual("공개 관측 원장" in reply, not personal)
                # A pre-upgrade stored answer is not recomputed on read.
                payload = dict(agent="MEMORY", task="ASK", round_seq=len(t.events), reply_seq=0,
                               question=f"7인 제출 #{seq}의 주문 거부 이유는?")
                saved = prepare(payload, t.events)
                saved["replies"][0]["answer"] = reply.replace(marker, "추가 매수 금지")
                t.append("BRIEF", saved)
                self.assertEqual(summary(t.events)["items"][-1]["replies"], saved["replies"])
