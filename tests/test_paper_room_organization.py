"""One authenticated BTC research → paper trade → audit → MEMORY cycle."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round, identity
from agents.paper_room import INITIAL_EQUITY
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class OrganizationTests(unittest.TestCase):
    def setUp(self):
        # Use the normal calculators in the test process so the network ban
        # covers every role, including worker threads and the review replay.
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)

        self.enterContext(patch("agents.analysis_team_session.first_round", new=local))
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            forbidden = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(forbidden.assert_not_called)
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.bars = candles(63)
        # The next six bars rise overall, but the earlier exit gain is smaller
        # than the two legs' costs. Neither outcome can substitute for the other.
        entry = self.bars[56]["close"]
        self.bars[58].update(low=entry, close=entry + .10)
        self.at(55)
        accounts = self.restart()
        user, self.cookie = accounts.handle({"action": "create"}, "", None)
        self.owner, self.version = user["id"], 0

    def restart(self):
        accounts = Accounts(self.folder, "https://preview.example", clock=lambda: self.now)
        self.desk = DeskStore(accounts)
        return accounts

    def at(self, count):
        self.data = report(self.bars[:count])
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()

    def send(self, action, **fields):
        body = dict(action=action, owner=self.owner, expected=self.version, request_id=f"{self.version+1:032x}")
        if action in ("research", "review", "consult", "finish", "convene", "submit"):
            body.update(source="BYBIT", close_ms=self.data["market"]["close_ms"], agent="ALL")
        body.update(fields)
        view = self.desk.handle(self.cookie, body, lambda: self.data)
        self.version += 1
        self.assertEqual((view["version"], view["owner"]), (self.version, self.owner))
        self.assertIsNone(view["scene_error"])
        self.assertIsNone(view["audit_error"])
        for part in (view, view["paper"], view["audit"]):
            self.assertTrue(part["paper_only"])
            self.assertFalse(part["orders_enabled"])
        return view

    def _consult_memory(self, team, question):
        memory, = [row for row in team["opinions"] if row["agent"] == "MEMORY"]
        result = self.send("consult", agent="MEMORY", question=question)
        reply = result["team"]["questions"][-1]
        self.assertEqual(reply["question"], question)
        self.assertEqual(reply["reference"], memory["opinion_id"])
        self.assertEqual(result["team"]["opinions"], team["opinions"])
        return reply["answer"]

    def _check_saved_answers(self, original, answers):
        self.restart()
        restored = self.desk.handle(self.cookie, {"action": "view"}, None)
        self.assertEqual(restored["version"], original["version"] + len(answers))
        self.assertEqual([r["answer"] for r in restored["team"]["questions"]], answers)
        self.assertEqual(restored["team"]["opinions"], original["team"]["opinions"])
        for field in ("audit", "paper", "risk"):
            self.assertEqual(restored[field], original[field])

    def test_seven_and_committee_questions_cite_their_own_subject_in_one_audit(self):
        self.send("convene")
        signal = self.send("submit")["version"]
        self.send("research")
        chair = self.send("review")["version"]
        self.send("finish")
        self.at(62)
        result = self.send("audit")
        assessed = {r["seq"]: r for r in result["audit"]["items"]}
        legacy, committee = assessed[signal], assessed[chair]
        self.assertEqual((signal, legacy["kind"], committee["kind"]), (2, "SUBMIT", "REVIEW"))
        for key in ("close_ms", "start_ms", "end_ms", "audit_seq"):
            self.assertEqual(legacy[key], committee[key])
        commander, = [r for r in legacy["rows"] if r["agent"] == "COMMANDER"]
        self.assertEqual(commander["direction"], "LONG")
        self.assertIs(commander["hit"], True)
        self.assertEqual(committee["rows"], [])

        self.restart()
        self.at(63)
        current = self.send("research")
        team = current["team"]
        general = self._consult_memory(team, "지난 회의 결과가 맞았어?")
        self.assertIn(f"연구 검토 {chair}번", general)
        self.assertIn(f'평가 기록 {committee["audit_seq"]}번', general)
        self.assertNotIn("7인 제출 #2", general)
        answer = self._consult_memory(team, "지난 7인 회의 결과가 맞았어?")
        self.assertIn("7인 제출 #2", answer)
        self.assertIn(f'평가 #{legacy["audit_seq"]}', answer)
        self.assertIn("COMMANDER 상승", answer)
        self.assertIn(f'{legacy["change_pct"]:+.5g}%', answer)
        self.assertIn("해당 구간의 가격 방향과 일치했습니다.", answer)
        self.assertIn("가격 변동과 개인 모의 매매 손익은 별도로 평가합니다.", answer)
        self.assertNotIn("USDT", answer)
        self.assertNotIn(f"연구 검토 {chair}번", answer)
        self.assertNotIn(f"원본 {chair}번", answer)
        self._check_saved_answers(current, [general, answer])

    def test_missing_committee_cannot_borrow_an_assessed_seven_person_submission(self):
        self.send("convene")
        self.send("submit")
        self.at(62)
        scored = self.send("audit")
        item, = scored["audit"]["items"]
        self.assertEqual((item["seq"], item["kind"], item["audit_seq"]), (2, "SUBMIT", 3))
        self.at(63)
        current = self.send("research")
        team = current["team"]
        answers = []
        for question in ("지난 15인 회의 결과가 맞았어?", "15인 회의 #2 결과가 맞았어?",
                         "어제 회의 결과가 맞았어?"):
            reply = self._consult_memory(team, question)
            answers.append(reply)
            with self.subTest(question=question):
                self.assertNotRegex(reply, r"7인 제출 #2|원본 2번|평가 기록 3번|방향과 일치|%")
                self.assertRegex(reply, "찾지 못|확인할 수 없")
        seven = self._consult_memory(team, "지난 7인 회의 결과가 맞았어?")
        self.assertIn("7인 제출 #2", seven)
        self.assertIn("평가 #3", seven)
        self._check_saved_answers(current, [*answers, seven])

    def test_unassessed_latest_seven_never_borrows_an_older_result(self):
        self.send("convene")
        first = self.send("submit")["version"]
        self.at(62)
        audit = self.send("audit")["version"]
        self.send("convene")
        second = self.send("submit")["version"]
        self.at(63)
        current = self.send("research")
        states = {row["seq"]: row for row in current["audit"]["items"]}
        self.assertEqual((first, second), (2, 5))
        self.assertEqual(states[first]["audit_seq"], audit)
        self.assertEqual(states[second]["status"], "PENDING")
        answer = self._consult_memory(current["team"], "지난 7인 회의 결과가 맞았어?")
        self.assertIn("7인 제출 #5", answer)
        self.assertIn("확인할 수 없습니다", answer)
        self.assertNotIn("가격 방향과", answer)
        self.assertNotIn(f"7인 제출 #{first}", answer)
        self.assertNotIn(f"평가 #{audit}", answer)
        self.assertNotIn(f"평가 기록 {audit}번", answer)

        earlier = self._consult_memory(current["team"], "7인 제출 #2 결과가 맞았어?")
        self.assertIn("7인 제출 #2", earlier)
        self.assertNotIn("7인 제출 #5", earlier)
        self.assertIn(f"평가 #{audit}", earlier)
        self.assertIn("해당 구간의 가격 방향과 일치했습니다.", earlier)
        self.assertIn("가격 변동과 개인 모의 매매 손익은 별도로 평가합니다.", earlier)
        self.assertNotIn("USDT", earlier)
        missing = self._consult_memory(current["team"], "7인 제출 #999 결과가 맞았어?")
        self.assertIn("확인할 수 없습니다", missing)
        for absent in ("7인 제출 #2", "7인 제출 #5", "평가 #", "평가 기록", "가격 방향과"):
            self.assertNotIn(absent, missing)
        self._check_saved_answers(current, [answer, earlier, missing])

    def test_same_owner_research_trade_audit_and_later_memory_without_network(self):
        initial = self.send("research")["team"]
        self.assertEqual(len(initial["opinions"]), 15)
        self.assertIsNone(initial["review"])
        chair = self.send("review")
        decision = chair["team"]["review"]
        self.assertTrue(decision["entry_blocked"])
        self.assertFalse(decision["shield_veto"] or decision["used_for_book"])
        self.assertIsNone(chair["paper"]["proposal"])
        with self.assertRaisesRegex(ValueError, "PAPER_BLOCKED"):
            self.send("paper_buy", submission=chair["version"], mode="MARKET")
        self.assertTrue(self.send("finish")["team"]["finished"])

        # Only the separate V26 submission and explicit owner action may enter.
        meeting = self.send("convene")["active"]["meeting_id"]
        submitted = self.send("submit")
        signal = submitted["events"][-1]
        self.assertEqual(signal["data"]["meeting_id"], meeting)
        self.assertEqual(len(signal["data"]["rows"]), 7)
        quote = submitted["paper"]["proposal"]
        self.assertEqual((quote["seq"], quote["decision"], quote["eligible"]), (signal["seq"], "LONG", True))
        buy = self.send("paper_buy", submission=signal["seq"], mode="MARKET")
        self.assertEqual(buy["paper"]["pending"]["seq"], buy["version"])
        self.assertEqual(buy["paper"]["cash"], INITIAL_EQUITY)
        self.restart()
        records = self.desk.journal.read(self.cookie, self.owner)
        retry = dict(action="paper_buy", submission=signal["seq"], mode="MARKET", owner=self.owner,
                     expected=buy["version"]-1, request_id=records[-1]["request_id"])
        self.assertEqual(self.desk.handle(self.cookie, retry, None), buy)

        self.at(57)
        held = self.send("paper_sync")["paper"]
        quantity = quote["quantity"]
        self.assertGreater(quantity, 0)
        self.assertAlmostEqual(held["quantity"], quantity)
        debit = quantity * self.bars[56]["close"] * 1.0004 * 1.00055
        self.assertAlmostEqual(held["cash"], INITIAL_EQUITY - debit)
        sell = self.send("paper_sell")
        self.assertEqual(sell["paper"]["pending"]["side"], "SELL")
        self.at(59)
        settled = self.send("paper_sync")
        book = settled["paper"]
        self.assertEqual([(h["seq"], h["status"]) for h in book["history"]],
                         [(sell["version"], "FILLED"), (buy["version"], "FILLED")])
        trip, = book["closed"]
        self.assertEqual(trip["submission"], signal["seq"])
        self.assertGreater(trip["gross"], 0)
        self.assertLess(trip["net"], 0)
        credit = quantity * self.bars[58]["close"] * .9996 * .99945
        self.assertAlmostEqual(trip["net"], credit - debit)
        self.assertAlmostEqual(trip["net"], trip["gross"] - sum(trip[k] for k in ("fees", "spread", "slippage")))
        self.assertAlmostEqual(book["realized"], trip["net"])
        self.assertAlmostEqual(book["cash"], INITIAL_EQUITY + trip["net"])
        self.assertEqual((book["quantity"], book["pending"]), (0, None))

        def trade_review():
            body = dict(action="trade_review", owner=self.owner, expected=self.version)
            result = self.desk.handle(self.cookie, body, None)
            self.assertEqual(result["version"], self.version)
            item, = result["trade_review"]["items"]
            self.assertEqual({k: item[k] for k in trip}, trip)
            self.assertEqual(item["sync_seq"], settled["version"])
            return item

        self.assertEqual(trade_review()["grade"], "PENDING")
        self.at(61)
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            self.send("audit")
        self.at(62)
        self.assertEqual(trade_review()["grade"], "READY")
        scored = self.send("audit")
        self.assertFalse(scored["audit"]["used_for_book"])
        self.assertEqual(scored["audit"]["statistics"]["windows"], 1)
        outcomes = {r["seq"]: r for r in scored["audit"]["items"]}
        self.assertEqual(set(outcomes), {initial["seq"], chair["version"], signal["seq"]})
        for item in outcomes.values():
            self.assertEqual((item["status"], item["audit_seq"]), ("SCORED", scored["version"]))
            self.assertEqual((item["open"], item["close"]), (self.bars[56]["open"], self.bars[61]["close"]))
        self.assertEqual({r["agent"]: r["reference"] for r in outcomes[initial["seq"]]["rows"]},
                         {r["agent"]: r["opinion_id"] for r in initial["opinions"]})
        self.assertEqual(outcomes[chair["version"]]["rows"], [])
        self.assertEqual(outcomes[chair["version"]]["prior_seq"], initial["seq"])
        self.assertEqual(outcomes[chair["version"]]["decision"], decision["decision"])
        v26 = outcomes[signal["seq"]]
        self.assertGreater(v26["change_pct"], 0)
        result = trade_review()
        self.assertEqual(result["grade"], "SCORED")
        for field in ("audit_seq", "start_ms", "end_ms", "change_pct"):
            self.assertEqual(result[field], v26[field])
        self.assertLess(result["closed_ms"], result["end_ms"])
        self.assertLess(result["net"], 0)
        for item, name in ((outcomes[initial["seq"]], "CHART"), (v26, "COMMANDER")):
            row, = [r for r in item["rows"] if r["agent"] == name]
            self.assertEqual(row["direction"], "LONG")
            self.assertIs(row["hit"], True)
        self.assertEqual({r["agent"]: r["reference"] for r in v26["rows"]},
                         {k: identity(v) for k, v in signal["data"]["rows"].items()})

        self.restart()
        self.at(63)
        later = self.send("research")["team"]
        memory, = [row for row in later["opinions"] if row["agent"] == "MEMORY"]
        metrics = memory["metrics"]
        self.assertEqual((metrics["audit_count"], metrics["audit_windows"], metrics["paper_outcomes"]), (3, 1, 1))
        self.assertEqual(metrics["reference_seq"], signal["seq"])
        last, assessed = metrics["paper_last"], metrics["audit_last"]
        self.assertEqual((last["submission"], last["sync_seq"], last["driver"]),
                         (signal["seq"], settled["version"], "COST_LOSS"))
        self.assertAlmostEqual(last["net"], trip["net"])
        self.assertEqual((assessed["seq"], assessed["audit_seq"]), (signal["seq"], scored["version"]))
        self.assertEqual(assessed["change_pct"], v26["change_pct"])
        self.assertLess(assessed["recorded_ms"], later["close_ms"])
        for query, detail in (("개인 모의 청산 손익은?", f'청산 기록 {settled["version"]}번'),
                              ("지난 회의 결과가 맞았어?", f'평가 기록 {scored["version"]}번')):
            response = self.send("consult", agent="MEMORY", question=query)
            reply = response["team"]["questions"][-1]
            self.assertEqual(reply["reference"], memory["opinion_id"])
            self.assertIn(detail, reply["answer"])
        self.send("review")
        final = self.send("finish")
        self.assertEqual(final["paper"], scored["paper"])
        self.assertEqual(self.desk.journal.read(self.cookie, self.owner)[:len(records)], records)
