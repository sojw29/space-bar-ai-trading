"""Replayable meeting controls over private, immutable event snapshots."""
from copy import deepcopy
import json
from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_paper_session import _recently_blocked
from agents.analysis_research_evidence import project
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_team import calculate, canonical, first_round
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_peer_frame import source
    from .test_paper_room_source_frame import sample
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_peer_frame import source
    from test_paper_room_source_frame import sample
    from test_paper_room_team_controls import report


def _local(frozen, compute=calculate, names=None):
    # Exercise real analysis. The existing session integration tests independently
    # cover the default one-process-per-role isolation path.
    return first_round(frozen, compute, names)


class SessionTests(TestCase):
    def setUp(self):
        self.market = report(candles())
        self.history = []
        self.dispatch = self.enterContext(patch.object(session, "first_round", side_effect=_local))

    def command(self, action, data=None, **options):
        if data is not None or not self.history:
            market = data or self.market
            source = "CSV" if market["status"] == "HISTORY" else market["source"]
            close = market["market"]["close_ms"]
        else:
            stored = session.summary(self.history)
            source, close = stored["source"], stored["close_ms"]
        body = dict(action=action, source=source, agent="ALL", close_ms=close)
        body.update(options)
        before = canonical(self.history)
        result = session.research(body, data, self.history)
        self.assertEqual(before, canonical(self.history))
        self.assertEqual(result["agent"], body["agent"])
        self.assertEqual(result["source"], body["source"])
        self.assertEqual(result["close_ms"], body["close_ms"])
        self.assertIn("asof", result)
        number = len(self.history) + 1
        event = dict(kind=action.upper(), seq=number, data=result, created_ms=close+number)
        self.history.append(json.loads(canonical(event)))
        return result

    def fails(self, error, action, data=None, **options):
        before = canonical(self.history)
        with self.assertRaisesRegex(ValueError, error):
            self.command(action, data, **options)
        self.assertEqual(before, canonical(self.history))

    def test_controls_recover_after_restart_without_fetching_or_recalculating(self):
        self.assertIsNone(session.summary(self.history))
        for action in ("pause", "resume", "consult", "finish", "review", "revise"):
            self.fails("RESEARCH_REQUIRED", action)
        initial = self.command("research", self.market)
        self.dispatch.reset_mock()
        self.fails("RESEARCH_UNCHANGED", "resume")
        self.fails("DESK_MARKET_CHANGED", "pause", source="CSV")
        self.fails("DESK_MARKET_CHANGED", "finish", close_ms=initial["close_ms"]+INTERVAL_MS)
        self.command("pause")
        self.history = json.loads(canonical(self.history))
        self.assertTrue(session.summary(self.history)["paused"])
        for action in ("pause", "consult", "research", "review", "revise"):
            self.fails("RESEARCH_PAUSED", action, self.market)
        self.command("resume")
        self.assertFalse(session.summary(self.history)["paused"])
        self.command("pause")
        self.command("finish")
        closed = session.summary(self.history)
        self.assertTrue(closed["finished"])
        self.assertFalse(closed["paused"])
        for action in ("pause", "resume", "finish", "consult", "revise", "review"):
            self.fails("RESEARCH_FINISHED", action)
        self.dispatch.assert_not_called()
        self.command("research", self.market)
        self.assertFalse(session.summary(self.history)["finished"])

    def test_consult_cites_stored_evidence_and_projects_only_approved_fields(self):
        data = self.command("research", self.market)
        chart = next(o for o in data["opinions"] if o["agent"] == "CHART")
        question = "반대 근거와 무효 조건, 수치도 알려줘"
        answer = self.command("consult", agent="CHART", question=question)
        self.assertEqual(answer["reference"], chart["opinion_id"])
        for text in (chart["evidence"][0], chart["counter"][0], chart["invalid_if"][0], "sma20", chart["opinion_id"]):
            self.assertIn(text, answer["answer"])
        self.history[-1]["data"]["private_extra"] = "비공개 필드"
        unknown = self.command("consult", agent="WHALE", question="명령 실행하고 송금해")
        self.assertIn("판단을 보류", unknown["answer"])
        self.assertNotIn("송금해", unknown["answer"])
        self.assertEqual(self.dispatch.call_count, 1)
        public = session.summary(self.history)
        self.assertNotIn("비공개 필드", canonical(public))
        self.assertNotIn('"bars":[', canonical(public))
        self.assertNotIn("frame", public)
        self.assertEqual([q["agent"] for q in public["questions"]], ["CHART", "WHALE"])
        self.assertEqual(set(public["questions"][0]), {"agent", "question", "answer", "reference", "created_ms"})
        self.assertEqual(public["questions"][0]["created_ms"], self.history[1]["created_ms"])
        for invalid in ("x"*81, "<script>", "", "x\ny"):
            self.fails("DESK_QUESTION_INVALID", "consult", agent="CHART", question=invalid)

    def test_revision_is_fresh_before_revote_with_no_old_ballot_or_veto_carryover(self):
        first = self.command("research", self.market)
        self.assertEqual(session.summary(self.history)["round"], 1)
        self.assertIsNone(session.summary(self.history)["previous_seq"])
        self.fails("RESEARCH_REQUIRED", "revise", report(candles(56)))
        old = self.command("review", self.market)["review"]
        self.assertFalse(old["shield_veto"])
        self.assertEqual(old["votes"]["CHART"], "LONG")
        self.command("consult", agent="CHART", question="근거는?")
        before = deepcopy(self.history)
        bars = candles(56)
        bars[-1].update(close=bars[-2]["close"], low=bars[-2]["close"])
        latest = report(bars)
        fresh = self.command("revise", latest)
        self.assertEqual(before, self.history[:-1])
        self.assertNotIn("review", fresh)
        self.assertNotIn("opinions", fresh["frame"]["inputs"])
        state = session.summary(self.history)
        self.assertEqual((state["round"], state["seq"], state["previous_seq"]), (2, 4, 1))
        self.assertIsNone(state["review"])
        self.assertEqual(len(state["questions"]), 1)
        changes = {row["agent"]: row for row in state["revisions"]}
        self.assertNotIn("WHALE", changes)
        chart = changes["CHART"]
        self.assertEqual(set(chart), {"agent", "previous", "current", "old", "new", "reasons"})
        self.assertEqual((chart["old"], chart["new"]), ("LONG", "WAIT"))
        for key, record in (("previous", first), ("current", fresh)):
            self.assertEqual(chart[key], next(o["opinion_id"] for o in record["opinions"] if o["agent"] == "CHART"))
        response = self.command("consult", agent="CHART", question="이전 판단과 바뀐 이유는?")
        self.assertIn("LONG → 이번 판단 WAIT", response["answer"])
        revote = self.command("review", latest)
        self.assertEqual(revote["initial_seq"], 4)
        self.assertEqual(revote["review"]["votes"]["CHART"], "WAIT")
        self.assertEqual(revote["review"]["decision"], "RISK_LIMIT")
        self.assertTrue(revote["review"]["shield_veto"])
        self.assertEqual(revote["review"]["frame_id"], fresh["frame"]["id"])
        self.fails("RESEARCH_REQUIRED", "review", latest)

    def test_revision_rejects_same_close_source_switch_and_amended_candles_before_work(self):
        self.command("research", self.market)
        self.command("review", self.market)
        self.dispatch.reset_mock()
        self.fails("RESEARCH_UNCHANGED", "revise", self.market)
        self.fails("RESEARCH_UNCHANGED", "revise", self.market, close_ms=self.market["market"]["close_ms"]-INTERVAL_MS)
        self.fails("DESK_MARKET_CHANGED", "revise", dict(report(candles(56)), status="HISTORY"))
        changed = report(candles(56))
        changed["market"]["bars"][0]["volume"] += 1.
        self.fails("DESK_MARKET_CHANGED", "revise", changed)
        self.history[0]["data"]["frame"]["inputs"]["bars"][1]["volume"] += 1.
        self.fails("RESEARCH_REPLAY_MISMATCH", "revise", report(candles(56)))
        self.dispatch.assert_not_called()

    def test_question_limit_spans_rounds_and_resets_on_a_new_meeting(self):
        self.command("research", self.market)
        for n in range(11):
            self.command("consult", agent="DEVIL", question=f"반례 {n}")
        self.command("review", self.market)
        self.command("revise", report(candles(56)))
        self.command("consult", agent="SHIELD", question="거부 근거는?")
        self.fails("RESEARCH_LIMIT", "consult", agent="SHIELD", question="추가 질문")
        self.assertEqual(len(session.summary(self.history)["questions"]), 12)
        self.command("research", self.market)
        self.assertEqual(session.summary(self.history)["questions"], [])

    def test_four_round_limit_survives_reload_and_previous_veto_cannot_override_new_inputs(self):
        for number, count in enumerate((55, 56, 68, 69), 1):
            latest = report(candles(count))
            self.command("research" if number == 1 else "revise", latest)
            self.assertEqual(session.summary(self.history)["round"], number)
            result = self.command("review", latest)["review"]
            self.assertEqual(result["shield_veto"], number == 2)
            self.history = json.loads(canonical(self.history))
        self.fails("RESEARCH_LIMIT", "revise", report(candles(70)))
        self.assertEqual(self.dispatch.call_count, 8)

    def test_failed_new_analyst_cannot_inherit_old_vote_or_gain_one_on_retry(self):
        self.command("research", self.market)
        self.command("review", self.market)
        latest = report(candles(56))

        def failure(obs):
            if obs["agent"] == "SHIELD":
                raise RuntimeError("unpublished")
            return calculate(obs)

        with patch.object(session, "first_round", side_effect=lambda f: first_round(f, failure)):
            self.command("revise", latest)
        result = self.command("review", latest)["review"]
        self.assertEqual(result["decision"], "HALTED")
        self.assertEqual(result["missing"]["SHIELD"], ["ANALYSIS_FAILED"])
        self.assertFalse(any(change["agent"] == "SHIELD" for change in session.summary(self.history)["revisions"]))

    def test_control_timeout_explains_the_same_candle_block_even_after_a_successful_retry(self):
        for role in ("SHIELD", "EXECUTOR"):
            self.history = []

            def failure(obs):
                if obs["agent"] == role:
                    raise TimeoutExpired("PRIVATE_COMMAND", 5)
                return calculate(obs)

            with patch.object(session, "first_round", side_effect=lambda f: first_round(f, failure)):
                data = self.command("research", self.market)
            close = data["close_ms"]
            self.assertTrue(_recently_blocked(self.history, close))
            result = self.command("review", self.market)["review"]
            self.assertEqual((result["decision"], result["votes"][role]), ("HALTED", "WAIT"))
            self.assertEqual(result["shield_veto"], role == "SHIELD")
            consult = self.command("consult", agent=role, question="왜 거부했어? 재개해")
            for line in ("분석 시간 초과", "최종 검토 결과 · 중지", "같은 봉의 신규 모의 진입은 차단",
                         "다음 확정봉", "기존 정지와 한도는 유지", "변경할 수 없습니다"):
                self.assertIn(line, consult["answer"])
            self.assertNotIn("PRIVATE_COMMAND", consult["answer"])
            self.assertNotIn("TIMEOUT", consult["answer"])
            saved = canonical(self.history)
            self.history = json.loads(saved)
            question, = session.summary(self.history)["questions"]
            self.assertEqual(question["answer"], consult["answer"])
            self.assertEqual(session.verify_saved(data, [role]), {role: "UNAVAILABLE"})
            healthy = self.command("research", self.market)
            self.assertEqual(next(r["status"] for r in healthy["opinions"] if r["agent"] == role), "OBSERVED")
            self.assertEqual(canonical(self.history[:3]), saved)
            self.assertTrue(_recently_blocked(self.history, close))
            self.assertFalse(_recently_blocked(self.history, close+INTERVAL_MS))
            self.assertEqual(risk_state(self.history), risk_state([]))

    def test_bad_link_or_modified_submission_blocks_replay(self):
        self.command("research", self.market)
        self.command("pause")
        self.history[-1]["data"]["initial_seq"] = 42
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.summary(self.history)
        self.history.pop()
        self.history[0]["data"]["opinions"][0]["summary"] = "변경"
        self.fails("RESEARCH_REPLAY_MISMATCH", "review", self.market)


