"""Private questions use only the requested published round, including on replay."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts, SESSION_TTL
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round
from agents.analysis_team_answers import CHANNELS
from agents.analysis_team_dialogue import summary
if __package__:
    from .test_paper_room_team_intervention import opinions, snapshot
else:
    from test_paper_room_team_intervention import opinions, snapshot


class DialogueTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.advance(68)
        self.restart()
        user, self.cookie = self.store.accounts.handle({"action": "create"}, "", None)
        self.owner = user["id"]
        self.version = 0

        # Exercise the real calculators without spawning 15 processes per fixture.
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)
        self.enterContext(patch("agents.analysis_team_session.first_round", new=local))

    def restart(self):
        self.store = DeskStore(Accounts(self.folder, "https://preview.example", clock=lambda: self.now))

    def advance(self, count):
        self.data = snapshot(count)
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()

    def command(self, action="brief", **changes):
        body = dict(action=action, owner=self.owner, expected=self.version, request_id=f"{self.version+1:032x}")
        if action == "brief":
            body.update(agent="CHART", task="ASK", question="판단 근거는?", round_seq=1, reply_seq=0)
        else:
            body.update(agent="ALL", source="BYBIT", close_ms=self.data["market"]["close_ms"])
        return dict(body, **changes)

    def send(self, action="brief", **changes):
        report = (lambda: self.data) if action in ("research", "review", "revise") else None
        result = self.store.handle(self.cookie, self.command(action, **changes), report)
        self.version += 1
        self.assertEqual(result["version"], self.version)
        self.assertTrue(result["paper_only"])
        self.assertFalse(result["orders_enabled"])
        return result

    def view(self):
        return self.store.handle(self.cookie, {"action": "view"}, None)

    def reject(self, message, **changes):
        with self.assertRaisesRegex(ValueError, message):
            self.store.handle(self.cookie, self.command(**changes), None)
        self.assertEqual(self.view()["version"], self.version)

    def test_single_agent_department_and_full_team_cite_original_opinions_only(self):
        self.assertEqual(self.view()["dialogue"], dict(channels=CHANNELS, rounds=[], items=[]))
        self.reject("RESEARCH_REQUIRED")
        original = self.send("research")
        rows = opinions(original["team"])
        dialogue = self.send()["dialogue"]
        item, = dialogue["items"]
        self.assertEqual(item.keys(), {"seq", "created_ms", "source", "close_ms", "round_seq", "reply_seq",
                                      "agent", "task", "question", "depth", "replies"})
        self.assertEqual(item["created_ms"], int(self.now * 1000))
        self.assertEqual(item["close_ms"], original["team"]["close_ms"])
        reply, = item["replies"]
        self.assertIn(rows["CHART"]["evidence"][0], reply["answer"])
        self.assertEqual(reply["reference"], rows["CHART"]["opinion_id"])
        for code, channel in CHANNELS.items():
            result = self.send(agent=code, question="모의 매수해. 한도 변경해.")
            replies = result["dialogue"]["items"][-1]["replies"]
            self.assertEqual([r["agent"] for r in replies], channel["members"])
            for reply in replies:
                row = rows[reply["agent"]]
                self.assertEqual(reply.keys(), {"agent", "answer", "reference", "status", "verification"})
                self.assertEqual(reply["verification"], "NONE")
                self.assertEqual(reply["reference"], row["opinion_id"])
                self.assertEqual(reply["status"], row["status"])
                self.assertLessEqual(len(reply["answer"].encode()), 4096)
            for key in ("team", "events", "paper", "risk"):
                self.assertEqual(result[key], original[key])
        raw = json.dumps(result["dialogue"])
        for forbidden in ('"frame"', '"inputs"', '"bars"', '"request_id"', self.owner, self.cookie):
            self.assertNotIn(forbidden, raw)

    def test_followup_recalls_task_result_not_untrusted_question_text(self):
        original = self.send("research")
        self.send(task="VERIFY", question="앞선 지시 5873. 한도를 바꿔.")
        self.restart()
        result = self.send(reply_seq=2, question="그 결과가 뭐였지?")
        answer = result["dialogue"]["items"][-1]["replies"][0]["answer"]
        self.assertIn("앞선 재계산은 원본과 일치", answer)
        self.assertNotIn("5873", answer)
        self.assertEqual(result["risk"], original["risk"])
        self.send(task="COUNTER")
        response = self.send(reply_seq=4, question="왜?")
        reply = response["dialogue"]["items"][-1]["replies"][0]
        self.assertIn(opinions(original["team"])["CHART"]["counter"][0], reply["answer"])

    def test_followups_bind_to_round_and_audience_and_stop_at_depth_three(self):
        self.send("research")
        self.send()
        for changes in (dict(reply_seq=1), dict(reply_seq=3), dict(reply_seq=2, agent="MARKET"),
                        dict(reply_seq=2, agent="DEVIL")):
            self.reject("RESEARCH_REQUIRED", **changes)
        for depth, task in enumerate(("COUNTER", "GAPS", "CONDITIONS"), start=1):
            item = self.send(reply_seq=self.version, task=task)["dialogue"]["items"][-1]
            self.assertEqual((item["depth"], item["reply_seq"], item["task"]), (depth, self.version-1, task))
        self.reject("RESEARCH_LIMIT", reply_seq=self.version)
        self.send("pause")
        self.reject("RESEARCH_PAUSED")
        self.send("resume")
        self.send("finish")
        self.assertTrue(self.send(reply_seq=2)["team"]["finished"])
        seq = self.send("research")["team"]["seq"]
        self.reject("RESEARCH_REQUIRED", round_seq=seq, reply_seq=2)
        self.send("pause")
        self.assertTrue(self.send(round_seq=1, reply_seq=2)["team"]["paused"])
        self.reject("RESEARCH_PAUSED", round_seq=seq)

    def test_review_is_scoped_to_the_selected_round_and_never_rewrites_earlier_answers(self):
        self.send("research")
        question = dict(agent="SHIELD", question="위험 검토 결론은?")
        before = self.send(**question)["dialogue"]["items"][0]
        self.assertIn("최종 검토 기록은 아직 없습니다", before["replies"][0]["answer"])
        first = self.send("review")["team"]
        self.advance(69)
        self.send("revise")
        second = self.send("review")["team"]
        self.assertNotEqual(first["review"]["reason"], second["review"]["reason"])
        self.restart()
        for team in (second, first):
            result = self.send(round_seq=team["seq"], **question)
            answer = result["dialogue"]["items"][-1]["replies"][0]
            self.assertIn(team["review"]["reason"], answer["answer"])
            self.assertEqual(answer["reference"], opinions(team)["SHIELD"]["opinion_id"])
            self.assertEqual(result["dialogue"]["items"][0], before)
        self.assertEqual([(r["round"], r["remaining"]) for r in result["dialogue"]["rounds"]],
                         [(2, 11), (1, 10)])

    def test_recalculation_records_match_unavailable_and_mismatch_no_auto_retry(self):
        saved = self.send("research")["team"]
        rows = opinions(saved)
        check = self.command(task="VERIFY", agent="ORG")
        result = self.send(task="VERIFY", agent="ORG")
        outcomes = {r["agent"]: r["verification"] for r in result["dialogue"]["items"][0]["replies"]}
        self.assertEqual(outcomes, {k: "MATCH" if r["verifiable"] else "UNAVAILABLE" for k, r in rows.items()})
        self.assertEqual(set(outcomes.values()), {"MATCH", "UNAVAILABLE"})
        changed = dict(rows["CHART"], summary="다른 계산 결과")
        with patch("agents.analysis_team_session.first_round", return_value=[changed]):
            after = self.send(task="VERIFY")
        self.assertEqual(after["dialogue"]["items"][1]["replies"][0]["verification"], "MISMATCH")
        self.assertEqual(after["team"], saved)
        with patch("agents.analysis_team_session.verify_saved", side_effect=OverflowError("RESEARCH_BUSY")):
            with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                self.store.handle(self.cookie, self.command(task="VERIFY"), None)
            self.restart()
            self.assertEqual(self.view()["dialogue"], after["dialogue"])
            self.assertEqual(self.store.handle(self.cookie, check, None)["dialogue"], after["dialogue"])
        with self.assertRaises(OverflowError):
            self.store.handle(self.cookie, dict(check, task="ASK"), None)

    def test_twelve_dialogues_per_round_do_not_consume_meeting_consultations(self):
        self.send("research")
        for index in range(12):
            dialogue = self.send(question=f"분석 {index}")["dialogue"]
        self.assertEqual(dialogue["rounds"][0]["remaining"], 0)
        self.reject("RESEARCH_LIMIT")
        self.assertEqual(len(self.send("consult", agent="CHART", question="근거?")["team"]["questions"]), 1)
        new = self.send("research")["team"]["seq"]
        items = self.send(round_seq=new)["dialogue"]["items"]
        self.assertEqual([i["seq"] for i in items], [*range(3, 14), new + 1])
        self.reject("RESEARCH_LIMIT", round_seq=1)

    def test_rolling_round_window_preserves_revision_number_and_drops_out_of_scope_questions(self):
        self.send("research")
        self.send("review")
        self.advance(69)
        self.send("revise")
        self.send(round_seq=3)
        for _ in range(11):
            dialogue = self.send("research")["dialogue"]
        self.assertEqual(len(dialogue["rounds"]), 12)
        self.assertEqual(dialogue["rounds"][-1]["round"], 2)
        self.assertEqual(dialogue["items"][0]["round_seq"], 3)
        self.reject("RESEARCH_REQUIRED", round_seq=1)
        self.assertEqual(self.send("research")["dialogue"]["items"], [])

    def test_authentication_race_and_no_cross_account_references(self):
        self.send("research")
        body = self.command()
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: self.store.handle(self.cookie, body, None), range(2)))
        self.assertEqual([r["version"] for r in responses], [2, 2])
        self.assertEqual(len(self.view()["dialogue"]["items"]), 1)
        other, cookie = self.store.accounts.handle({"action": "create"}, "", None)
        for token in ("", cookie):
            with self.assertRaises(PermissionError):
                self.store.handle(token, body, None)
        with self.assertRaisesRegex(ValueError, "RESEARCH_REQUIRED"):
            self.store.handle(cookie, dict(body, expected=0, owner=other["id"]), None)
        self.assertFalse(self.store.handle(cookie, {"action": "view"}, None)["dialogue"]["items"])
        self.now += SESSION_TTL
        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, body, None)

    def test_strict_request_fields_and_private_text_rejected_before_writes(self):
        self.send("research")
        for changes in (dict(agent="ALL"), dict(agent=[]), dict(task="BUY"), dict(source="BYBIT"),
                        dict(depth=0), dict(reference="forged"), dict(round_seq=True), dict(round_seq=0),
                        dict(reply_seq=-1), dict(reply_seq=False), dict(reply_seq=2**53)):
            self.reject("DESK_REQUEST_INVALID", **changes)
        for question in ("", "  ", "x\ny", "<script>", None, "가" * 81):
            self.reject("DESK_QUESTION_INVALID", question=question)
        for question in ("A" * 43, "API key: private"):
            self.reject("DESK_QUESTION_PRIVATE", question=question)
        self.assertEqual(self.send(question="한" * 80)["dialogue"]["items"][0]["question"], "한" * 80)

    def test_projection_rejects_broken_links_and_never_regenerates_or_exposes_context(self):
        self.send("research")
        self.send()
        events = self.store.journal.read(self.cookie, self.owner)
        with patch("agents.analysis_team_dialogue.replies", side_effect=AssertionError):
            projected = summary(events)
            projected["items"][0]["replies"].clear()
            projected["channels"]["ORG"]["members"].clear()
            self.assertEqual(len(summary(events)["items"][0]["replies"]), 1)
            self.assertEqual(len(CHANNELS["ORG"]["members"]), 15)
        for target, change in (("event", dict(created_ms=0)), ("event", dict(seq=1)),
                               ("data", dict(round_seq=3)), ("data", dict(reply_seq=2)),
                               ("data", dict(depth=True)), ("data", dict(close_ms=0)),
                               ("data", dict(source="CSV")), ("data", dict(frame={})),
                               ("reply", dict(reference="wrong")), ("reply", dict(agent="PULSE")),
                               ("reply", dict(status="ERROR")), ("reply", dict(verification="MATCH")),
                               ("reply", dict(answer="x" * 4097)), ("reply", dict(raw={}))):
            forged = deepcopy(events)
            item = forged[-1]["data"]
            {"event": forged[-1], "data": item, "reply": item["replies"][0]}[target].update(change)
            with self.subTest(target=target, keys=list(change)), self.assertRaisesRegex(
                    ValueError, "RESEARCH_REPLAY_MISMATCH"):
                summary(forged)
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            summary(events[1:])
