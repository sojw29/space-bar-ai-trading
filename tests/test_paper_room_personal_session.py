"""Authenticated seven-seat paper lifecycle. Synthetic closed bars, no outside services."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
import unittest
from unittest.mock import patch

from agents import analysis_team_store as journal
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class PersonalSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.bars = candles(260)
        self.at(55)
        self.restart()
        data, self.cookie = self.accounts.handle({"action":"create"}, "", None)
        self.owner = data["id"]
        self.code = data["code"]
        self.version = 0

    def restart(self):
        self.accounts = Accounts(self.directory, "https://preview.example", clock=lambda: self.now)
        self.desk = DeskStore(self.accounts)

    def at(self, count):
        self.data = report(deepcopy(self.bars[max(0,count-200):count]))
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()

    def body(self, action, **fields):
        command = dict(action=action, owner=self.owner, request_id=f"{self.version+1:032x}", expected=self.version)
        if action in ("convene","submit","research","review"):
            source = "CSV" if self.data["status"] == "HISTORY" else "BYBIT"
            command.update(close_ms=self.data["market"]["close_ms"],source=source,agent="ALL")
        if action == "paper_buy":
            command.update(submission=self.submission, mode="MARKET")
        return dict(command, **fields)

    def send(self, action, **fields):
        response = self.desk.handle(self.cookie, self.body(action, **fields), lambda:self.data)
        self.version += 1
        self.assertEqual(self.version, response["version"])
        self.assertFalse(response["orders_enabled"] or response["paper"]["orders_enabled"])
        self.assertTrue(response["paper_only"] and response["paper"]["paper_only"])
        return response["paper"]

    def view(self):
        value = self.desk.handle(self.cookie, {"action":"view"}, None)
        self.assertEqual(self.version, value["version"])
        return value["paper"]

    def blocked(self, action, reason="PAPER_BLOCKED", **fields):
        version = self.version
        with self.assertRaisesRegex(ValueError, reason):
            self.send(action, **fields)
        self.assertEqual(version, self.version)

    def submit(self):
        self.send("convene")
        result = self.send("submit")
        self.submission = self.version
        self.assertIsNone(result["pending"])
        return result["proposal"]

    def buy(self):
        proposal = self.submit()
        self.assertTrue(proposal["eligible"])
        self.assertEqual(proposal["decision"], "LONG")
        self.assertAlmostEqual(proposal["estimate"], 1000.95022)
        order = self.send("paper_buy")
        self.assertEqual(order["cash"], INITIAL_EQUITY)
        self.assertFalse(order["history"])
        self.assertEqual(order["pending"]["first_close_ms"], proposal["close_ms"]+2*INTERVAL_MS)
        return order

    def test_full_cycle_fee_cash_reconcile_restarts_and_idempotency(self):
        self.buy()
        self.restart()
        self.blocked("paper_buy")
        self.blocked("paper_sync","PAPER_NO_CHANGE")
        self.at(56)
        waiting = self.send("paper_sync")
        self.assertEqual(waiting["quantity"], 0)
        self.assertEqual(waiting["cash"], INITIAL_EQUITY)
        self.at(57)
        self.blocked("paper_cancel","PAPER_CANCEL_LATE")
        request = self.body("paper_sync")
        executed = self.send("paper_sync")
        self.restart()
        self.assertEqual(self.desk.handle(self.cookie, request, None)["paper"], executed)
        self.assertEqual(self.view(), executed)
        self.assertEqual(len(executed["history"]), 1)
        entry = self.bars[56]["close"]*1.0004
        qty = 1000/self.bars[54]["close"]
        self.assertAlmostEqual(executed["cash"], INITIAL_EQUITY-entry*qty*1.00055)
        self.assertAlmostEqual(executed["equity"], executed["cash"]+qty*self.bars[56]["close"])
        self.assertEqual(executed["realized"], 0)
        self.assertAlmostEqual(executed["unrealized"], executed["equity"]-INITIAL_EQUITY)
        self.send("risk_stop")
        pending = self.send("paper_sell")["pending"]
        self.assertEqual(pending["side"], "SELL")
        self.blocked("paper_cancel","PAPER_ORDER_REQUIRED")
        self.at(59)
        closed = self.send("paper_sync")
        sale = self.bars[58]["close"]*.9996
        net = qty*(sale*.99945-entry*1.00055)
        self.assertAlmostEqual(closed["realized"], net)
        trade, = closed["closed"]
        self.assertEqual(trade["submission"], self.submission)
        self.assertEqual(trade["reason"], "USER_EXIT")
        self.assertEqual(trade["opened_ms"], self.bars[57]["timestamp_ms"])
        self.assertEqual(trade["closed_ms"], self.bars[59]["timestamp_ms"])
        self.assertAlmostEqual(trade["net"], net)
        self.assertAlmostEqual(trade["gross"], qty * (self.bars[58]["close"]-self.bars[56]["close"]))
        self.assertAlmostEqual(trade["net"], trade["gross"]-sum(trade[k] for k in ("fees","spread","slippage")))
        self.assertAlmostEqual(closed["cash"], INITIAL_EQUITY+net)
        self.assertAlmostEqual(closed["fees"], (entry+sale)*qty*.00055)
        self.assertEqual((closed["quantity"],closed["unrealized"],closed["pending"]), (0,0,None))
        self.restart()
        self.assertEqual(self.view(), closed)

    def test_equal_action_concurrent_and_cross_owner(self):
        self.submit()
        cmd = self.body("paper_buy")
        _, other = self.accounts.handle({"action":"create"},"",None)
        with self.assertRaises(PermissionError):
            self.desk.handle(other, cmd, None)
        barrier = Barrier(2)
        def read():
            barrier.wait(timeout=10)
            return self.data
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.desk.handle,self.cookie,cmd,read) for _ in range(2)]
            self.assertEqual(jobs[0].result(),jobs[1].result())
        self.version += 1
        self.assertIsNotNone(self.view()["pending"])
        self.assertIsNone(self.desk.handle(other, {"action":"view"}, None)["paper"]["proposal"])
        with self.assertRaisesRegex(OverflowError, "TEAM_REQUEST_CONFLICT"):
            self.desk.handle(self.cookie,dict(cmd,mode="LIMIT"),None)
        self.blocked("paper_buy")
        cancelled = self.desk.handle(self.cookie, self.body("paper_cancel"), None)
        self.version += 1
        self.assertEqual(cancelled["paper"]["history"][0]["status"], "CANCELLED")
        self.assertEqual(self.submit()["reason"],"USED")
        self.blocked("paper_buy")

    def test_stale_market_modified_bar_missing_evidence_and_commit_boundary(self):
        self.submit()
        self.blocked("paper_buy",submission=1)
        saved = deepcopy(self.data)
        self.data["market"]["bars"][0]["volume"] += 1
        self.blocked("paper_buy","PAPER_STALE")
        self.data = deepcopy(saved)
        self.data.pop("observations")
        self.blocked("paper_buy","PAPER_STALE")
        self.data = saved
        append = self.desk.journal.append
        def late(*args, **kwargs):
            self.now = (saved["market"]["close_ms"]+INTERVAL_MS)/1000
            return append(*args, **kwargs)
        with patch.object(self.desk.journal, "append", new=late):
            self.blocked("paper_buy","PAPER_STALE")
        self.assertEqual(self.view()["proposal"]["reason"],"STALE")
        self.assertIsNone(self.view()["pending"])

    def test_wait_history_missing_ledger_and_new_meeting_cannot_authorize(self):
        self.bars[54]["volume"] = 1000.
        self.at(55)
        self.assertEqual(self.submit()["reason"],"NO_LONG")
        self.blocked("paper_buy")
        self.bars = candles(260)
        self.at(55)
        self.data["status"] = "HISTORY"
        self.assertEqual(self.submit()["reason"],"HISTORY")
        self.blocked("paper_buy","PAPER_STALE")
        # A volume spike cannot retroactively turn the saved WAIT into a
        # LONG. Keep the original candle and use the next close instead.
        self.at(55)
        self.send("convene")
        self.blocked("submit", "DESK_PRICE_CONFLICT")
        self.bars[54]["volume"] = 1000.
        self.bars[55]["volume"] = 2000.
        self.at(56)
        self.data.pop("observations")
        self.assertEqual(self.submit()["reason"],"MISSING_LEDGER")
        self.blocked("paper_buy")
        self.at(56)
        self.assertTrue(self.submit()["eligible"])
        self.send("convene")
        self.blocked("paper_buy")

    def test_data_contract_prohibits_client_fill_or_policy_inputs(self):
        self.submit()
        for change in (dict(mode=None), dict(mode="SELL"), dict(submission=True),dict(submission=2.0),
                       dict(agent="SHIELD"),dict(price=1),dict(quantity=1),dict(policy={}),
                       dict(orders_enabled=True),dict(created_ms=1),dict(limit=100)):
            self.blocked("paper_buy","DESK_REQUEST_INVALID", **change)
        for verb in ("paper_sync","paper_sell","paper_cancel"):
            self.blocked(verb,"DESK_REQUEST_INVALID", quantity=2)

    def test_policy_cannot_be_relaxed_on_a_previous_signal(self):
        policy = self.desk.handle(self.cookie, {"action":"view"}, None)["risk"]["limits"]
        self.send("risk_set", limits=dict(policy,exposure_bps=1000))
        self.assertEqual(self.submit()["reason"],"SHIELD_VETO")
        self.blocked("paper_buy")
        self.send("risk_set", limits=policy)
        self.assertEqual(self.view()["proposal"]["reason"], "POLICY_CHANGED")
        self.blocked("paper_buy")
        self.buy()
        stopped = self.send("risk_stop")
        self.assertIsNone(stopped["pending"])
        self.assertEqual(stopped["history"][0]["reason"],"ADMIN_STOP")
        self.restart()
        self.send("risk_resume")
        self.assertEqual(self.view()["proposal"]["reason"],"USED")
        self.at(57)
        self.blocked("paper_sync","PAPER_ORDER_REQUIRED")
        self.assertEqual(self.view()["cash"],INITIAL_EQUITY)

    def test_stop_after_unseen_partial_cannot_erase_the_past_or_fill_the_rest(self):
        self.buy()
        self.bars[56]["volume"] = 25.
        self.at(57)
        blocked = self.send("risk_stop")
        self.assertEqual(blocked["pending"]["status"],"SETTLE_FIRST")
        self.restart()
        self.at(59)
        updated = self.send("paper_sync")
        self.assertEqual(updated["quantity"], .25)
        self.assertIsNone(updated["pending"])
        cancel, fill = updated["history"]
        self.assertEqual((fill["status"],cancel["status"]),("PARTIAL","CANCELLED"))
        self.assertTrue(fill["at_ms"] < cancel["at_ms"] < updated["close_ms"])
        self.assertEqual(updated["exit_reason"], None)
        self.assertEqual(self.send("paper_sell")["pending"]["side"],"SELL")

    def test_limit_and_empty_volume_do_not_get_hindsight_fills(self):
        self.submit()
        self.send("paper_buy",mode="LIMIT")
        self.at(59)
        result = self.send("paper_sync")
        self.assertEqual(result["history"][0]["status"],"EXPIRED")
        self.assertEqual(result["equity"],INITIAL_EQUITY)
        self.assertEqual(result["fees"],0.)

    def test_no_fill_on_gaps_changed_candles_and_lost_observer(self):
        self.buy()
        self.at(57)
        self.data["market"]["bars"][0]["volume"] += 1
        self.blocked("paper_sync","PAPER_STALE")
        self.at(57)
        self.data.pop("observations")
        self.blocked("paper_sync","PAPER_STALE")
        self.assertFalse(self.view()["history"])
        self.at(260)
        with self.assertRaises(PermissionError):
            self.view()
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.blocked("paper_sync","PAPER_GAP")
        self.assertEqual(self.view()["quantity"],0.)

        # A journal supplying just the final chart cannot bridge the gap.
        app = Research.__new__(Research)
        app.public, app.lock, app.history = True, Lock(), {}
        app.clock = lambda:datetime.fromisoformat(self.data["asof"])
        view = dict(checked=self.data["asof"], close_ms=self.data["market"]["close_ms"], incident=None)
        app.observations = {"bybit":view}
        self.desk = DeskStore(self.accounts, history=app.paper_history)
        for rows in (self.bars[60:], self.bars[:58]+self.bars[59:],
                     [dict(self.bars[0], volume=101.)]+self.bars[1:]):
            view["_daily_rows"] = (PROVIDERS["bybit"],rows,{})
            self.blocked("paper_sync","PAPER_GAP")
        view["_daily_rows"] = (PROVIDERS["bybit"],self.bars,{})
        restored = self.send("paper_sync")
        self.assertEqual(restored["history"][0]["at_ms"],self.bars[57]["timestamp_ms"])
        self.assertEqual(restored["pending"]["side"], "SELL")
        self.assertEqual(restored["pending"]["created_ms"],int(self.now*1000))
        self.restart()
        self.assertEqual(restored,self.view())

    def test_no_same_bar_automatic_exit_on_stop(self):
        self.buy()
        self.at(57)
        self.send("paper_sync")
        self.bars[57].update(open=105.,close=105.,low=104.,high=106.)
        self.at(58)
        protected = self.send("paper_sync")
        self.assertEqual(protected["exit_reason"],"STOP")
        self.assertEqual(protected["pending"]["side"],"SELL")
        self.assertEqual(protected["pending"]["first_close_ms"],protected["close_ms"]+2*INTERVAL_MS)
        self.assertTrue(protected["quantity"])
        self.at(60)
        self.assertEqual(self.send("paper_sync")["quantity"],0)

    def test_buffer_for_protection_and_emergency_stop(self):
        with patch.object(journal, "MAX_EVENTS",3):
            self.buy()
            self.at(57)
            self.send("paper_sync")
            with self.assertRaisesRegex(OverflowError,"TEAM_CAPACITY"):
                self.send("convene")
            self.send("risk_stop")
            self.send("paper_sell")
            self.at(59)
            self.assertEqual(self.send("paper_sync")["quantity"],0)
            self.restart()
            self.assertEqual(len(self.view()["history"]),2)

    def test_veto_by_research_review_and_unauthorized_research_vote(self):
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)
        with patch("agents.analysis_team_session.first_round",new=local):
            self.send("research")
            self.send("review")
            self.assertIsNone(self.view()["proposal"])
            self.submission = self.version
            self.blocked("paper_buy")
            self.data.pop("observations")
            self.send("research")
            self.at(55)
            self.assertEqual(self.submit()["reason"],"SHIELD_VETO")
            self.blocked("paper_buy")

    def test_veto_before_first_eligible_bar_revokes_a_pending_buy(self):
        self.buy()
        self.data.pop("observations")
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)
        with patch("agents.analysis_team_session.first_round", new=local):
            revoked = self.send("research")
        self.assertIsNone(revoked["pending"])
        self.assertEqual(revoked["history"][0]["reason"], "SHIELD_VETO")
        self.restart()
        self.assertEqual(self.view(), revoked)

    def test_memory_requires_a_later_meeting_after_the_exit_receipt_is_committed(self):
        self.buy()
        self.at(57)
        self.send("paper_sync")
        self.send("paper_sell")
        self.at(59)
        closed = self.send("paper_sync")
        self.restart()

        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)

        def memory(action):
            self.send(action)
            result = self.desk.handle(self.cookie, {"action":"view"}, None)
            return next(row for row in result["team"]["opinions"] if row["agent"] == "MEMORY")
        with patch("agents.analysis_team_session.first_round", new=local):
            self.assertNotIn("paper_last", memory("research")["metrics"])
            self.send("review")
            self.at(60)
            live = memory("research")
            self.assertEqual(live["metrics"]["paper_outcomes"],1)
            last = live["metrics"]["paper_last"]
            self.assertEqual(last["net"],closed["realized"])
            self.assertEqual(last["submission"],self.submission)
            self.assertEqual(last["sync_seq"],6)
            self.assertEqual(live["direction"],"WAIT")
            self.assertEqual(self.send("review"), self.view())

    def test_past_settlement_cannot_be_repriced(self):
        self.buy()
        self.at(57)
        settled = self.send("paper_sync")
        self.assertFalse(settled["closed"])
        with patch.dict("agents.analysis_paper_book._COSTS", fee_bps=4.):
            with self.assertRaisesRegex(ValueError, "PAPER_RECEIPT_INVALID"):
                self.view()
        self.assertEqual(self.view(), settled)

    def test_tampering_is_detected_before_display_or_execution(self):
        self.buy()
        with closing(sqlite3.connect(self.accounts.path)) as conn:
            conn.execute("UPDATE team_events SET data='{}' WHERE seq=3")
            conn.commit()
        with self.assertRaisesRegex(sqlite3.DatabaseError,"TEAM_HISTORY_INVALID"):
            self.view()
