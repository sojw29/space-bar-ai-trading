"""Research input, isolation, publication and private two-phase review invariants."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts
from agents.analysis_app import SAFETY, market_view
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import Agent, calculate, canonical, first_round, frame, identity
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


def clock(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def report(n=200):
    data = market_view(candles(n)[-200:])
    return dict(**SAFETY, status="CURRENT", symbol="BTCUSDT", source="BYBIT",
                asof=clock(data["close_ms"] + 12000).isoformat(), market=data)


class TeamTests(unittest.TestCase):
    def test_no_unconfirmed_duplicate_out_of_order_or_unscoped_snapshot(self):
        data = report()
        for diff in ({"asof": "2026-01-01T01:02:03"}, {"source":"UNKNOWN"}, {"orders_enabled":True},
                     {"symbol":"ETHUSDT"}, {"paper_only":False}, {"live_trading_approved":True},
                     {"asof":clock(data["market"]["close_ms"]-1).isoformat()},
                     {"asof":clock(data["market"]["close_ms"]+INTERVAL_MS).isoformat()}):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                frame(dict(data, **diff))
        for change in ({"close":0},{"volume":float("nan")},{"decision":"WAIT"},
                       {"timestamp_ms":data["market"]["bars"][2]["timestamp_ms"]}):
            bad = deepcopy(data)
            bad["market"]["bars"][3].update(change)
            with self.assertRaises(ValueError):
                frame(bad)
        frozen = frame(dict(data,status="HISTORY"))
        self.assertEqual(frozen["source"],"CSV")
        self.assertEqual(list(frozen["inputs"]),["bars"])
        frozen["inputs"]["bars"].pop()
        with self.assertRaisesRegex(ValueError,"FRAME_CHANGED"):
            Agent("CHART").observe(frozen)

    def test_roles_receive_disjoint_copies_and_errors_cannot_vote(self):
        frozen = frame(report())
        before = canonical(frozen)
        def compute(obs):
            self.assertNotIn("meeting",canonical(obs))
            if obs["agent"] == "QUANT":
                obs["inputs"]["bars"].clear()
                raise RuntimeError("private text")
            if obs["agent"] == "ATLAS":
                raise subprocess.TimeoutExpired("private text", 1)
            if obs["agent"] == "WHALE":
                return calculate(Agent("CHART").observe(frozen))
            value = calculate(obs)
            if obs["agent"] == "STRATEGY":
                value["confidence"] = .99
            return value
        rows = first_round(frozen,compute,("QUANT","ATLAS","WHALE","STRATEGY","CHART"))
        self.assertEqual(canonical(frozen),before)
        self.assertNotIn("private text",canonical(rows))
        self.assertEqual([r["status"] for r in rows],["ERROR"]*4+["OBSERVED"])
        self.assertEqual(rows[1]["missing"],["TIMEOUT"])
        self.assertEqual([Agent(r["agent"]).vote(r) for r in rows],["WAIT"]*4+["LONG"])
        for names in ([], ["ATLAS","ATLAS"], ["UNKNOWN"]):
            with self.assertRaises(ValueError):
                first_round(frozen,compute,names)
        chart = Agent("CHART")
        with self.assertRaisesRegex(ValueError, "UNAUTHORIZED_INPUT"):
            chart.analyze(Agent("ATLAS").observe(frozen),compute)
        with patch("agents.analysis_team.ThreadPoolExecutor.submit",side_effect=RuntimeError):
            self.assertEqual(first_round(frozen,compute,["CHART"])[0]["missing"],["WORKER_START"])

    def test_only_prior_completed_minutes_are_available_to_memory(self):
        data = report()
        close = data["market"]["close_ms"]
        submission = dict(kind="SUBMIT", seq=1, created_ms=close-20,
                          data=dict(source="BYBIT",symbol="BTCUSDT",close_ms=close-INTERVAL_MS,
                                    question="private text",rows={"COMMANDER":{"decision":"WAIT"}}))
        later = dict(submission,seq=2,created_ms=close)
        events = [submission,later,dict(later,kind="ASK"),dict(later,created_ms=close+1)]
        frozen = frame(data,events=events)
        self.assertNotIn("private text",canonical(frozen))
        self.assertEqual([e["seq"] for e in frozen["inputs"]["memory"]],[1])
        self.assertEqual(list(Agent("MEMORY").observe(frozen)["inputs"]),["memory"])
        self.assertNotIn("memory",Agent("CHART").observe(frozen)["inputs"])
        self.assertNotIn("memory",frame(dict(data,status="HISTORY"),events=events)["inputs"])

    def test_cited_questions_revisions_and_post_publication_evaluation(self):
        a, d = Agent("CHART"), Agent("DEVIL")
        first = first_round(frame(report()),calculate,["CHART"])[0]
        new = first_round(frame(report(201)),calculate,["CHART"])[0]
        self.assertEqual(a.propose(first)["reference"],first["opinion_id"])
        reply = a.respond(d.challenge(first),first)
        self.assertEqual(reply["counter"],first["counter"])
        self.assertEqual(a.review(first)["invalid_if"],first["invalid_if"])
        self.assertEqual(a.revise(first,new)["previous"],first["opinion_id"])
        for changed in (dict(first,direction="SHORT"),dict(first,agent_id="organization:DEVIL")):
            with self.assertRaises(ValueError):
                a.vote(changed)
        with self.assertRaises(ValueError):
            a.respond(d.question(new),first)
        with self.assertRaises(ValueError):
            a.revise(first,first)
        bars = candles(207)
        now = clock(bars[-1]["timestamp_ms"]+INTERVAL_MS)
        result = a.evaluate(first,bars[201:],now=now)
        self.assertTrue(result["directional_hit"])
        self.assertFalse(result["used_for_book"])
        with self.assertRaises(ValueError):
            a.evaluate(first,bars[200:206],now=now)
        with self.assertRaises(ValueError):
            a.evaluate(first,bars[201:],now=clock(bars[-1]["timestamp_ms"]))

    def test_two_phase_research_is_private_reproducible_and_survives_restart(self):
        data = report(200)
        with TemporaryDirectory() as path:
            def accounts():
                return Accounts(Path(path),"https://preview.example",clock=lambda: 1700100000.0)
            acc = accounts()
            owner,cookie = acc.handle({"action":"create"},"",None)
            store = DeskStore(acc)
            def command(action,n):
                return dict(action=action,agent="ALL",source="BYBIT",owner=owner["id"],
                            expected=n,request_id=f"{n:032x}",close_ms=data["market"]["close_ms"])
            with self.assertRaisesRegex(ValueError,"RESEARCH_REQUIRED"):
                store.handle(cookie,command("review",0),lambda:data)
            req = command("research",0)
            initial = store.handle(cookie,req,lambda:data)
            self.assertEqual(initial["team"]["seq"],1)
            self.assertIsNone(initial["team"]["review"])
            self.assertFalse(initial["events"])
            self.assertEqual(initial,store.handle(cookie,req,None))
            self.assertNotIn('"bars":[',canonical(initial))
            saved = store.journal.read(cookie,owner["id"])[0]
            self.assertEqual(saved["data"]["opinions"],first_round(frame(data),calculate))
            self.assertEqual(len(saved["data"]["opinions"]),len(ROLES))
            self.assertFalse(any(o["status"]=="ERROR" for o in saved["data"]["opinions"]))
            self.assertEqual(saved["data"]["frame"]["id"],frame(data)["id"])
            review = command("review",1)
            changed = deepcopy(data)
            changed["market"]["bars"][0]["volume"] += 100
            with self.assertRaisesRegex(ValueError,"MARKET_CHANGED"):
                store.handle(cookie,review,lambda:changed)
            restarted = DeskStore(accounts())
            final = restarted.handle(cookie,review,lambda:data)
            self.assertTrue(final["team"]["review"]["entry_blocked"])
            self.assertEqual(final["team"]["opinions"],initial["team"]["opinions"])
            self.assertEqual(restarted.journal.read(cookie,owner["id"])[0],saved)
            self.assertEqual(final,restarted.handle(cookie,review,None))
            with self.assertRaisesRegex(ValueError,"RESEARCH_REQUIRED"):
                store.handle(cookie,command("review",2),lambda:data)
            with self.assertRaises(PermissionError):
                store.handle("",{"action":"view"},None)
            opinion = saved["data"]["opinions"][0]
            event = Agent(opinion["agent"]).remember(opinion,store.journal,cookie,owner["id"],
                                                     expected=2,request_id="f"*32)
            self.assertEqual(identity(event["data"]),identity(opinion))
