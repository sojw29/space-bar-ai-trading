"""Authenticated intervention and revision of persisted paper research rounds."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import Agent, calculate, first_round
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


def snapshot(count):
    # Reconcile the ledger against the replay for each close. The 69th
    # candle changes the trend and triggers the existing volatility limit.
    bars = candles(count)
    if count >= 69:
        bars[68].update(close=40., low=39.5, volume=5000.)
    return report(bars)


def opinions(team):
    return {row["agent"]: row for row in team["opinions"]}


class InterventionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.advance(68)
        self.restart()
        user, self.cookie = self.store.accounts.handle({"action": "create"}, "", None)
        self.owner = user["id"]
        self.version = 0
        # Run the actual calculators in process for repeated rounds. The
        # subprocess boundary is exercised separately in test_paper_room_team.
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)
        self.enterContext(patch("agents.analysis_team_session.first_round", new=local))

    def restart(self):
        accounts = Accounts(self.folder, "https://preview.example", clock=lambda: self.now)
        self.store = DeskStore(accounts)

    def advance(self, count):
        self.data = snapshot(count)
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()
        self.close = self.data["market"]["close_ms"]

    def command(self, action, **overrides):
        body = dict(action=action, agent="ALL", expected=self.version, request_id=f"{self.version+1:032x}",
                    owner=self.owner, source="BYBIT", close_ms=self.close)
        return dict(body, **overrides)

    def view(self):
        return self.store.handle(self.cookie, {"action": "view"}, None)

    def send(self, action, **changes):
        body = self.command(action, **changes)
        # Journal-only actions must work with the market service offline.
        read = (lambda: self.data) if action in ("research", "review", "revise") else None
        result = self.store.handle(self.cookie, body, read)
        self.version += 1
        self.assertEqual(result["version"], self.version)
        self.assertTrue(result["paper_only"])
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["events"])
        return result["team"]

    def reject(self, action, *, snapshot=None, **changes):
        body = self.command(action, **changes)
        with self.assertRaises((ValueError, OverflowError)):
            self.store.handle(self.cookie, body, lambda: snapshot if snapshot is not None else self.data)
        self.assertEqual(self.view()["version"], self.version)

    def test_pause_resume_finish_recover_and_allow_a_new_meeting(self):
        for action in ("pause", "resume", "finish", "revise"):
            self.reject(action)
        first = self.send("research")
        self.assertEqual(first["round"], 1)
        self.assertIsNone(first["previous_seq"])
        self.assertFalse(first["paused"] or first["finished"])
        self.reject("resume")
        pause = self.command("pause")
        paused = self.send("pause")
        self.assertTrue(paused["paused"])
        self.assertEqual(paused["seq"], first["seq"])
        self.restart()
        self.assertEqual(self.view()["team"], paused)
        for action in ("pause", "review", "research", "revise"):
            self.reject(action)
        self.reject("consult", agent="CHART", question="근거는?")
        resumed = self.send("resume")
        self.assertFalse(resumed["paused"])
        self.assertEqual(resumed["opinions"], first["opinions"])
        # A late retry of the acknowledged pause cannot pause the meeting again.
        self.assertEqual(self.store.handle(self.cookie, pause, None), self.view())
        self.assertIsNotNone(self.send("review")["review"])
        self.send("pause")
        finished = self.send("finish")
        self.assertTrue(finished["finished"])
        self.assertFalse(finished["paused"])
        for action in ("resume", "pause", "finish", "review", "revise"):
            self.reject(action)
        self.reject("consult", agent="CHART", question="근거는?")
        self.restart()
        self.assertEqual(self.view()["team"], finished)
        fresh = self.send("research")
        self.assertGreater(fresh["seq"], finished["seq"])
        self.assertFalse(fresh["finished"] or fresh["paused"])
        self.assertIsNone(fresh["previous_seq"])
        self.assertIsNone(fresh["review"])

    def test_saved_question_uses_its_own_opinion_and_close_even_after_disconnect(self):
        first = self.send("research")
        chart = opinions(first)["CHART"]
        self.advance(69)
        question = dict(agent="CHART", question="판단 근거는?")
        self.reject("consult", **question)
        question["close_ms"] = first["close_ms"]
        request = self.command("consult", **question)
        team = self.send("consult", **question)
        self.assertEqual(team["seq"], first["seq"])
        self.assertEqual(team["opinions"], first["opinions"])
        answer, = team["questions"]
        self.assertEqual(answer["agent"], "CHART")
        self.assertEqual(answer["question"], question["question"])
        self.assertEqual(answer["reference"], chart["opinion_id"])
        self.assertEqual(answer["created_ms"], int(self.now*1000))
        self.assertIn(chart["evidence"][0], answer["answer"])
        self.restart()
        self.assertEqual(self.store.handle(self.cookie, request, None)["team"], team)
        with self.assertRaises(OverflowError):
            self.store.handle(self.cookie, dict(request, question="다른 질문"), None)
        self.assertEqual(self.view()["team"], team)
        self.reject("pause")
        self.assertTrue(self.send("pause", close_ms=first["close_ms"])["paused"])
        self.assertFalse(self.send("resume", close_ms=first["close_ms"])["paused"])
        self.assertTrue(self.send("finish", close_ms=first["close_ms"])["finished"])

    def test_review_revise_revote_updates_evidence_without_changing_the_original(self):
        first = self.send("research")
        initial = self.send("review")
        self.assertEqual(initial["review"]["votes"]["CHART"], "LONG")
        self.assertEqual(initial["review"]["decision"], "MORE_ANALYSIS")
        self.assertFalse(initial["review"]["shield_veto"])
        self.reject("review")
        questioned = self.send("consult", agent="DEVIL", question="반대 근거는?")
        originals = self.store.journal.read(self.cookie, self.owner)
        self.advance(69)
        revise = self.command("revise")
        updated = self.send("revise")
        self.assertIsNone(updated["review"])
        self.assertEqual(updated["round"], 2)
        self.assertEqual(updated["previous_seq"], first["seq"])
        self.assertEqual(updated["seq"], self.version)
        self.assertEqual(updated["questions"], questioned["questions"])
        self.assertEqual(updated["close_ms"], self.close)
        old, new = opinions(first), opinions(updated)
        changes = {r["agent"]: r for r in updated["revisions"]}
        self.assertEqual(len(changes), len(updated["revisions"]))
        changed = changes["CHART"]
        self.assertEqual((changed["old"], changed["new"]), ("LONG", "SHORT"))
        self.assertEqual(changed["previous"], old["CHART"]["opinion_id"])
        self.assertEqual(changed["current"], new["CHART"]["opinion_id"])
        self.assertNotEqual(changed["previous"], changed["current"])
        self.assertEqual(changed["reasons"], new["CHART"]["evidence"])
        self.assertIn("VOLATILITY_VETO", new["SHIELD"]["metrics"]["reasons"])
        final = self.send("review")
        vote = final["review"]
        self.assertEqual(vote["votes"]["CHART"], "SHORT")
        self.assertTrue(vote["shield_veto"])
        self.assertEqual(vote["decision"], "RISK_LIMIT")
        self.assertTrue(vote["entry_blocked"])
        self.assertFalse(vote["used_for_book"] or vote["orders_enabled"])
        self.assertNotEqual(vote["frame_id"], initial["review"]["frame_id"])
        self.reject("review")
        self.restart()
        self.assertEqual(self.store.handle(self.cookie, revise, None)["team"], final)
        saved = self.store.journal.read(self.cookie, self.owner)
        self.assertEqual(saved[:len(originals)], originals)
        for seq in (first["seq"], updated["seq"]):
            record = saved[seq-1]["data"]
            self.assertEqual(record["opinions"], first_round(record["frame"], calculate))
            for row in record["opinions"]:
                Agent(row["agent"]).review(row)

    def test_no_duplicate_out_of_order_future_or_unreviewed_evidence(self):
        first = self.send("research")
        later = snapshot(69)
        target = later["market"]["close_ms"]
        self.now = datetime.fromisoformat(later["asof"]).timestamp()
        self.reject("revise", snapshot=later, close_ms=target)
        reviewed = self.send("review")
        self.reject("revise")
        self.reject("revise", close_ms=target)
        earlier = snapshot(67)
        self.reject("revise", snapshot=earlier, close_ms=earlier["market"]["close_ms"])
        self.reject("revise", snapshot=dict(later, status="HISTORY"), close_ms=target, source="CSV")
        self.reject("revise", snapshot=dict(later, status="DELAYED"), close_ms=target)
        self.reject("revise", snapshot=dict(later, asof=first["asof"]), close_ms=target)
        duplicate = deepcopy(later)
        duplicate["market"]["bars"][-1]["timestamp_ms"] -= INTERVAL_MS
        self.reject("revise", snapshot=duplicate, close_ms=target)
        # One more genuine close cannot retroactively amend a published one.
        altered = deepcopy(later)
        altered["market"]["bars"][0]["volume"] += 1
        self.reject("revise", snapshot=altered, close_ms=target)
        self.assertEqual(self.view()["team"], reviewed)
        self.send("pause")
        self.advance(69)
        self.reject("revise")
        self.send("resume", close_ms=first["close_ms"])
        self.assertEqual(self.send("revise")["round"], 2)

    def test_trusted_clock_rejects_a_self_consistent_future_report(self):
        def ahead(data):
            now = datetime.fromisoformat(data["asof"])
            return dict(data, asof=(now + timedelta(seconds=1)).isoformat())

        # Both reports satisfy the internal publication-slot checks. Neither
        # the candle nor its evidence may be published before the server clock.
        later = snapshot(69)
        self.reject("research", snapshot=later, close_ms=later["market"]["close_ms"])
        self.reject("research", snapshot=ahead(self.data))
        first = self.send("research")
        self.reject("review", snapshot=ahead(self.data))
        self.send("review")
        self.reject("revise", snapshot=later, close_ms=later["market"]["close_ms"])
        self.advance(69)
        self.reject("revise", snapshot=ahead(self.data))
        self.assertEqual(self.send("revise")["previous_seq"], first["seq"])

    def test_review_rejects_earlier_same_candle_report_before_persisting(self):
        for action, count in (("research", 68), ("revise", 69)):
            self.advance(count)
            earlier = self.data
            cutoff = datetime.fromisoformat(earlier["asof"]) + timedelta(seconds=10)
            self.now = cutoff.timestamp()+10
            local = cutoff.astimezone(timezone(timedelta(hours=9)))
            self.data = dict(earlier, asof=local.isoformat())
            original = self.send(action)
            # The bars, source, checked ledger and server clock agree. Only
            # the report's as-of time regressed within this same candle.
            with self.assertRaisesRegex(ValueError, "^DESK_MARKET_CHANGED$"):
                self.store.handle(self.cookie, self.command("review"), lambda: earlier)
            self.assertEqual(self.view()["team"], original)
            self.assertEqual(self.view()["version"], self.version)
            # An equivalent UTC timestamp is valid and the same request can retry.
            self.data = dict(earlier, asof=cutoff.isoformat())
            self.send("review")
            self.assertIsNone(self.view()["scene_error"])
        self.send("finish")
        self.restart()
        request = dict(action="archive", owner=self.owner, expected=self.version)
        saved, = self.store.handle(self.cookie, request, None)["archive"]["items"]
        self.assertEqual((saved["initial_seq"], saved["seq"]), (3, 4))
        self.advance(70)
        memory = opinions(self.send("research"))["MEMORY"]
        self.assertEqual(memory["metrics"]["committee_last"]["seq"], 4)

    def test_authority_scope_and_immutable_server_fields(self):
        first = self.send("research")
        other, other_cookie = self.store.accounts.handle(dict(action="create"), "", None)
        for token, request in (("", self.command("finish")), (other_cookie, self.command("pause")),
                               (self.cookie, self.command("finish", owner=other["id"]))):
            with self.assertRaises(PermissionError):
                self.store.handle(token, request, None)
        self.assertIsNone(self.store.handle(other_cookie, {"action": "view"}, None)["team"])
        for action in ("pause", "resume", "finish", "review", "revise"):
            self.reject(action, agent="ATLAS")
        for extra in (dict(vote="LONG"), dict(opinions=first["opinions"]), dict(veto=False),
                      dict(review={}), dict(source="CSV"), dict(question="근거는?")):
            self.reject("pause", **extra)
        for agent in ("ALL", "COMMANDER", "unknown", None):
            self.reject("consult", agent=agent, question="근거는?")
        for text in ("", " ", "<script>", "\n", "가"*81):
            self.reject("consult", agent="CHART", question=text)
        self.reject("consult", agent="CHART", question="근거는?", reference="f"*64)
        self.assertEqual(self.view()["team"], first)

    def test_limits_survive_revisions_and_questions_cover_the_full_roster(self):
        names = list(ROLES)
        self.send("research")
        for agent in names[:11]:
            self.send("consult", agent=agent, question="근거는?")
        self.send("review")
        self.advance(69)
        self.send("revise")
        twelfth = self.send("consult", agent=names[11], question="가"*80)
        self.assertEqual([q["agent"] for q in twelfth["questions"]], names[:12])
        self.reject("consult", agent=names[12], question="추가 질문")
        self.send("review")
        for count in (70, 71):
            self.advance(count)
            self.assertEqual(self.send("revise")["round"], count-67)
            self.send("review")
        self.advance(72)
        self.reject("revise")
        fresh = self.send("research")
        self.assertEqual(fresh["round"], 1)
        self.assertEqual(fresh["questions"], [])
        for agent in names[12:]:
            asked = self.send("consult", agent=agent, question="판단 근거는?")
            self.assertEqual(asked["questions"][-1]["reference"], opinions(fresh)[agent]["opinion_id"])

    def test_competing_controls_commit_only_one_event(self):
        self.send("research")
        requests = [self.command("pause"), self.command("finish", request_id="f"*32)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.store.handle, self.cookie, body, None) for body in requests]
        success = [job.result() for job in jobs if job.exception() is None]
        self.assertEqual(len(success), 1)
        self.assertEqual(sum(isinstance(job.exception(), OverflowError) for job in jobs), 1)
        self.assertEqual(self.view(), success[0])
        self.assertEqual(success[0]["version"], 2)
        team = success[0]["team"]
        self.assertNotEqual(team["finished"], team["paused"])
