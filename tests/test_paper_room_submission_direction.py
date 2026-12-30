"""Read-only seven-person attribution in a frozen research round."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_audit import recorded
from agents.analysis_desk_evidence import NAMES
from agents.analysis_submission_direction import patterns, read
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


def _ask(events, role="ALL", *, number=2, selected=None, archive=False):
    seq = selected or len(events)
    return read(events, seq, events[seq-1]["data"], number, role, archive=archive)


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

    def test_explicit_archive_can_read_an_evicted_pair_without_changing_ordinary_answers(self):
        events = deepcopy(self.events[:3])
        newer = []
        _committee(newer, report(candles(62)))
        for _ in range(100):
            events.append(dict(newer[-1], seq=len(events)+1))
        _append(events, report(candles(63)), "research")
        selected = events[-1]
        memory = selected["data"]["frame"]["inputs"]["memory"]
        self.assertEqual([r["seq"] for r in memory], list(range(4, 104)))
        before = canonical(selected)
        ordinary = _ask(events)
        self.assertIn("확인할 수 없습니다", ordinary)
        archived = _ask(events, archive=True)
        receipt, = recorded(events)
        for token in ("당시 보관함", "7인 제출 #2 · 평가 #3", f'{receipt["change_pct"]:+.6g}%',
                      f'시가 {receipt["open"]:.12g}', f'종가 {receipt["close"]:.12g}',
                      "QUANT · 판단 보류 · 방향 평가 제외", "COMMANDER(최종 판단) · 상승 예상 · 방향 일치"):
            self.assertIn(token, archived)
        self.assertTrue(all(archived.count(name) == 1 for name in NAMES))
        self.assertNotRegex(archived, r"PRIVATE_|[a-f0-9]{64}|paper_check|audit_bars")
        question = "당시 보관함 기준 7인 제출 #2에서 누가 맞았어?"
        request = dict(agent="MEMORY", task="ASK", question=question, round_seq=selected["seq"], reply_seq=0)
        reply, = prepare(request, events)["replies"]
        self.assertIn(archived, reply["answer"])
        direct = research(dict(action="consult", agent="MEMORY", question=question, source="BYBIT",
                               close_ms=selected["data"]["close_ms"]), None, events)
        self.assertEqual(direct["answer"], reply["answer"])
        self.assertEqual(_ask(events), ordinary)
        self.assertEqual(canonical(selected), before)

    def test_archive_independent_of_empty_memory_and_later_events(self):
        # A historical analysis may have no memory input at all.
        empty = []
        _append(empty, report(candles(63)), "research")
        events = [*self.events[:3], dict(empty[0], seq=4)]
        self.assertNotIn("memory", events[-1]["data"]["frame"]["inputs"])
        self.assertIn("확인할 수 없습니다", _ask(events))
        text = _ask(events, "ATLAS", archive=True)
        self.assertIn("평가 #3", text)
        self.assertIn("ATLAS", text)
        self.assertNotIn("COMMANDER", text)
        self.assertEqual(_ask([*events, None], "ATLAS", selected=4, archive=True), text)
        for number in (1, 3, 4, 5):
            denied = _ask(events, number=number, archive=True)
            self.assertIn("당시 보관함", denied)
            self.assertNotRegex(denied, r"평가 #|COMMANDER|%")

    def test_archive_excludes_equal_cutoff_and_does_not_swap_same_close_submissions(self):
        events = deepcopy(self.events[:2])
        _committee(events, report(candles(55)))
        market = report(candles(63))
        _grade(events, market)
        audit = events[-1]
        audit["data"]["records"] = audit["data"]["records"][:1]
        audit["created_ms"] = audit["data"]["asof_ms"] = market["market"]["close_ms"]
        _append(events, market, "research")
        _append(events, report(candles(64)), "research")
        for text in (_ask(events, selected=6, archive=True), _ask(events, number=4, archive=True)):
            self.assertIn("당시 보관함", text)
            self.assertIn("사후 평가가 없어", text)
            self.assertIn("COMMANDER(최종 판단) · 상승 예상", text)
            self.assertNotRegex(text, r"방향 (불)?일치|평가 #|시가|종가|%")
        self.assertIn("7인 제출 #2 · 평가 #5", _ask(events, archive=True))

    def test_archive_never_attributes_a_same_slot_unpinned_or_corrupt_ballot(self):
        events = deepcopy(self.events[:2])
        _append(events, report(candles(55)), "research")
        self.assertIn("확인할 수 없습니다", _ask(events, archive=True))
        _append(events, report(candles(56)), "research")
        self.assertIn("사후 평가가 없어", _ask(events, archive=True))
        events[1]["data"]["rows"]["ATLAS"]["decision"] = "SHORT"
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            _ask(events, archive=True)
        del events[1]["data"]["audit_bars"]
        self.assertIn("확인할 수 없습니다", _ask(events, archive=True))

    def test_archive_rejects_corrupt_repeated_or_detached_evidence(self):
        for field in ("vote", "receipt", "duplicate", "detached", "sequence", "frame"):
            events = deepcopy(self.events)
            original = events[-1]["data"]
            if field == "vote":
                events[1]["data"]["rows"]["COMMANDER"]["decision"] = "SHORT"
            elif field == "receipt":
                events[2]["data"]["records"][0]["bars"][1]["open"] += .01
            elif field == "duplicate":
                events[2]["data"]["records"] *= 2
            elif field == "detached":
                original = deepcopy(original)
            elif field == "sequence":
                events[1]["seq"] = 1
            else:
                original["frame"]["inputs"]["memory"].clear()
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
                read(events, 4, original, 2, "ALL", archive=True)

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

    def test_retrospective_names_one_ballot_and_reuses_one_verified_replay(self):
        before = canonical(self.events)
        data = self.events[-1]["data"]
        for role in NAMES:
            text = f"당시 보관함 기준 7인 {role}의 같은 국면 반복 오류를 알려줘"
            with self.subTest(role=role):
                self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
                request = dict(agent="MEMORY", task="ASK", question=text, round_seq=4, reply_seq=0)
                with patch("agents.analysis_committee_archive.recorded", wraps=recorded) as replay:
                    reply, = prepare(request, self.events)["replies"]
                    replay.assert_called_once()
                response = reply["answer"]
                direct = research(dict(action="consult", agent="MEMORY", question=text, source="BYBIT",
                                       close_ms=data["close_ms"]), None, self.events)
                self.assertEqual(direct["answer"], response)
                self.assertIn(f"7인 {role} · 상승장", response)
                self.assertIn("같은 국면 평가 1건", response)
                if role in ("APEX", "QUANT"):
                    self.assertIn("비교할 방향 예측이 없습니다", response)
                    self.assertNotRegex(response, r"평가 #|%|일치 \d")
                else:
                    self.assertIn("방향 일치 1건, 불일치 0건", response)
                    self.assertIn("일치 사례 · 제출 #2 · 평가 #3", response)
                self.assertNotIn("반복 불일치 최근", response)
        self.assertEqual(canonical(self.events), before)

    def test_retrospective_without_explicit_scope_or_role_cannot_use_current_prices(self):
        from agents.analysis_desk_store import _answer
        text = "당시 보관함 기준 7인 PULSE의 같은 국면 반복 오류를 알려줘"
        data = self.events[-1]["data"]
        for name in ("PUL SE", "PULSE와 ORBIT", "SHIELD", "전원", "제출 #2 PULSE", ""):
            invalid = text.replace("PULSE", name)
            self.assertEqual(route(invalid), dict(view="CHOOSE"))
            self.assert_no_result(invalid)
        for label in ("V26", "v26 제출", "7명"):
            self.assertEqual(route(text.replace("7인", label)), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        self.assertEqual(route(text.replace("7인", "V2 6 제출")), dict(view="CHOOSE"))
        short = text.removeprefix("당시 보관함 기준 ")
        self.assertEqual(route(short), dict(view="CHOOSE"))
        self.assert_no_result(short)
        self.assertEqual(route(text+" 매수해"), dict(view="LOCKED"))
        self.assert_no_result(text, "PULSE")
        self.assertIn("기록을 확인할 수 없습니다", answer(data, "MEMORY", text)["answer"])
        self.assertIn("연구 탭의 MEMORY", _answer({}, text))

    def test_retrospective_rejects_tampering_and_cannot_see_same_time_or_later_results(self):
        events = deepcopy(self.events[:2])
        market = report(candles(63))
        _grade(events, market)
        receipt = events[-1]
        receipt["created_ms"] = receipt["data"]["asof_ms"] = market["market"]["close_ms"]
        _append(events, market, "research")
        _append(events, report(candles(64)), "research")
        old = patterns(events, 4, events[3]["data"], "PULSE")
        self.assertIn("같은 국면 평가 0건", old)
        self.assertNotRegex(old, r"평가 #|제출 #|%")
        self.assertEqual(old, patterns([*events[:4], None], 4, events[3]["data"], "PULSE"))
        self.assertIn("제출 #2 · 평가 #3", patterns(events, 5, events[4]["data"], "PULSE"))
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            patterns(events, 5, deepcopy(events[4]["data"]), "PULSE")
        receipt["data"]["records"][0]["bars"][1]["open"] += .01
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            patterns(events, 5, events[4]["data"], "PULSE")
        self.assertEqual(old, patterns(events, 4, events[3]["data"], "PULSE"))
