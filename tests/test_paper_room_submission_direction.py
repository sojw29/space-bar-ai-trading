"""Read-only seven-person attribution in a frozen research round."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_audit import recorded
from agents.analysis_desk_evidence import NAMES
from agents.analysis_submission_direction import read
from agents.analysis_team import canonical
from agents.analysis_team_answers import answer
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route
from agents.analysis_team_session import research

if __package__:
    from .test_paper_room_audit_history import _committee, _grade
    from .test_paper_room_review_memory import _append, candles, report
else:
    from test_paper_room_audit_history import _committee, _grade
    from test_paper_room_review_memory import _append, candles, report


def _ask(events, role="ALL", *, number=2, selected=None):
    seq = selected or len(events)
    return read(events, seq, events[seq-1]["data"], number, role)


class SubmissionDirectionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            cls.enterClassContext(patch(target, side_effect=AssertionError(target)))
        cls.events = []
        _committee(cls.events, report(candles(55)))
        _grade(cls.events, report(candles(62)))
        _append(cls.events, report(candles(63)), "research")

    def test_assist_and_private_questions_agree_on_the_submission_not_the_asking_role(self):
        before = canonical(self.events)
        all_text = "7인 제출 #2에서 누가 맞았어?"
        data = self.events[-1]["data"]
        memory = next(r for r in data["opinions"] if r["agent"] == "MEMORY")
        for role in (*NAMES, "ALL"):
            text = all_text if role == "ALL" else f"7인 제출 #2에서 {role} 예측이 맞았어?"
            with self.subTest(role=role):
                self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
                brief = prepare(dict(agent="MEMORY", task="ASK", question=text, round_seq=4, reply_seq=0), self.events)
                reply, = brief["replies"]
                self.assertIn(_ask(self.events, role), reply["answer"])
                self.assertEqual(reply["reference"], memory["opinion_id"])
                consult = research(dict(action="consult", agent="MEMORY", question=text, source="BYBIT",
                                        close_ms=data["close_ms"]), None, self.events)
                self.assertEqual(reply["answer"], consult["answer"])
                self.assertEqual(consult["reference"], reply["reference"])
                self.assertNotIn("평가 #3", answer(data, "MEMORY", text)["answer"])
        self.assertEqual(canonical(self.events), before)
        for text in ("지난 7명 제출 2번 QUANT의 예측 적중 여부", "V26 제출 번호 #2번에서 quant 판단 결과 알려줘"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        self.assertEqual(route(all_text+" 매수해"), dict(view="LOCKED"))
        self.assertEqual(route("7인 제출 #2 체결 결과 보여줘"), dict(view="OUTCOMES", seq=2))

    def test_malformed_target_or_other_source_never_borrows_the_chair_or_current_chart(self):
        template = "7인 제출 #2에서 QUANT 예측이 맞았어?"
        for target in ("#3", "#4", "#9", "#0", "#02", "#2.5", "#2와 #3", "#1 2", "#", "감사 #2"):
            text = template.replace("#2", target)
            if target not in ("#3", "#4", "#9"):
                self.assertEqual(route(text)["view"], "CHOOSE")
            self.assert_no_result(text)
        for name in ("UNKNOWN", "CHART", "차트", "없는담당자", "QUANT와 ATLAS", "QU ANT", "QUANT와 QUANT"):
            text = template.replace("QUANT", name)
            self.assertEqual(route(text)["view"], "CHOOSE")
            self.assert_no_result(text)
        self.assert_no_result(template, "PULSE")
        self.assert_no_result(template.replace("제출", "회의"))
        self.assert_no_result(template.replace("7인", "내일 7인"))

    def assert_no_result(self, text, agent="MEMORY"):
        brief = prepare(dict(agent=agent, task="ASK", question=text, round_seq=4, reply_seq=0), self.events)
        self.assertNotRegex(brief["replies"][0]["answer"], r"평가 #|제출 #\d|방향 일치|가격이|COMMANDER|종가|%")

    def test_report_cites_each_original_ballot_once_and_excludes_abstentions(self):
        before = canonical(self.events)
        answer = _ask(self.events)
        self.assertIn("7인 제출 #2 · 평가 #3", answer)
        self.assertIn("개인 모의 매매 손익", answer)
        self.assertNotRegex(answer, r"PRIVATE_|USDT|[a-f0-9]{64}")
        self.assertIn("QUANT · 판단 보류 · 방향 평가 제외", answer)
        self.assertIn("APEX · 관망 · 방향 평가 제외", answer)
        self.assertIn("COMMANDER(최종 판단) · 상승 예상 · 방향 일치", answer)
        result, = recorded(self.events)
        for row in result["rows"]:
            name = row["agent"]
            self.assertEqual(answer.count(name), 1)
            reply = _ask(self.events, name)
            self.assertIn(name, reply)
            self.assertFalse(any(other in reply for other in NAMES if other != name))
            grade = {None: "방향 평가 제외", True: "방향 일치", False: "방향 불일치"}[row["hit"]]
            self.assertIn(grade, reply)
        self.assertEqual(before, canonical(self.events))

    def test_analyst_can_miss_while_chair_waits_including_unchanged_price(self):
        for move in (-1., 0.):
            bars = candles(63)
            bars[54]["volume"] = 1000.
            final = bars[56]["open"] + move
            bars[61].update(close=final, low=final-.01)
            events = []
            _committee(events, report(bars[:55]))
            _grade(events, report(bars[:62]))
            _append(events, report(bars), "research")
            self.assertIn("ATLAS · 상승 예상 · 방향 불일치", _ask(events, "ATLAS"))
            self.assertIn("COMMANDER(최종 판단) · 관망 · 방향 평가 제외", _ask(events, "COMMANDER"))

    def test_same_close_sibling_and_later_audit_never_replace_a_missing_receipt(self):
        events = deepcopy(self.events[:2])
        _committee(events, report(candles(55)))
        _append(events, report(candles(62)), "research")
        self.assertEqual(_grade(events, report(candles(62))), 2)
        events[-1]["data"]["records"][:] = [r for r in events[-1]["data"]["records"] if r["seq"] == 2]
        _append(events, report(candles(63)), "research")
        self.assertIn("평가 #6", _ask(events))
        for text in (_ask(events, number=4), _ask(events, selected=5)):
            self.assertIn("사후 평가가 없어", text)
            self.assertNotRegex(text, r"평가 #|방향 일치|방향 불일치|%")
        for number in (1, 5, 6, 7, 999):
            text = _ask(events, number=number)
            self.assertIn("확인할 수 없습니다", text)
            self.assertNotIn("COMMANDER", text)

    def test_original_row_is_replayed_even_when_there_is_no_assessment(self):
        events = deepcopy(self.events[:2])
        _append(events, report(candles(56)), "research")
        self.assertIn("사후 평가가 없어", _ask(events, "ATLAS"))
        events[1]["data"]["rows"]["ATLAS"]["decision"] = "SHORT"
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            _ask(events, "ATLAS")
        del events[1]["data"]["audit_bars"]
        self.assertIn("확인할 수 없습니다", _ask(events, "ATLAS"))

    def test_forged_ballot_receipt_or_different_asking_round_rejected(self):
        for field in ("row", "receipt", "original", "memory"):
            events = deepcopy(self.events)
            original = events[-1]["data"]
            if field == "row":
                events[1]["data"]["rows"]["ORBIT"]["decision"] = "SHORT"
            elif field == "receipt":
                events[2]["data"]["records"][0]["bars"][1]["open"] += .01
            elif field == "original":
                original = deepcopy(original)
            else:
                original["frame"]["inputs"]["memory"][0]["created_ms"] += 1
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
                read(events, 4, original, 2, "ALL")
