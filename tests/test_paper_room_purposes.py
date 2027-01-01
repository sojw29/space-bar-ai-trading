"""Purpose is a private report selector, never an analyst input or an order."""
from copy import deepcopy
from unittest.mock import patch

from agents.analysis_committee_archive import archive
from agents.analysis_meeting_purposes import PURPOSES, meeting_purposes, requested
from agents.analysis_review_memory import valid
from agents.analysis_team import calculate, first_round
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route
from agents.analysis_team_session import project_agenda, verify_saved

if __package__:
    from .test_paper_room_schedule import ScheduleFixture
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_schedule import ScheduleFixture
    from test_paper_room_team_controls import report


class MeetingPurposes(ScheduleFixture):
    def setUp(self):
        super().setUp()
        self.advance(0)
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline")))

    def command(self, action, version, **kwargs):
        return dict(action=action, request_id=f"{version+1:032x}", owner=self.owner,
                    expected=version, source="BYBIT", agent="ALL", close_ms=self.close, **kwargs)

    def read(self, action, version, **kwargs):
        query = dict(action=action, owner=self.owner, expected=version, **kwargs)
        return self.scheduler.handle(self.cookie, query)[action]

    def send(self, *args, **kwargs):
        result = self.scheduler.handle(self.cookie, self.command(*args, **kwargs))
        self.assertIsNone(result["scene_error"])
        self.assertIsNone(result["audit_error"])
        self.assertTrue(result["paper_only"])
        self.assertFalse(result["orders_enabled"])
        self.assertEqual(result["paper"]["history"], [])
        return result["team"]

    def test_only_research_accepts_one_exact_manual_purpose(self):
        initial = self.command("research", 0)
        invalid = [dict(initial, purpose=p) for p in ("", "direct", 1, True, [], {}, None, "ALL", "MARKET ")]
        invalid.extend([dict(initial, schedule_topics=["weekly"]), dict(initial, purposes=["LOSS"]),
                        dict(initial, purpose="DIRECT", agenda=[]), dict(initial, purpose="DIRECT", score=1),
                        dict(initial, purpose="DIRECT", focus=[{"agent": "SHIELD", "task": "VERIFY"}])])
        invalid.extend(dict(initial, action=k, purpose="ASSET")
                       for k in ("review", "revise", "finish", "run", "convene", "submit"))
        for body in invalid:
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "DESK_REQUEST_INVALID"):
                self.scheduler.handle(self.cookie, body)
        self.assertEqual(self.source.calls, 0)
        self.assertEqual(self.view()["version"], 0)

    def test_each_purpose_cites_the_same_independent_round_and_does_not_revote(self):
        prior = self.send("research", 0)
        self.assertNotIn("agenda", prior)
        self.assertNotIn("focus", prior)
        extra = dict(MARKET="NOVA", CANDIDATE="DEVIL", ASSET="FLOW", EMERGENCY="WHALE",
                     POSITION="AUDITOR", LOSS="EXECUTOR", STRATEGY="QUANT", WEEKLY="MEMORY",
                     MONTHLY="NOVA", DIRECT="SECRETARY")
        for i, p in enumerate(PURPOSES, 1):
            with self.subTest(purpose=p):
                current = self.send("research", i, purpose=p)
                section, = current["agenda"]
                self.assertEqual(section["purpose"], p)
                self.assertEqual(prior["opinions"], current["opinions"])
                refs = {o["agent"]: o["opinion_id"] for o in prior["opinions"]}
                self.assertEqual(refs[section["agent"]], section["reference"])
                self.assertTrue(1 <= len(section["lines"]) <= 5)
                self.assertIsNone(current["review"])
                members = {item["agent"] for item in current["focus"]}
                required = {"ATLAS", "SHIELD", section["agent"]}
                self.assertTrue(required | {extra[p]} <= members)
                self.assertTrue(2 <= len(members-required) <= 4)
                self.assertEqual(len(members), len(current["focus"]))
                for item in current["focus"]:
                    self.assertEqual(set(item), {"agent", "reference", "purposes", "task"})
                    self.assertEqual(item["reference"], refs[item["agent"]])
                    self.assertEqual(item["purposes"], [p])
                if p == "POSITION":
                    # The opinion covers the verified observer ledger. A flat
                    # personal account does not make that written opinion incomplete.
                    self.assertEqual(section["status"], "INSUFFICIENT")
                    self.assertEqual(current["focus"][0]["task"], "CONDITIONS")
        self.assertNotIn("agenda", self.send("research", len(PURPOSES)+1))

    def test_suggested_tasks_use_real_brief_answers_and_cannot_cast_a_vote(self):
        team = self.send("research", 0, purpose="STRATEGY")
        events = self.desk.journal.read(self.cookie, self.owner)
        self.assertNotIn("focus", events[0]["data"])
        self.assertEqual([(item["agent"], item["task"]) for item in team["focus"]], [
            ("STRATEGY", "GAPS"), ("ATLAS", "CONDITIONS"), ("SHIELD", "CONDITIONS"),
            ("QUANT", "GAPS"), ("CHART", "VERIFY"), ("DEVIL", "COUNTER")])
        rows = {row["agent"]: row for row in team["opinions"]}
        for item in team["focus"]:
            name, task = item["agent"], item["task"]
            question = dict(agent=name, task=task, round_seq=1, reply_seq=0, question="작성한 의견을 설명해 줘.")
            reply, = prepare(question, events)["replies"]
            self.assertEqual(reply["reference"], item["reference"])
            field = dict(GAPS="missing", VERIFY="evidence", CONDITIONS="invalid_if", COUNTER="counter")[task]
            self.assertIn(rows[name][field][0], reply["answer"])
            self.assertEqual(reply["verification"], "MATCH" if task == "VERIFY" else "NONE")
        self.assertEqual(self.view()["version"], 1)
        reviewed = self.send("review", 1)
        self.assertEqual(reviewed["focus"], team["focus"])
        self.assertEqual(set(reviewed["review"]["votes"]), set(rows))
        self.assertFalse(reviewed["review"]["used_for_book"])

    def test_missing_support_and_worker_failure_override_role_specific_tasks(self):
        def fail(obs):
            if obs["agent"] == "DEVIL":
                raise RuntimeError("PRIVATE")
            return calculate(obs)

        self.source.data["observations"] = {}
        with patch("agents.analysis_team_session.first_round", lambda f: first_round(f, fail)):
            team = self.send("research", 0, purpose="STRATEGY")
        rows = {row["agent"]: row for row in team["opinions"]}
        tasks = {item["agent"]: item["task"] for item in team["focus"]}
        for name, state in (("DEVIL", "ERROR"), ("SHIELD", "INSUFFICIENT"), ("QUANT", "PARTIAL")):
            self.assertEqual(rows[name]["status"], state)
            self.assertEqual(tasks[name], "GAPS")
        self.assertEqual(tasks["CHART"], "VERIFY")
        self.assertNotIn("PRIVATE", str(team))
        self.assertTrue(self.send("review", 1)["review"]["shield_veto"])

    def test_bad_opinion_and_briefing_links_fail_closed(self):
        team = self.send("research", 0, purpose="ASSET")
        events = self.desk.journal.read(self.cookie, self.owner)
        invalid = {"agenda_error": "AGENDA_INVALID"}
        wrong = deepcopy(team)
        wrong["opinions"][0]["opinion_id"] = team["opinions"][1]["opinion_id"]
        self.assertEqual(project_agenda(events, wrong), invalid)
        for change in (dict(reference="wrong"), dict(purpose="MARKET"), dict(agent="DEVIL")):
            with patch("agents.analysis_meeting_agenda.briefing", return_value=[dict(team["agenda"][0], **change)]):
                self.assertEqual(project_agenda(events, team), invalid)
        events[0]["data"]["opinions"][0]["summary"] = "changed without a matching opinion ID"
        self.assertEqual(project_agenda(events, team), invalid)

    def test_retry_cannot_remove_or_replace_a_saved_choice(self):
        first = self.send("research", 0, purpose="DIRECT")
        attempts = self.source.calls
        self.assertEqual(self.send("research", 0, purpose="DIRECT"), first)
        for mismatch in ({}, {"purpose": "WEEKLY"}):
            with self.assertRaisesRegex(OverflowError, "TEAM_REQUEST_CONFLICT"):
                self.send("research", 0, **mismatch)
        self.assertEqual(self.source.calls, attempts)
        self.send("research", 1)
        with self.assertRaisesRegex(OverflowError, "TEAM_REQUEST_CONFLICT"):
            self.send("research", 1, purpose="DIRECT")
        self.assertEqual(self.view()["version"], 2)

    def test_revision_keeps_initial_purpose_and_references_the_new_opinion(self):
        before = self.send("research", 0, purpose="ASSET")
        self.send("review", 1)
        self.advance(1)
        after = self.send("revise", 2)
        earlier, = before["agenda"]
        current, = after["agenda"]
        self.assertEqual(current["purpose"], "ASSET")
        self.assertNotEqual(earlier["reference"], current["reference"])
        self.assertEqual(current["reference"], next(o["opinion_id"] for o in after["opinions"]
                                                    if o["agent"] == "CHART"))
        refs = {row["agent"]: row["opinion_id"] for row in after["opinions"]}
        for item in after["focus"]:
            self.assertEqual(item["purposes"], ["ASSET"])
            self.assertEqual(item["reference"], refs[item["agent"]])
        self.assertTrue({i["reference"] for i in before["focus"]}.isdisjoint(refs.values()))
        events = self.desk.journal.read(self.cookie, self.owner)
        self.assertEqual(project_agenda(events, before), {"agenda_error": "AGENDA_INVALID"})
        self.send("review", 3)
        finished = self.send("finish", 4)
        self.assertEqual(self.view()["team"], finished)
        self.advance(2)
        self.send("research", 5, purpose="WEEKLY")
        saved, = self.read("archive", 6)["items"]
        self.assertEqual((saved["initial_seq"], saved["seq"], saved["purposes"]), (3, 4, ["ASSET"]))
        frozen = self.read("recall", 6, round_seq=6)
        self.assertEqual(frozen["archive"]["items"], [saved])
        self.advance(8)
        self.scheduler.handle(self.cookie, dict(action="audit", owner=self.owner, expected=6, request_id="a"*32))
        assessed, = self.read("archive", 7)["items"]
        self.assertEqual(assessed["purposes"], ["ASSET"])
        self.assertEqual(assessed["assessment"]["audit_seq"], 7)
        self.assertEqual(self.read("recall", 7, round_seq=6)["archive"], frozen["archive"])
        original = self.desk.journal.read(self.cookie, self.owner)
        for bad in ({"purpose": "UNTRUSTED"}, {"schedule_topics": ["weekly"]}):
            corrupt = deepcopy(original)
            corrupt[0]["data"].update(bad)
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                archive(corrupt, self.now)

    def test_one_meeting_for_multiple_automatic_triggers_and_no_retroactive_type(self):
        with self.running():
            self.now -= 1
            self.now = self.save(config=self.config())["next_ms"]
            self.scheduler.tick()
            initial = self.view()
            self.assertEqual(initial["version"], 3)
            self.assertEqual([r["purpose"] for r in initial["team"]["agenda"]], ["MARKET"])
            self.assertEqual(initial["schedule"]["history"][0]["topics"], ["morning", "evening"])
            self.save(1, enabled=False)
            self.assertEqual(self.read("archive", 3)["items"][0]["purposes"], ["MARKET"])
            events = self.desk.journal.read(self.cookie, self.owner)
            self.assertEqual(events[0]["data"].pop("schedule_topics"), ["morning", "evening"])
            self.assertNotIn("purposes", archive(events, self.now)["items"][0])
        self.assertEqual(meeting_purposes(dict(source="BYBIT", schedule_topics=[
            "weekly", "monthly", "positions", "movement", "interval", "morning", "evening"])),
            ["MARKET", "EMERGENCY", "POSITION", "WEEKLY", "MONTHLY"])
        for invalid in (["audit"], [], ["morning", "morning"], "weekly", [None]):
            with self.assertRaisesRegex(ValueError, "AGENDA_INVALID"):
                meeting_purposes(dict(source="BYBIT", schedule_topics=invalid))

    def test_same_close_emergency_and_briefings_share_one_canonical_focus(self):
        bars = self.source.data["market"]["bars"]
        bars[-1]["close"] += 1
        bars[-1]["high"] += 1
        self.source.data = report(bars)
        with self.running():
            self.now -= 1
            self.now = self.save(config=dict(self.config(), movement_bps=25))["next_ms"]
            self.scheduler.tick()
            result = self.view()
        self.assertEqual(result["version"], 3)
        self.assertEqual(result["schedule"]["history"][0]["topics"], ["morning", "evening", "movement"])
        team = result["team"]
        self.assertTrue(team["finished"])
        both = ["MARKET", "EMERGENCY"]
        self.assertEqual([s["purpose"] for s in team["agenda"]], both)
        self.assertEqual(len(team["focus"]), 7)
        self.assertEqual({i["agent"]: i["purposes"] for i in team["focus"]}, dict(
            ATLAS=both, SHIELD=both, NOVA=["MARKET"], PULSE=both, FLOW=both,
            WHALE=["EMERGENCY"], DEVIL=["EMERGENCY"]))

    def test_optional_report_failure_does_not_hide_the_risk_stop(self):
        self.send("research", 0, purpose="EMERGENCY")
        with patch("agents.analysis_meeting_agenda.briefing", side_effect=ValueError("PRIVATE")):
            stopped = self.scheduler.handle(self.cookie, dict(action="risk_stop", owner=self.owner,
                                                              expected=1, request_id="b"*32))
            self.assertTrue(stopped["risk"]["halted"])
            self.assertEqual(stopped["team"]["agenda_error"], "AGENDA_INVALID")
            self.assertNotIn("agenda", stopped["team"])
            self.assertNotIn("focus", stopped["team"])
            self.assertNotIn("PRIVATE", str(stopped))
        self.assertEqual(self.view()["team"]["agenda"][0]["purpose"], "EMERGENCY")

    def test_memory_filters_completed_purposes_before_selecting_latest_review_and_audit(self):
        for i, choice in enumerate(({"purpose": "STRATEGY"}, {"purpose": "EMERGENCY"}, {})):
            self.send("research", i*3, **choice)
            self.send("review", i*3+1)
            self.send("finish", i*3+2)
        self.advance(7)
        self.scheduler.handle(self.cookie, dict(action="audit", owner=self.owner, expected=9, request_id="a"*32))
        self.advance(8)
        self.send("research", 10, purpose="DIRECT")
        saved = self.desk.journal.read(self.cookie, self.owner)[-1]["data"]
        self.assertEqual(verify_saved(saved, ["MEMORY"]), {"MEMORY": "MATCH"})
        records = [r for r in saved["frame"]["inputs"]["memory"] if r["kind"] == "REVIEW"]
        self.assertEqual([r.get("purposes") for r in records], [["STRATEGY"], ["EMERGENCY"], None])
        for candidate in ([], None, "STRATEGY", ["STRATEGY"]*2, ["BAD"], ["LOSS", "MARKET"]):
            self.assertFalse(valid(dict(records[0], purposes=candidate), self.close))
        self.assertEqual(self.read("recall", 11, round_seq=11)["included"], [8, 5, 2])
        examples = (
            ("지난 전략 개발 회의 결과", "원본 2번"),
            ("긴급 시장 대응 회의 #5 결과", "원본 5번"),
            ("지난 회의 결과", "원본 8번"),
            ("긴급회의 #2 결과", "목적과 조회 조건"),
            ("지난 월간 투자위원회 결과", "목적과 조회 조건"),
            ("지난 전략 개발 회의와 긴급회의 비교", "목적을 하나만"),
        )
        for version, (question, wanted) in enumerate(examples, 11):
            self.assertEqual(route(question), dict(view="BRIEF", agent="MEMORY", task="ASK"))
            command = dict(self.command("consult", version), agent="MEMORY", question=question)
            answer = self.scheduler.handle(self.cookie, command)["team"]["questions"][-1]["answer"]
            self.assertIn(wanted, answer)
            self.assertEqual(answer.count("원본 "), int(wanted.startswith("원본")))
            if not wanted.startswith("원본"):
                self.assertNotIn("연구 검토", answer)

    def test_history_recognizes_specific_names_only(self):
        names = ("정기시장브리핑", "신규투자후보회의", "특정종목분석회의", "긴급회의",
                 "보유포지션검토회의", "손실원인분석회의", "전략개발회의", "주간성과평가회의",
                 "월간투자위원회", "사용자직접소집회의")
        for name, purpose in zip(names, PURPOSES, strict=True):
            self.assertEqual(requested(f"지난{name}결과"), [purpose])
            self.assertEqual(route(f"지난 {name} 결과")["agent"], "MEMORY")
        self.assertEqual(requested("지난BTC분석회의"), ["ASSET"])
        for phrase in ("지난회의의손실원인", "분석회의", "어제회의", "주간성과"):
            self.assertEqual(requested(phrase), [])

    def test_numbered_committee_and_briefing_names_filter_the_exact_assessed_review(self):
        for i, purpose in enumerate(("MONTHLY", "MARKET", "MONTHLY")):
            self.send("research", i*3, purpose=purpose)
            self.send("review", i*3+1)
            self.send("finish", i*3+2)
        self.advance(7)
        self.scheduler.handle(self.cookie, dict(action="audit", owner=self.owner, expected=9, request_id="a"*32))
        self.advance(8)
        self.send("research", 10, purpose="DIRECT")
        examples = (
            ("월간 투자위원회 #2 결과", 2), ("2번 월간 투자위원회", 2),
            ("지난 월간 투자위원회 번호 8번 결과", 8), ("시장 브리핑 #5", 5),
            ("5번 정기 시장 브리핑", 5), ("15인 정기 시장 브리핑 5번 결과", 5),
            ("정기 시장 회의 #5 결과", 5),
            ("시장 브리핑 #2 결과", None), ("월간 투자위원회 #5 결과", None),
            ("월간 투자위원회 #2와 #8 결과", None), ("시장 브리핑 #05 결과", None),
            ("월간 투자위원회와 시장 브리핑 #2 비교", None),
        )
        for version, (text, target) in enumerate(examples, 11):
            with self.subTest(question=text):
                body = dict(self.command("consult", version), agent="MEMORY", question=text)
                answer = self.scheduler.handle(self.cookie, body)["team"]["questions"][-1]["answer"]
                self.assertEqual(route(text), dict(view="BRIEF", agent="MEMORY", task="ASK"))
                if target:
                    self.assertIn(f"연구 검토 {target}번", answer)
                    self.assertIn(f"평가 기록 10번 · 원본 {target}번", answer)
                else:
                    self.assertNotRegex(answer, "연구 검토|평가 기록|원본|%")
                    self.assertRegex(answer, "번호|찾지 못|하나만")

    def test_explicit_research_navigation_only_suggests_one_purpose(self):
        names = ("정기 시장 브리핑", "신규 투자 후보 회의", "비트코인 종목 분석 회의", "BTC 긴급회의",
                 "보유 포지션 검토 회의", "손실 원인 분석 회의", "전략 개발 회의", "주간 성과 평가 회의",
                 "월간 투자위원회", "회의")
        for name, purpose in zip(names, PURPOSES, strict=True):
            result = self.scheduler.handle(self.cookie, dict(action="assist", expected=0, owner=self.owner,
                                           question=f"15인 {name} 열어 줘."))
            self.assertEqual(result["suggestion"], dict(view="RESEARCH", purpose=purpose))
        self.assertEqual(self.view()["version"], 0)
        self.assertEqual(self.source.calls, 0)
        self.assertEqual(route("비트코인 긴급회의 열어줘."), dict(view="MEETING"))
        self.assertEqual(route("15인 ETH 긴급회의 열어줘"), dict(view="NO_MARKET"))
        for other in ("1 5인 BTC 회의 소집", "15인 회의 결과", "15인 BTC 회의 열고 매수해",
                      "7인 비트코인 회의 열어줘", "15인 가짜 회의 열어줘", "15인 매수 회의 소집"):
            self.assertNotEqual(route(other)["view"], "RESEARCH")
