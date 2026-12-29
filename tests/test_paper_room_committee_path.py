"""Scenarios 01–09 on one account, using a synthetic path with an abrupt reversal.

The seven analysts and the 15 specialist organization derive their own views
from the same immutable sequence. No ballots, vetoes or reviews are injected.
"""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class CommitteePath(TestCase):
    def test_opposed_btc_analysis_challenge_revision_veto_neutral_and_reconvene(self):
        prices = candles(130)
        prices[54]["open"] = prices[54]["high"]  # Uptrend, negative candle body.
        prices[68].update(close=40., low=39.5, volume=5000.)
        for row in prices[69:]:
            row.update(open=40., close=40., high=40., low=40., volume=5000.)
        prices[-1].update(close=40.2, high=40.3)
        data = report(prices[:55])
        folder = Path(self.enterContext(TemporaryDirectory()))
        accounts = Accounts(folder, "https://preview.example",
                            clock=lambda: datetime.fromisoformat(data["asof"]).timestamp())
        desk = DeskStore(accounts)
        user, cookie = accounts.handle({"action": "create"}, "", None)
        self.enterContext(patch("agents.analysis_team_session.first_round",
                                lambda f, compute=calculate, names=None: first_round(f, compute, names)))
        version = 0

        def send(action, agent="ALL", **extra):
            nonlocal version
            command = dict(owner=user["id"], action=action, agent=agent, request_id=f"{version+1:032x}",
                           expected=version, source="BYBIT", close_ms=data["market"]["close_ms"], **extra)
            result = desk.handle(cookie, command, lambda: data)
            version += 1
            self.assertEqual(result["version"], version)
            self.assertFalse(result["orders_enabled"])
            self.assertEqual(result["paper"]["history"], [])
            return result

        committee = send("convene")
        rows = committee["events"][-1]["data"]["rows"]
        self.assertEqual([rows[n]["decision"] for n in ("ATLAS", "ORBIT", "COMMANDER")],
                         ["LONG", "SHORT", "WAIT"])
        self.assertIsNone(send("submit")["active"])
        initial = send("research")["team"]
        self.assertIsNone(initial["review"])
        stored = desk.journal.read(cookie, user["id"])[-1]
        originals = {o["agent"]: o for o in initial["opinions"]}
        self.assertEqual(len(originals), 15)
        chart = originals["CHART"]
        self.assertEqual(len({o["frame_id"] for o in originals.values()}), 1)
        review = send("review")["team"]["review"]
        self.assertEqual(review["votes"]["CHART"], "LONG")
        exchange = next(t for t in review["exchanges"] if t["speaker"] == "DEVIL" and t["target"] == "CHART")
        self.assertEqual(exchange["reference"], chart["opinion_id"])
        self.assertIn(originals["DEVIL"]["evidence"][-1], exchange["text"])
        answer, = send("consult", "CHART", question="반대 근거와 무효 조건은?")["team"]["questions"]
        self.assertEqual(answer["reference"], chart["opinion_id"])
        self.assertIn(chart["counter"][0], answer["answer"])

        data = report(prices[:69])
        revised = send("revise")["team"]
        change = next(c for c in revised["revisions"] if c["agent"] == "CHART")
        self.assertEqual(change["previous"], chart["opinion_id"])
        self.assertTrue(change["reasons"])
        review = send("review")["team"]["review"]
        self.assertEqual(review["votes"]["CHART"], "SHORT")
        self.assertTrue(review["shield_veto"] and review["entry_blocked"])
        self.assertEqual(review["decision"], "RISK_LIMIT")
        send("finish")

        # A veto keeps its own recorded state. Only a later neutral close,
        # with sufficient volume and a new risk assessment, can produce WAIT.
        data = report(prices[:129])
        send("research")
        neutral = send("review")["team"]["review"]
        self.assertEqual(neutral["decision"], "WAIT")
        self.assertFalse(neutral["shield_veto"])
        send("finish")
        data = report(prices)
        send("research")
        updated = send("review")["team"]["review"]
        self.assertEqual(updated["decision"], "MORE_ANALYSIS")
        self.assertEqual(updated["votes"]["CHART"], "LONG")
        self.assertTrue(updated["entry_blocked"])
        self.assertTrue(send("finish")["team"]["finished"])
        events = desk.journal.read(cookie, user["id"])
        self.assertEqual(events[initial["seq"]-1], stored)
        self.assertEqual([e["data"]["review"]["decision"] for e in events if e["kind"] == "REVIEW"],
                         ["MORE_ANALYSIS", "RISK_LIMIT", "WAIT", "MORE_ANALYSIS"])
