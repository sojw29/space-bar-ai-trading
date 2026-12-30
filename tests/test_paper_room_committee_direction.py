"""Historic votes are compared only with the named review's own saved assessment."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import frame as base_frame
from agents.analysis_team_answers import answer
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route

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
