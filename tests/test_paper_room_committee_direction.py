"""Historic votes are compared only with the named review's own saved assessment."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents import analysis_committee_direction as direction
from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore, _answer
from agents.analysis_team import frame as base_frame
from agents.analysis_team_answers import answer
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route
from agents.analysis_team_roles import ROLES

if __package__:
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_committee_archive import repeat
    from .test_paper_room_review_memory import _append, _local, candles, completed, report
else:
    from test_paper_room_audit_score import fixture
    from test_paper_room_committee_archive import repeat
    from test_paper_room_review_memory import _append, _local, candles, completed, report


ASK = "지난 15인 회의 #2에서 CHART 예측이 맞았어?"
ARCHIVE = "당시 보관함 기준 " + ASK
VERDICT = "15인 회의 #2 결과가 맞았어?"
ARCHIVE_VERDICT = "당시 보관함 기준 " + VERDICT
REVISION = "당시 보관함 기준 15인 회의 #4에서 CHART 의견 변경이 맞았어?"
SERIES = "당시 보관함 기준 15인 CHART의 여러 회의 의견 수정 효과를 알려줘."
REPEATED = "당시 보관함 기준 15인 여러 회의에서 의견 수정 후 반복 오류를 알려줘."


def revision_bars():
    """CHART changes from LONG at bar 55 to SHORT at bar 80."""
    bars = candles(88)
    for index, row in enumerate(bars[55:]):
        price = 106 - index*.4
        row.update(open=price+.1, high=price+.2, low=price-.2, close=price)
    return bars


def brief(events, text=ASK, *, agent="MEMORY", seq=None):
    item = prepare(dict(agent=agent, task="ASK", question=text, round_seq=seq or len(events), reply_seq=0), events)
    return item["replies"][0]["answer"]


class CommitteeDirectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            cls.enterClassContext(patch(name, side_effect=AssertionError(name)))
        cls.events = completed(audited=True)
        _append(cls.events, report(candles(73)), "research")

    def test_specific_route_preserves_legacy_and_generic_lookups(self):
        for text in (ASK, "15인 회의 2번에서 chart의 예측 적중 여부 알려줘", "15인 2번 회의 CHART 방향 예측이 맞았나요?"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertIn("가격 방향과 일치했습니다", brief(self.events, text))
        self.assertEqual(route("CHART 분석 근거")["agent"], "CHART")
        self.assertEqual(route("7인 회의 #2에서 ATLAS 예측이 맞았어?"), dict(view="LEGACY", agent="ATLAS"))
        self.assertEqual(route("7인 제출 #2 결과가 맞았어?")["agent"], "MEMORY")
        self.assertIn("방향 적중 여부를 판정하지 않습니다", brief(self.events, "15인 회의 #2 결과가 맞았어?"))
        self.assertEqual(route(ASK + " 매수해")["view"], "LOCKED")
        self.assertEqual(route("분석 #5 당시 회의 보여줘"), dict(view="RECALL", seq=5))

    def test_ambiguous_or_missing_target_never_returns_current_chart(self):
        for text in (ASK.replace("#2", key) for key in
                     ("", "#0", "#02", "#-1", "#2.1", "#2와 #5", "#1 2", "#1000000000")):
            self.assertEqual(route(text)["view"], "CHOOSE", text)
            self.assertIn("한 명", brief(self.events, text, agent="CHART"))
        for text in (ASK.replace("CHART", "CHART와 QUANT"), ASK.replace("CHART", "UNKNOWN"),
                     ASK.replace("15인", ""), ASK.replace("CHART", "CHART와 CHART")):
            self.assertEqual(route(text)["view"], "CHOOSE", text)
            self.assertNotIn("종가", brief(self.events, text, agent="CHART"))
        for number in (1, 3, 4, 5, 999):
            text = ASK.replace("#2", f"#{number}")
            self.assertIn("확인할 수 없습니다", brief(self.events, text, agent="CHART"))
        self.assertIn("한 명", brief(self.events, agent="PULSE"))
        self.assertIn("확인할 수 없습니다", answer(self.events[-1]["data"], "CHART", ASK)["answer"])

    def test_future_assessment_and_missing_frozen_membership(self):
        events = deepcopy(self.events[:3])
        _append(events, report(candles(72)), "research", "audit")
        _append(events, report(candles(73)), "research")
        self.assertIn("평가가 없어", brief(events, seq=4))
        self.assertNotIn("평가 #5", brief(events, seq=4))
        self.assertIn("평가 #5", brief(events, seq=6))
        # A price receipt may exist without a corresponding remembered review.
        earlier = deepcopy(self.events[:4])
        with patch.object(session, "frame", new=base_frame):
            _append(earlier, report(candles(73)), "research")
        self.assertIn("확인할 수 없습니다", brief(earlier))
        # The converse also occurs for older frames lacking the audit input.
        before = deepcopy(self.events[:3])
        _append(before, report(candles(73)), "research")
        reconstructed = self.events[:4] + [dict(before[-1], seq=5)]
        self.assertIn("평가가 없어", brief(reconstructed))

    def test_same_close_sibling_and_revised_review_use_exact_links(self):
        events = deepcopy(self.events[:3])
        repeat(events, self.events[:3])
        _append(events, report(candles(72)), "audit")
        records = events[-1]["data"]["records"]
        records[:] = [r for r in records if r["seq"] != 5]
        _append(events, report(candles(73)), "research")
        self.assertIn("평가 #7", brief(events))
        self.assertIn("평가가 없어", brief(events, ASK.replace("#2", "#5")))
        revised = deepcopy(self.events[:2])
        _append(revised, report(candles(66)), "revise", "review", "finish")
        _append(revised, report(candles(73)), "audit")
        _append(revised, report(candles(74)), "research")
        self.assertIn("확인할 수 없습니다", brief(revised))
        self.assertIn("회의 #4 · 분석 #3", brief(revised, ASK.replace("#2", "#4")))

    def crowded(self, *, omit=None):
        events = deepcopy(self.events[:3])
        repeat(events, self.events[:3])
        _append(events, report(candles(72)), "audit")
        audit = events[-1]["data"]
        audit["records"] = [r for r in audit["records"] if r["seq"] != omit]
        # Two completed reviews, then exactly 100 newer rows. Keep both
        # original analyses graded even if one review has no assessment.
        fresh = fixture(candles(72))[1]
        for _ in range(100-len(audit["records"])):
            events.append(dict(fresh, seq=len(events)+1))
        _append(events, report(candles(73)), "research")
        memory = events[-1]["data"]["frame"]["inputs"]["memory"]
        self.assertEqual(len(memory), 100)
        self.assertFalse(any(r["kind"] == "REVIEW" for r in memory))
        self.assertEqual([r["subject_seq"] for r in memory if r.get("subject_kind") == "REVIEW"],
                         [n for n in (2, 5) if n != omit])
        return events

    def test_evicted_reviews_recover_only_their_own_ballot_and_keep_saved_answers(self):
        events = self.crowded()
        current = deepcopy(events[-1])
        seq, data = current["seq"], current["data"]
        # A stored consultation predating this lookup still cites its old answer.
        old = answer(data, "CHART", ASK)
        self.assertIn("확인할 수 없습니다", old["answer"])
        events.append(dict(kind="CONSULT", seq=seq+1, created_ms=current["created_ms"],
                           data=dict(old, initial_seq=seq, agent="CHART", source=data["source"],
                                     close_ms=data["close_ms"], asof=data["asof"])))
        for n, agent in ((2, "MEMORY"), (5, "CHART")):
            text = brief(events, ASK.replace("#2", f"#{n}"), seq=seq, agent=agent)
            for token in (f"회의 #{n} · 분석 #{n-1}", "평가 #7", "가격 방향과 일치했습니다", "보관함", "대조"):
                self.assertIn(token, text)
        wait = brief(events, ASK.replace("CHART", "QUANT"), seq=seq)
        self.assertIn("방향 적중 여부를 판정하지 않습니다", wait)
        self.assertEqual(session.summary(events)["questions"][0]["answer"], old["answer"])
        self.assertEqual(events[seq-1], current)

    def test_evicted_review_rejects_a_same_close_siblings_receipt_and_changed_opinion(self):
        events = self.crowded(omit=2)
        self.assertIn("확인할 수 없습니다", brief(events))
        self.assertIn("회의 #5 · 분석 #4", brief(events, ASK.replace("#2", "#5")))
        events[3]["data"]["opinions"] = deepcopy(events[3]["data"]["opinions"])
        events[3]["data"]["opinions"][0]["opinion_id"] = "0"*64
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            brief(events, ASK.replace("#2", "#5"))

    def test_named_verdict_recovers_exact_evicted_review_only_with_its_retained_receipt(self):
        events = self.crowded()
        snapshot = deepcopy(events)
        for question in (VERDICT, "회의 2번 결과", "지난 2번 회의 결과", "오늘 15인 회의 #2 결론"):
            result = brief(events, question)
            for key in ("보관함의 회의 원본", "연구 검토 2번", "SHIELD", "평가 기록 7번 · 원본 2번",
                        "방향 적중 여부를 판정하지 않습니다"):
                self.assertIn(key, result)
            self.assertNotIn("원본 5번", result)
        for question in ("15인 회의 #2와 #5 결과", "어제 회의 #2 결과", "긴급회의 #2 결과",
                         "회의 #1 결과", "15인 회의 #3 결과", "15인 회의 #7 결과",
                         "ETH 회의 #2 결과", "솔라나 15인 회의 #2 결과"):
            self.assertNotRegex(brief(events, question), r"연구 검토 \d+번|평가 기록 \d+번|%", question)
        self.assertIn("찾지 못했습니다", brief(events, "지난 15인 회의 결과"))
        self.assertEqual(events, snapshot)
        other = self.crowded(omit=2)
        self.assertIn("찾지 못했습니다", brief(other, VERDICT))
        self.assertIn("평가 기록 7번 · 원본 5번", brief(other, VERDICT.replace("#2", "#5")))
        self.assertIn("평가가 아직 없어", brief(other, ARCHIVE_VERDICT))
        self.assertNotIn("%", brief(other, ARCHIVE_VERDICT))
        events[1]["data"]["review"]["votes"]["CHART"] = "SHORT"
        for question in (VERDICT, ARCHIVE_VERDICT):
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                brief(events, question)

    def test_verdict_particles_and_full_result_are_not_an_agent_or_fill_request(self):
        for title in ("결과는?", "결론은?", "의 사후 평가는?", "전체 결과를 알려줘"):
            question = "당시 보관함 기준 15인 회의 #2 " + title
            self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(brief(self.events, question), brief(self.events, ARCHIVE_VERDICT))
        for title in ("전체 결과", "전체 결론은?"):
            question = "15인 회의 #2 " + title
            self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            result = brief(self.events, question)
            self.assertEqual(result, brief(self.events, VERDICT))
            self.assertNotRegex(result, "개인 모의 원장|당시 보관함 기준")
        self.assertEqual(route("전체에게 의견 알려줘")["agent"], "ORG")
        self.assertEqual(route("7인 제출 #2 체결 결과"), dict(view="OUTCOMES", seq=2))

    def test_excluded_number_never_chooses_a_retained_or_evicted_verdict(self):
        for events in (self.events, self.crowded()):
            for clause in ("말고 다른 회의", "를 제외한", "빼고", "가 아닌 전체"):
                text = brief(events, "15인 회의 #2 " + clause + " 결과")
                self.assertIn("회의 제외 조건", text)
                self.assertNotRegex(text, "연구 검토|평가 기록|%|개인 모의 원장")
            self.assertNotIn("연구 검토", brief(events, "15인 회의 #2 결과 (리플)"))
            self.assertIn("연구 검토 2번", brief(events, "15인 회의 #2 전체 결과"))

    def test_explicit_archived_verdict_after_both_rows_evicted_stays_bound_to_final_revision(self):
        events = deepcopy(self.events[:2])
        _append(events, report(candles(66)), "revise", "review", "finish")
        _append(events, report(candles(73)), "audit")
        fresh = fixture(candles(73))[1]
        for _ in range(100):
            events.append(dict(fresh, seq=len(events)+1))
        _append(events, report(candles(74)), "research")
        snapshot = deepcopy(events)
        self.assertIn("찾지 못했습니다", brief(events, VERDICT.replace("#2", "#4")))
        self.assertIn("확인할 수 없습니다", brief(events, ARCHIVE_VERDICT))
        for form in ("회의 #4", "4번 회의", "회의 4번"):
            question = ARCHIVE_VERDICT.replace("회의 #2", form)
            self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            result = brief(events, question)
            for key in ("당시 보관함 기준", "연구 검토 4번", "평가 기록 6번 · 원본 4번", "SHIELD"):
                self.assertIn(key, result)
            self.assertNotIn("원본 2번", result)
            self.assertNotIn("%", brief(events, question, agent="CHART"))
        for term in ("#4와 #2", "#04", "#4.0", "#4 1", "#6", "#107", "#999"):
            self.assertNotRegex(brief(events, ARCHIVE_VERDICT.replace("#2", term)), r"연구 검토 \d+번|%")
        self.assertEqual(events, snapshot)

    def test_verdict_archive_strictly_excludes_same_close_and_future_grades(self):
        events = deepcopy(self.events[:3])
        _append(events, report(candles(72)), "audit", "research")
        _append(events, report(candles(73)), "research")
        earlier = brief(events, ARCHIVE_VERDICT, seq=5)
        self.assertIn("당시 보관함에는 해당 검토의 사후 평가가 아직 없어", earlier)
        self.assertNotIn("%", earlier)
        self.assertIn("평가 기록 4번 · 원본 2번", brief(events, ARCHIVE_VERDICT))
        self.assertEqual(earlier, brief(events, ARCHIVE_VERDICT, seq=5))

    def test_explicit_archive_can_retrieve_both_evicted_rows_without_changing_memory(self):
        events = deepcopy(self.events[:4])
        fresh = fixture(candles(72))[1]
        for _ in range(100):
            events.append(dict(fresh, seq=len(events)+1))
        _append(events, report(candles(73)), "research")
        saved = deepcopy(events)
        memory = events[-1]["data"]["frame"]["inputs"]["memory"]
        self.assertEqual(len(memory), 100)
        self.assertTrue(all(r["kind"] == "SUBMIT" for r in memory))
        self.assertIn("이 회차의 기억에서", brief(events))
        self.assertEqual(route(ARCHIVE), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        reply = brief(events, ARCHIVE)
        for part in ("당시 보관함 기준", "15인 회의 #2 · 분석 #1 · CHART", "평가 #4", "시가", "종가",
                     "일치했습니다", "개인 모의 매매"):
            self.assertIn(part, reply)
        self.assertIn("당시 보관함 기준", brief(events, ARCHIVE, agent="CHART"))
        self.assertIn("이 회차의 기억에서", brief(events))
        self.assertEqual(events, saved)

    def test_archive_before_cutoff_only_excludes_equal_and_future_audits(self):
        events = deepcopy(self.events[:3])
        _append(events, report(candles(72)), "audit", "research")
        _append(events, report(candles(73)), "research")
        early = brief(events, ARCHIVE, seq=5)
        self.assertIn("당시 보관함에는 해당 검토의 사후 평가가 없어", early)
        self.assertNotRegex(early, r"평가 #|시가 |종가 |%")
        self.assertIn("평가 #4", brief(events, ARCHIVE))
        self.assertNotIn("평가 #4", brief(events, ARCHIVE, seq=5))
        skipped = brief(events, ARCHIVE.replace("CHART", "QUANT"))
        self.assertIn("방향 적중 여부를 판정하지 않습니다", skipped)
        self.assertNotRegex(skipped, r"일치했습니다|%")

    def test_prepared_receipt_does_not_share_candles_with_chart_or_other_subjects(self):
        events = deepcopy(self.events[:3])
        market = report(candles(72))
        original = deepcopy(market)
        _append(events, market, "audit")
        first, second = events[-1]["data"]["records"]
        snapshot = deepcopy(second)
        self.assertEqual(first["bars"], second["bars"])
        for candle in first["bars"]:
            candle["volume"] += 1
        self.assertEqual(market, original)
        self.assertEqual(second, snapshot)

    def test_archive_only_final_verified_subject_no_sibling_fallback(self):
        events = deepcopy(self.events[:3])
        repeat(events, self.events[:3])
        _append(events, report(candles(72)), "audit")
        records = events[-1]["data"]["records"]
        records[:] = [row for row in records if row["seq"] != 5]
        _append(events, report(candles(73)), "research")
        self.assertIn("평가 #7", brief(events, ARCHIVE))
        sibling = brief(events, ARCHIVE.replace("#2", "#5"))
        self.assertIn("사후 평가가 없어", sibling)
        self.assertNotIn("평가 #7", sibling)
        for seq in (1, 3, 4, 6, 7, 8, 999):
            rejected = brief(events, ARCHIVE.replace("#2", f"#{seq}"))
            self.assertIn("당시 보관함에서 해당 번호", rejected)
            self.assertNotRegex(rejected, r"평가 #|시가 |종가 |%")
        for change in ("opinion", "receipt"):
            damaged = deepcopy(events)
            if change == "opinion":
                damaged[0]["data"]["opinions"][0]["opinion_id"] = "0"*64
            else:
                damaged[6]["data"]["records"][0]["bars"][0]["volume"] += 1
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                brief(damaged, ARCHIVE)

    def test_archive_exact_route_and_revised_review_only(self):
        events = deepcopy(self.events[:2])
        _append(events, report(candles(66)), "revise", "review", "finish")
        _append(events, report(candles(73)), "audit")
        _append(events, report(candles(74)), "research")
        self.assertIn("확인할 수 없습니다", brief(events, ARCHIVE))
        self.assertIn("회의 #4 · 분석 #3", brief(events, ARCHIVE.replace("#2", "#4")))
        for text in (ARCHIVE.replace("#2", "#2 1"), ARCHIVE.replace("CHART", "C HART"),
                     ARCHIVE.replace("#2", "#2와 #4"), ARCHIVE.replace("CHART", "ATLAS와 CHART"),
                     ARCHIVE.replace("15인", "7인"), "당시 보관함 기준 " + ARCHIVE):
            self.assertEqual(route(text)["view"], "CHOOSE", text)
            self.assertNotIn("평가 #", brief(events, text))
        self.assertNotIn("평가 #", brief(events, ARCHIVE, agent="PULSE"))
        self.assertEqual(route(ARCHIVE + " 매수해")["view"], "LOCKED")

    def test_wait_and_miss_never_presented_as_profit(self):
        message = brief(self.events, ASK.replace("CHART", "QUANT"))
        self.assertIn("부분 관측", message)
        self.assertIn("방향 적중 여부를 판정하지 않습니다", message)
        events = deepcopy(self.events[:3])
        bars = candles(73)
        bars[71].update(close=106., low=105.)
        _append(events, report(bars[:72]), "audit")
        _append(events, report(bars), "research")
        text = brief(events)
        self.assertIn("가격 방향과 일치하지 않았습니다", text)
        self.assertIn("개인 모의 매매 손익", text)
        self.assertNotIn("USDT", text)

    def test_invalid_original_or_receipt_fails_closed(self):
        for target in ("opinion", "audit"):
            broken = deepcopy(self.events)
            if target == "opinion":
                broken[0]["data"]["opinions"][0]["direction"] = "SHORT"
            else:
                broken[3]["data"]["records"][0]["bars"][1]["open"] += .01
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                brief(broken)

    def test_authenticated_replies_survive_restart_without_new_market_or_book_effect(self):
        self.enterContext(patch.object(session, "first_round", new=_local))
        root = Path(self.enterContext(TemporaryDirectory()))
        now = [0]
        def reopen():
            return DeskStore(Accounts(root, "https://preview.example", clock=lambda: now[0]))
        def at(count):
            current = report(candles(count))
            now[0] = datetime.fromisoformat(current["asof"]).timestamp()
            return current
        market = at(65)
        desk = reopen()
        user, cookie = desk.accounts.handle({"action": "create"}, "", None)

        def send(seq, action, **extra):
            body = dict(action=action, expected=seq-1, owner=user["id"], request_id=f"{seq:032x}")
            if action not in ("audit", "brief"):
                body.update(agent="ALL", source="BYBIT", close_ms=market["market"]["close_ms"])
            body.update(extra)
            return desk.handle(cookie, body, None if action in ("brief", "consult") else lambda: market)

        send(1, "research")
        send(2, "review")
        send(3, "finish")
        market = at(72)
        send(4, "audit")
        market = at(73)
        initial = send(5, "research")
        sent = send(6, "brief", round_seq=5, reply_seq=0, task="ASK", agent="MEMORY", question=ASK)
        direct = send(7, "consult", agent="CHART", question=ASK)
        self.assertIsNone(direct["scene_error"])
        refs = {r["agent"]: r["opinion_id"] for r in initial["team"]["opinions"]}
        for reply in (sent["dialogue"]["items"][0]["replies"][0], direct["team"]["questions"][0]):
            self.assertEqual(reply["reference"], refs[reply["agent"]])
            self.assertTrue(reply["answer"].endswith("의견 ID " + reply["reference"]))
            for token in ("회의 #2 · 분석 #1 · CHART", "평가 #4", "가격 방향과 일치했습니다"):
                self.assertIn(token, reply["answer"])
        restored = reopen().handle(cookie, {"action": "view"}, None)
        self.assertEqual(restored["version"], 7)
        for key in ("team", "dialogue", "scene"):
            self.assertEqual(restored[key], direct[key])
        for key in ("risk", "paper", "audit"):
            self.assertEqual(restored[key], initial[key])
        self.assertFalse(restored["orders_enabled"])


class RevisionEffectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            cls.enterClassContext(patch(name, side_effect=AssertionError(name)))
        cls.bars = revision_bars()
        cls.events = []
        _append(cls.events, report(cls.bars[:55]), "research", "review")
        _append(cls.events, report(cls.bars[:80]), "revise", "review", "finish")
        _append(cls.events, report(cls.bars[:87]), "audit")
        _append(cls.events, report(cls.bars), "research")

    def test_series_route_requires_explicit_archive_and_a_single_role_or_the_fixed_group_question(self):
        for text in [REPEATED, *(SERIES.replace("CHART", role) for role in ROLES)]:
            self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            self.assertEqual(_answer({}, text), direction.REVISIONS_GUIDE)
        for short, prompt in (("15명 chart 여러 회의에서 판단 변경 효과 보여줘", SERIES),
                              ("15인 여러 회의 의견 수정 후 반복 실수 알려주세요", REPEATED)):
            alternate = "당시 보관함 기준 " + short
            self.assertEqual(route(alternate), route(prompt))
            self.assertEqual(brief(self.events, alternate), brief(self.events, prompt))
        for text in (SERIES.removeprefix("당시 보관함 기준 "), REPEATED.removeprefix("당시 보관함 기준 "),
                     SERIES.replace("15인", "7인"), SERIES.replace("15인", "1 5인"),
                     SERIES.replace("CHART", "CH ART"), SERIES.replace("CHART", "CHART와 FLOW"),
                     SERIES.replace("CHART", "ALL"), SERIES.replace("CHART", "ORBIT"),
                     SERIES.replace("회의", "회의 #4"), SERIES + " #1", REPEATED.replace("15인", "15인 CHART")):
            self.assertEqual(route(text)["view"], "CHOOSE", text)
            self.assertIn(direction.REVISIONS_GUIDE, brief(self.events, text))
        self.assertEqual(route(SERIES + " 매수해"), dict(view="LOCKED"))
        self.assertIn(direction.REVISIONS_GUIDE, brief(self.events, SERIES, agent="CHART"))
        self.assertIn("기록을 확인할 수 없습니다", answer(self.events[-1]["data"], "MEMORY", SERIES)["answer"])
        self.assertIn("당시 종료된 회의가 없습니다", brief(self.events, REPEATED, seq=1))
        self.assertIn("방향 예측 부족 1건", brief(self.events, SERIES.replace("CHART", "SHIELD")))

    def test_actual_direction_flips_across_disjoint_meetings_and_two_later_misses(self):
        bars = candles(138)
        bars[:80] = self.bars[:80]
        for index, row in enumerate(bars[80:]):
            price = 96 + index*.4
            row.update(open=price+.1, high=price+.2, low=price-.2, close=price)
        events = deepcopy(self.events[:5])
        _append(events, report(bars[:80]), "research", "review")
        _append(events, report(bars[:105]), "revise", "review", "finish")
        # On a continuing rise the first revision was worse, the second better.
        two = deepcopy(events)
        _append(two, report(bars[:112]), "audit")
        _append(two, report(bars[:113]), "research")
        reply = brief(two, SERIES)
        for part in ("15인 CHART", "수정 효과", "비교 2건", "개선 1건", "악화 1건", "겹치지 않는 30분",
                     "최근 개선 · 회의 #9 · 재분석 #8 · 평가 #11", "최근 악화 · 회의 #4 · 재분석 #3 · 평가 #11",
                     "개인 모의 매매 손익"):
            self.assertIn(part, reply)
        self.assertIn("두 번 이상 빗나간 담당자가 없습니다", brief(two, REPEATED))
        # Alternative future after the same two finished meetings.
        for index, row in enumerate(bars[105:]):
            price = 106 - index*.4
            row.update(open=price+.1, high=price+.2, low=price-.2, close=price)
        _append(events, report(bars[:105]), "research", "review")
        _append(events, report(bars[:130]), "revise", "review", "finish")
        _append(events, report(bars[:137]), "audit")
        _append(events, report(bars), "research")
        reply = brief(events, REPEATED)
        for part in ("반복 오류", "CHART · 비교 3건 중 불일치 2건", "회의 #9, #4", "보합은 양쪽 다 불일치",
                     "합산하지 않습니다", "개인 모의 매매 손익"):
            self.assertIn(part, reply)
        self.assertNotRegex(reply, "PRIVATE_|QUANT|SHIELD|회의 #14")

    def test_series_does_not_read_a_same_close_or_later_assessment(self):
        events = deepcopy(self.events[:5])
        _append(events, report(self.bars[:87]), "research", "audit", "research")
        _append(events, report(self.bars), "research")
        for seq in (6, 8):
            reply = brief(events, SERIES, seq=seq)
            self.assertIn("미평가 1건", reply)
            self.assertNotRegex(reply, "개선|악화|평가 #")
        self.assertIn("평가 #7", brief(events, SERIES))
        data = events[-1]["data"]
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "MEMORY", SERIES, history=direction.History(events, 8))
        events[6]["data"]["records"][2]["digest"] = "0"*64
        self.assertIn("미평가 1건", brief(events, SERIES, seq=8))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            brief(events, REPEATED)

    def test_group_answer_fits_all_fifteen_roles_even_at_four_digit_ids(self):
        # Stress only rendering. A real control role cannot issue such votes.
        sample = dict(review_seq=1000, hit=False)
        stats = dict(misses=1000, samples=[sample]*1000)
        summary = dict(cutoff_ms=self.events[-1]["data"]["frame"]["close_ms"], meetings=1000,
                       revisions=1000, unscored=0, agents={name: stats for name in ROLES})
        with patch("agents.analysis_committee_archive.recall_revisions", return_value=summary):
            result = brief(self.events, REPEATED)
        self.assertEqual(result.count("비교 1000건 중 불일치 1000건"), 15)
        self.assertIn("수익률이 아닙니다. 의견 ID", result)
        self.assertNotIn("…", result)
        self.assertLessEqual(len(result), 1600)
        self.assertLessEqual(len(result.encode()), 4096)

    def test_both_votes_use_only_the_six_bars_after_the_revision(self):
        before = deepcopy(self.events)
        for text in (REVISION, "당시 보관함 기준 15명 검토 4번 chart 판단 수정 효과 알려줘",
                     "당시 보관함 기준 15인 회의 #4 CHART가 의견을 바꾼 게 맞았어?",
                     "당시 보관함 기준 지난 15인 4번 회의 CHART의 의견 수정 전후 비교해줘"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            reply = brief(self.events, text)
            for part in ("15인 회의 #4 · 재분석 #3 · CHART", "직전 분석 #1", "평가 #6",
                         "수정 전 상승 · 불일치", "수정 후 하락 · 일치", "방향 일치 개선",
                         "95.7 → 93.6 USDT", "-2.19436%", "개인 모의 매매 손익"):
                self.assertIn(part, reply)
            self.assertNotIn("-1.98675%", reply)  # #1 was graded on an earlier window
            self.assertNotIn("PRIVATE_", reply)
        old = brief(self.events, ARCHIVE.replace("#2", "#4"))
        self.assertIn("회의 #4 · 분석 #3", old)
        self.assertNotIn("수정 전", old)
        self.assertEqual(before, self.events)

    def test_only_explicit_archive_and_one_named_member_in_a_finished_review(self):
        for text in (REVISION.removeprefix("당시 보관함 기준 "), REVISION.replace("15인", "7인"),
                     REVISION.replace("CHART", "CHART와 QUANT"), REVISION.replace("CHART", "CH ART"),
                     REVISION.replace("#4", "#4와 #2"), REVISION.replace("#4", "#4 5"),
                     REVISION.replace("#4", "#04"), REVISION.replace("회의 #4", "재분석 #3")):
            self.assertEqual(route(text)["view"], "CHOOSE", text)
            self.assertNotRegex(brief(self.events, text), "평가 #|수정 전 상승|USDT", text)
        self.assertEqual(route(REVISION + " 매수해")["view"], "LOCKED")
        self.assertNotIn("평가 #", brief(self.events, REVISION, agent="CHART"))
        for number in (1, 2, 3, 5, 6, 7, 999):
            self.assertIn("확인할 수 없습니다", brief(self.events, REVISION.replace("#4", f"#{number}")))
        events = completed(audited=True)
        _append(events, report(candles(73)), "research")
        self.assertIn("최종 검토에 연결된 재분석이 없습니다", brief(events, REVISION.replace("#4", "#2")))

    def test_grading_the_review_never_substitutes_for_a_missing_revision_or_vice_versa(self):
        for omit in (3, 4):
            events = deepcopy(self.events[:6])
            records = events[-1]["data"]["records"]
            records[:] = [r for r in records if r["seq"] != omit]
            _append(events, report(self.bars), "research")
            comparison = brief(events, REVISION)
            ordinary = brief(events, ARCHIVE.replace("#2", "#4"))
            self.assertEqual("평가 #6" in ordinary, omit == 3)
            self.assertEqual("평가 #6" in comparison, omit == 4)
            if omit == 3:
                self.assertIn("재분석의 사후 평가를 확인할 수 없습니다", comparison)
                self.assertNotRegex(comparison, "방향 일치 개선|%|USDT")
            else:
                self.assertIn("방향 일치 개선", comparison)

    def test_same_close_and_later_audits_are_invisible_even_after_more_rounds(self):
        events = deepcopy(self.events[:5])
        _append(events, report(self.bars[:87]), "research", "audit", "research")
        _append(events, report(self.bars), "research")
        for seq in (6, 8):
            self.assertNotRegex(brief(events, REVISION, seq=seq), "평가 #|개선|USDT")
        self.assertIn("평가 #7", brief(events, REVISION))
        # Later corruption cannot change the earlier point-in-time answer.
        events[6]["data"]["records"][2]["digest"] = "0"*64
        self.assertNotIn("평가 #", brief(events, REVISION, seq=8))
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            brief(events, REVISION)

    def test_worse_flat_and_non_directional_votes(self):
        # Compare with the exact first open. Rounding it to 95.7 changes
        # the actually graded direction by one floating point step.
        opening = self.bars[81]["open"]
        for close, label in ((98., "방향 일치 악화"), (opening, "방향 일치 여부 동일"), (95.7, "방향 일치 악화")):
            bars = revision_bars()
            bars[86].update(high=close, close=close)
            events = deepcopy(self.events[:5])
            _append(events, report(bars[:87]), "audit")
            _append(events, report(bars), "research")
            result = brief(events, REVISION)
            self.assertIn(label, result)
            self.assertIn("수정 후 하락 · 불일치", result)
            if close == 95.7:
                self.assertIn(f"{opening} → {close}", result)
        for role, reason in (("SHIELD", "관망"), ("QUANT", "부분 관측")):
            reply = brief(self.events, REVISION.replace("CHART", role))
            self.assertIn(reason, reply)
            self.assertNotRegex(reply, "개선|악화|불일치|USDT")

    def test_failed_analyst_is_not_a_loss_and_its_exception_is_never_quoted(self):
        from agents import analysis_team as team
        compute = team.calculate

        def fail_chart(obs):
            if obs["agent"] == "CHART":
                raise RuntimeError("PRIVATE_REASON")
            return compute(obs)

        events = deepcopy(self.events[:2])
        with patch.object(team, "calculate", new=fail_chart):
            _append(events, report(self.bars[:80]), "revise", "review", "finish")
        _append(events, report(self.bars[:87]), "audit")
        _append(events, report(self.bars), "research")
        message = brief(events, REVISION)
        self.assertIn("수정 후 분석 오류", message)
        self.assertNotRegex(message, "개선|악화|불일치|USDT|PRIVATE_")

    def test_only_the_immediate_predecessor_and_last_completed_revision_count(self):
        events = deepcopy(self.events[:4])
        _append(events, report(self.bars[:81]), "revise", "review", "finish")
        _append(events, report(self.bars), "audit")
        extra = candles(89)[-1]
        _append(events, report([*self.bars, extra]), "research")
        self.assertIn("확인할 수 없습니다", brief(events, REVISION))
        result = brief(events, REVISION.replace("#4", "#6"))
        for part in ("재분석 #5", "직전 분석 #3", "수정 전 하락 · 일치", "수정 후 하락 · 일치", "방향 일치 여부 동일"):
            self.assertIn(part, result)
        self.assertNotIn("직전 분석 #1", result)

    def test_changed_votes_broken_links_and_foreign_prices_fail_closed(self):
        for mutate in (lambda e: e[2]["data"].update(previous_seq=2),
                       lambda e: e[2]["data"]["revisions"][0].update(previous="0"*64),
                       lambda e: e[0]["data"]["opinions"][0].update(opinion_id="1"*64),
                       lambda e: e[3]["data"].update(initial_seq=1),
                       lambda e: e[5]["data"]["records"][2]["bars"][-1].update(close=93.7)):
            events = deepcopy(self.events)
            mutate(events)
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                brief(events, REVISION)

    def test_authenticated_consult_and_brief_restore_and_retry_without_writes_to_book(self):
        self.enterContext(patch.object(session, "first_round", new=_local))
        folder = Path(self.enterContext(TemporaryDirectory()))
        market = report(self.bars[:55])

        def reopen():
            return DeskStore(Accounts(folder, "https://preview.example",
                                      clock=lambda: datetime.fromisoformat(market["asof"]).timestamp()))

        desk = reopen()
        profile, cookie = desk.accounts.handle(dict(action="create"), "", None)

        def send(seq, action, **extra):
            body = dict(action=action, expected=seq-1, owner=profile["id"], request_id=f"{seq:032x}")
            if action not in ("audit", "brief"):
                body.update(agent="ALL", source="BYBIT", close_ms=market["market"]["close_ms"])
            body.update(extra)
            return desk.handle(cookie, body, None if action in ("brief", "consult") else lambda: market)

        for seq, (count, action) in enumerate(((55, "research"), (55, "review"), (80, "revise"),
                                               (80, "review"), (80, "finish"), (87, "audit")), 1):
            market = report(self.bars[:count])
            send(seq, action)
        market = report(self.bars)
        initial = send(7, "research")
        params = dict(agent="MEMORY", question=REVISION)
        saved = send(8, "brief", task="ASK", round_seq=7, reply_seq=0, **params)
        direct = send(9, "consult", **params)
        reply = saved["dialogue"]["items"][-1]["replies"][0]
        self.assertEqual(reply["answer"], direct["team"]["questions"][-1]["answer"])
        self.assertIn("방향 일치 개선", reply["answer"])
        self.assertIsNone(direct["scene_error"])
        desk = reopen()
        with patch("agents.analysis_committee_archive.recall_revision", side_effect=AssertionError):
            restored = send(8, "brief", task="ASK", round_seq=7, reply_seq=0, **params)
            self.assertEqual(send(9, "consult", **params), restored)
            with self.assertRaisesRegex(OverflowError, "TEAM_REQUEST_CONFLICT"):
                send(9, "consult", agent="MEMORY", question=ARCHIVE)
        self.assertEqual(restored["version"], 9)
        self.assertFalse(restored["orders_enabled"])
        for key in ("team", "dialogue", "scene"):
            self.assertEqual(restored[key], direct[key])
        for key in ("risk", "paper", "audit"):
            self.assertEqual(restored[key], initial[key])
        params = dict(agent="MEMORY", question=SERIES, task="ASK", round_seq=7, reply_seq=0)
        series = send(10, "brief", **params)
        self.assertIn("개선 1건", series["dialogue"]["items"][-1]["replies"][0]["answer"])
        desk = reopen()
        with patch("agents.analysis_committee_archive.recall_revisions", side_effect=AssertionError):
            retry = send(10, "brief", **params)
            self.assertEqual(retry["version"], 10)
            self.assertEqual(retry["dialogue"], series["dialogue"])
            self.assertEqual(retry["paper"], initial["paper"])
            with self.assertRaisesRegex(OverflowError, "TEAM_REQUEST_CONFLICT"):
                send(10, "brief", **{**params, "question": REPEATED})