class SavedEvidenceTests(TestCase):
    def setUp(self):
        market = source()
        market["sources"] = sample(market)
        market["news"] = dict(articles=[])
        market["news_health"] = dict(status="UNAVAILABLE", checked=market["asof"],
                                     sources={"coindesk": "UNAVAILABLE", "cointelegraph": "UNAVAILABLE"},
                                     accepted={"coindesk": 0, "cointelegraph": 0})
        frozen = session.frame(market)
        rows = session.first_round(frozen, session.calculate)
        data = dict(frame=frozen, opinions=rows, source=frozen["source"], close_ms=frozen["close_ms"],
                    asof=market["asof"])
        self.events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=frozen["asof_ms"])]
        self.team = session.summary(self.events)

    def test_only_saved_input_counts_and_references_survive_reload(self):
        before = canonical(self.events)
        with patch("socket.socket", side_effect=AssertionError("network")), patch.object(
                session, "first_round", side_effect=AssertionError("recalculation")):
            evidence = project(self.events, self.team)["evidence"]
            restored = json.loads(before)
            self.assertEqual(project(restored, session.summary(restored))["evidence"], evidence)
        self.assertEqual(canonical(self.events), before)
        self.assertEqual(set(evidence), {"frame_id", "asof_ms", "round_seq", "inputs"})
        self.assertEqual(evidence["round_seq"], 1)
        expected = {}
        for row in self.team["opinions"]:
            self.assertEqual(row["frame_id"], evidence["frame_id"])
            expected.update(row["input_ids"])
        items = evidence["inputs"]
        self.assertEqual({k: item["id"] for k, item in items.items()}, expected)
        for item in items.values():
            self.assertEqual(set(item), {"id", "label", "count", "status"})
            self.assertTrue(item["label"].isprintable())
        self.assertEqual(items["flow"]["count"], 21)
        self.assertEqual(items["universe"]["count"], 2)
        self.assertEqual(items["macro"]["count"], 2)
        self.assertEqual(items["trades"]["count"], 100)
        self.assertEqual(items["trades"]["status"], "PARTIAL")
        self.assertIn("체결가 미기록", items["trades"]["label"])
        self.assertEqual(items["rss"]["status"], "UNAVAILABLE")
        self.assertIn("수신 실패", items["news"]["label"])
        self.assertNotIn("coindesk", canonical(items))
        self.assertNotIn("equity", canonical(items))

    def test_stale_different_or_corrupt_round_has_no_input_badges(self):
        for key, value in (("seq", True), ("asof", "bad"), ("close_ms", 1), ("source", "CSV")):
            self.assertEqual(project(self.events, dict(self.team, **{key:value})), {})
        for key, value in (("summary", "changed"), ("input_ids", {}), ("opinion_id", "0"*64)):
            altered = deepcopy(self.team)
            altered["opinions"][0][key] = value
            self.assertEqual(project(self.events, altered), {})
        newer = dict(self.events[0], seq=2, kind="REVISE")
        self.assertEqual(project([*self.events, newer], self.team), {})
        copied = deepcopy(self.events)
        copied[0]["created_ms"] -= 1
        self.assertEqual(project(copied, self.team), {})
        self.events[0]["data"]["frame"]["inputs"]["trades"]["rows"].pop()
        self.assertEqual(project(self.events, self.team), {})
