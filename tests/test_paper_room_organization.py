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
