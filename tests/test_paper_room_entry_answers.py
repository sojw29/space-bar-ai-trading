"""Read the buy known to one authenticated meeting, not a later book."""
from unittest import TestCase

from agents.analysis_team_scene import scene
from agents.analysis_team_session import summary

if __package__:
    from . import test_paper_room_organization as organization
else:
    import test_paper_room_organization as organization


QUESTION = "이 회의 이전의 마지막 모의 매수 주문은 어떻게 처리됐어?"


def memory(team):
    row, = [r for r in team["opinions"] if r["agent"] == "MEMORY"]
    return row


class EntryAnswerTests(TestCase):
    def setUp(self):
        # Use the organization's original calculations, temporary
        # SQLite and network ban without collecting its test cases again.
        fx = self.fx = organization.OrganizationTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.send("convene")
        submitted = fx.send("submit")
        self.buy = fx.send("paper_buy", submission=submitted["version"], mode="LIMIT")["paper"]["pending"]

    def ask(self, team):
        fx = self.fx
        before = fx.desk.handle(fx.cookie, {"action": "view"}, None)
        fields = dict(agent="MEMORY", task="ASK", round_seq=team["seq"], reply_seq=0, question=QUESTION)
        body = dict(action="brief", owner=fx.owner, expected=fx.version, request_id=f"{fx.version+1:032x}", **fields)
        result = fx.desk.handle(fx.cookie, body, None)
        fx.version += 1
        self.assertEqual(result["version"], fx.version)
        self.assertEqual(fx.desk.handle(fx.cookie, body, None), result)
        for key in ("team", "paper", "audit", "risk", "events"):
            self.assertEqual(result[key], before[key])
        item = result["dialogue"]["items"][-1]
        self.assertEqual({k: item[k] for k in fields}, fields)
        reply, = item["replies"]
        self.assertEqual((reply["agent"], reply["reference"]), ("MEMORY", memory(team)["opinion_id"]))
        self.assertTrue(reply["answer"].endswith("의견 ID " + reply["reference"]))
        self.assertNotIn(fx.owner, reply["answer"])
        return reply["answer"]

    def test_cancel_becomes_visible_only_after_cutoff_and_only_for_its_owner(self):
        fx = self.fx
        cancelled = fx.send("paper_cancel")
        same = fx.send("research")["team"]
        self.assertNotIn("entry_last", memory(same)["metrics"])
        fx.at(56)
        accounts = fx.restart()
        saved = fx.send("research")
        team = saved["team"]
        metrics = memory(team)["metrics"]
        self.assertEqual(metrics["entry_count"], 1)
        order = metrics["entry_last"]
        self.assertEqual((order["seq"], order["submission"], order["event_seq"]), (3, 2, cancelled["version"]))
        self.assertEqual((order["status"], order["mode"], order["reason"]), ("CANCELLED", "LIMIT", "USER_CANCEL"))
        self.assertLess(order["recorded_ms"], team["close_ms"])
        self.assertEqual((order["filled"], order["remaining"], order["fees"]), (0, self.buy["quantity"], 0))
        self.assertNotIn("paper_last", metrics)
        for opinion in team["opinions"]:
            if opinion["agent"] != "MEMORY":
                self.assertNotIn("entry_last", opinion["metrics"])
        prompt = dict(action="assist", owner=fx.owner, expected=fx.version, question=QUESTION)
        other, cookie = accounts.handle({"action": "create"}, "", None)
        with self.assertRaises(PermissionError):
            fx.desk.handle(cookie, prompt, None)
        self.assertNotEqual(fx.owner, other["id"])
        blank = fx.desk.handle(cookie, {"action": "view"}, None)
        self.assertIsNone(blank["team"])
        self.assertEqual(blank["dialogue"]["items"], [])
        self.assertEqual(blank["paper"]["history"], [])
        route = fx.desk.handle(fx.cookie, prompt, None)
        self.assertEqual(route["suggestion"], dict(view="BRIEF", agent="MEMORY", task="ASK"))
        self.assertEqual(fx.desk.handle(fx.cookie, {"action": "view"}, None), saved)
        # Ask the earlier round *after* the cancellation is known to the new one.
        earlier = self.ask(same)
        self.assertIn("확인 가능한 개인 모의 매수 주문이 없습니다", earlier)
        self.assertNotIn("사용자 취소", earlier)
        text = self.ask(team)
        for part in ("매수 #3", "7인 제출 #2", "지정가", "사용자 취소", "체결량 0 BTC",
                     f'잔량 {self.buy["quantity"]:.10g} BTC', "매수 수수료 0 USDT", "기록 #4", "KST"):
            self.assertIn(part, text)
        fx.restart()
        restored = fx.desk.handle(fx.cookie, {"action": "view"}, None)
        self.assertEqual([item["replies"][0]["answer"] for item in restored["dialogue"]["items"]], [earlier, text])
        self.assertEqual(restored["paper"], saved["paper"])

    def test_research_veto_does_not_rewrite_its_own_frozen_open_order(self):
        fx = self.fx
        fx.at(56)
        result = fx.send("research")
        opened = result["team"]
        order = memory(opened)["metrics"]["entry_last"]
        self.assertEqual((order["status"], order["event_seq"]), ("OPEN", self.buy["seq"]))
        # SHIELD sees an existing observer position. That veto cancels the
        # pending personal order on commit, after the opinions were frozen.
        shield, = [row for row in opened["opinions"] if row["agent"] == "SHIELD"]
        self.assertTrue(shield["metrics"]["veto"])
        self.assertEqual(result["paper"]["history"][0]["reason"], "SHIELD_VETO")
        fx.at(57)
        later = fx.send("research")["team"]
        cancelled = memory(later)["metrics"]["entry_last"]
        self.assertEqual((cancelled["status"], cancelled["event_seq"]), ("CANCELLED", result["version"]))
        earlier = self.ask(opened)
        self.assertIn("체결 대기", earlier)
        self.assertNotIn("SHIELD 거부", earlier)
        self.assertIn("SHIELD 거부", self.ask(later))

    def test_review_cites_both_turns_without_rewriting_the_order_or_risk(self):
        fx = self.fx
        fx.send("paper_cancel")
        fx.at(56)
        published = fx.send("research")
        team = published["team"]
        reference = memory(team)["opinion_id"]
        self.ask(team)
        result = fx.send("review")
        self.assertEqual(result["team"]["opinions"], team["opinions"])
        for key in ("paper", "risk"):
            self.assertEqual(result[key], published[key])
        review = result["team"]["review"]
        self.assertTrue(review["entry_blocked"])
        self.assertFalse(review["used_for_book"] or review["orders_enabled"])
        exchanges = review["exchanges"]
        i, j = [k for k, line in enumerate(exchanges) if line["reference"] == reference]
        self.assertEqual(j, i+1)
        self.assertIn("매수 #3", exchanges[i]["text"])
        self.assertIn("사용자 취소", exchanges[j]["text"])
        self.assertIn("체결량 0 BTC", exchanges[j]["text"])
        event, = [e for e in result["scene"]["entries"] if e["kind"] == "REVIEW"]
        self.assertEqual(event["seq"], result["version"])
        self.assertEqual(event["turns"][i:j+1], [
            dict(speaker="AUDITOR", target="MEMORY", reference=reference),
            dict(speaker="MEMORY", target="AUDITOR", reference=reference),
        ])
        fx.restart()
        self.assertEqual(fx.desk.handle(fx.cookie, {"action": "view"}, None)["scene"], result["scene"])
        events = fx.desk.journal.read(fx.cookie, fx.owner)
        events[-1]["data"]["review"]["exchanges"][j]["reference"] = team["opinions"][0]["opinion_id"]
        # Even a projection rebuilt from the modified journal must fail its
        # independent cross-check of the reply against the original opinion.
        altered = summary(events)
        with self.assertRaisesRegex(ValueError, "SCENE_MISMATCH"):
            scene(events, altered)
