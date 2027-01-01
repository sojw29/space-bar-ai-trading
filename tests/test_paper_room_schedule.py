"""Session-scoped server execution, restarts, failure boundaries and forward grading."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import json

from agents import analysis_schedule as schedule
from agents import analysis_peer_frame as peer
from agents import analysis_team_session as session
from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL
from agents.analysis_desk_store import DeskStore
from agents.analysis_schedule_timing import DEFAULTS, LAG_MS, INTERVAL_MS
from agents.analysis_team import first_round, calculate

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_context import article
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_context import article
    from test_paper_room_team_controls import report


KST = timezone(timedelta(hours=9))
BASE = dict(interval=0, weekly="", monthly="", morning="", evening="", movement_bps=0, positions=False)


class _Source:
    public = True

    def __init__(self):
        self.calls = 0
        self.data = None

    def report(self):
        self.calls += 1
        return self.data


class ScheduleFixture(TestCase):
    def setUp(self):
        self.source = _Source()
        self.advance(0)
        self.now -= 31_000
        self.temp = self.enterContext(TemporaryDirectory())
        self.accounts = Accounts(Path(self.temp), "https://example.test", clock=lambda: self.now/1000)
        self.desk = DeskStore(self.accounts)
        account, header = self.accounts.handle(dict(action="create"), "", None)
        self.cookie = header.split(";")[0]
        self.owner = account["id"]
        self.code = account["code"]
        self.scheduler = schedule.Scheduler(self.desk, self.source)
        self.enterContext(patch("agents.analysis_team_session.first_round",
                                lambda f, compute=calculate, names=None: first_round(f, compute, names)))

    def advance(self, step):
        self.source.data = report(candles(200 + step)[-200:])
        self.close = self.source.data["market"]["close_ms"]
        self.now = self.close + LAG_MS

    @contextmanager
    def running(self, seconds=3600):
        with patch.object(schedule, "POLL_SECONDS", seconds), self.scheduler.running():
            yield

    def save(self, revision=0, enabled=True, config=None):
        body = dict(action="schedule", owner=self.owner, expected=revision, enabled=enabled,
                    config=config or self.config())
        return self.scheduler.handle(self.cookie, body)["schedule"]

    def config(self):
        local = datetime.fromtimestamp(self.close/1000, KST).strftime("%H:%M")
        return dict(BASE, morning=local, evening=local)

    def view(self):
        return self.scheduler.handle(self.cookie, dict(action="view"))


class ScheduleTests(ScheduleFixture):
    def test_research_profile_recalls_week_old_committee_after_login_not_automatic_renewal(self):
        self.accounts = Accounts(Path(self.temp), self.accounts.origin, clock=lambda: self.now/1000,
                                 offer_research=True)
        member, header = self.accounts.handle(dict(action="create_research"), "", None)
        self.cookie = header.split(";")[0]
        self.owner = member["id"]
        self.desk = DeskStore(self.accounts)
        self.scheduler = schedule.Scheduler(self.desk, self.source)
        with self.running():
            self.now = self.save()["next_ms"]
            self.scheduler.tick()
            before = self.desk.journal.read(self.cookie, self.owner)
            self.assertEqual([e["kind"] for e in before], ["RESEARCH","REVIEW","FINISH"])
        self.advance(8*288)
        self.now = self.close + 2000
        self.accounts = Accounts(Path(self.temp), self.accounts.origin, clock=lambda: self.now/1000)
        self.desk = DeskStore(self.accounts)
        self.scheduler = schedule.Scheduler(self.desk, self.source)
        with self.running():
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 1)
            with self.assertRaises(PermissionError):
                self.view()
            restored, header = self.accounts.handle(dict(action="login",code=member["code"]), "", None)
            self.cookie = header.split(";")[0]
            self.assertEqual(restored["expires"],member["expires"])
            self.assertEqual(self.view()["schedule"]["status"],"REAUTHORIZE")
            self.assertEqual(self.desk.journal.read(self.cookie,self.owner),before)
            next_ms = self.save(1)["next_ms"]
            self.assertEqual(next_ms,self.close + LAG_MS)
            with patch.object(self.source, "sources", object(), create=True), self.scheduler._reader() as db:
                self.assertEqual(self.scheduler._upcoming(db, self.now),self.close)
            self.now = next_ms
            self.scheduler.tick()
            self.scheduler.tick()
            later = self.desk.journal.read(self.cookie,self.owner)
            self.assertEqual(later[:3],before)
            self.assertEqual([e["kind"] for e in later[3:]],["RESEARCH","REVIEW","FINISH"])
            past = later[3]["data"]["frame"]["inputs"]["memory"]
            self.assertEqual([row["seq"] for row in past if row["kind"]=="REVIEW"],[2])
            self.assertEqual(self.view()["paper"]["history"],[])
            self.assertEqual(self.source.calls,2)
            self.accounts.handle(dict(action="delete",account=self.owner),self.cookie,None)
            with self.assertRaises(PermissionError):
                self.view()
            with self.scheduler._reader() as db:
                for table in ("accounts","team_events","team_heads","schedules","schedule_runs"):
                    self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)

    def test_watch_sees_scheduled_workers_until_the_atomic_commit(self):
        from agents.analysis_peer_frame import first_round as tracked

        before = json.dumps(self.source.data, sort_keys=True)
        watch = dict(action="watch", owner=self.owner)
        seen = []

        def compute(obs):
            if obs["agent"] == "ATLAS":
                seen.append(self.scheduler.handle(self.cookie, watch))
            return calculate(obs)

        def observe(frozen, compute=compute, names=None):
            return tracked(frozen, compute, names)

        with self.running(), patch.object(session, "first_round", observe):
            self.now = self.save()["next_ms"]
            self.scheduler.tick()
            current = self.scheduler.handle(self.cookie, watch)
        active, = seen
        self.assertEqual(active["version"], 0)
        self.assertEqual(set(active["activity"]), {"action", "source", "close_ms", "roles", "scheduled"})
        self.assertIs(active["activity"]["scheduled"], True)
        self.assertEqual((active["activity"]["action"], active["activity"]["source"]), ("research", "BYBIT"))
        self.assertEqual(active["activity"]["roles"]["ATLAS"], "RUNNING")
        self.assertEqual(active["activity"]["close_ms"], self.close)
        self.assertNotIn("activity", current)
        self.assertEqual(current["version"], 3)
        events = self.desk.journal.read(self.cookie, self.owner)
        self.assertEqual([e["kind"] for e in events], ["RESEARCH", "REVIEW", "FINISH"])
        self.assertNotIn("activity", events[0]["data"])
        self.assertTrue(all("scheduled" not in event["data"] for event in events))
        self.assertEqual(self.source.calls, 1)
        self.assertEqual(json.dumps(self.source.data, sort_keys=True), before)

    def test_real_worker_without_clients_restart_same_account_and_unrelated_user(self):
        done = Event()
        original = self.scheduler._save

        def signal(*args, **kwargs):
            original(*args, **kwargs)
            done.set()

        with self.running(.02), patch.object(self.scheduler, "_save", signal):
            self.assertEqual(self.view()["schedule"]["status"], "OFF")
            active = self.save()
            self.assertEqual(active["status"], "ACTIVE")
            self.assertEqual(active["next_ms"], self.close + LAG_MS)
            self.assertEqual(self.source.calls, 0)
            self.now = active["next_ms"]
            self.assertTrue(done.wait(5))
        self.scheduler = schedule.Scheduler(DeskStore(self.accounts), self.source)
        with self.running():
            self.scheduler.tick()
            desk = self.view()
            self.assertEqual(self.source.calls, 1)
            self.assertIsNone(desk["schedule"]["next_ms"])  # Next day is outside this login.
            run, = desk["schedule"]["history"]
            self.assertEqual((run["topics"], run["seq"], run["attempts"], run["state"]),
                             (["morning", "evening"], 1, 1, "DONE"))
            self.assertEqual(run["review_seq"], 2)
            self.assertNotIn("audit_seq", run)
            self.assertEqual(desk["version"], 3)
            self.assertEqual(len(desk["team"]["opinions"]), 15)
            self.assertTrue(desk["team"]["finished"])
            self.assertEqual(desk["scene"]["phase"], "FINISHED")
            self.assertFalse(desk["orders_enabled"])
            self.assertEqual(desk["paper"]["history"], [])
            raw = json.dumps(desk["schedule"])
            for private in (self.owner, self.cookie.split("=")[1], self.accounts.session(self.cookie), self.code):
                self.assertNotIn(private, raw)
            other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
            isolated = self.scheduler.handle(other, dict(action="view"))
            self.assertFalse(isolated["schedule"]["history"])
            self.assertEqual(isolated["schedule"]["status"], "OFF")
            self.assertIsNone(isolated["team"])

    def test_pause_no_session_renewal_relogin_needs_explicit_reenrollment(self):
        with self.running():
            config = dict(DEFAULTS)
            start = self.save(config=config)
            self.assertEqual(self.save(1, False, config)["status"], "PAUSED")
            self.now = start["next_ms"]
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 0)
            resumed = self.save(2, True, config)
            self.assertEqual(resumed["expires_ms"], start["expires_ms"])
            self.assertGreater(resumed["next_ms"], self.now)
            self.now = start["expires_ms"]
            self.scheduler.tick()
            with self.assertRaises(PermissionError):
                self.view()
            self.assertEqual(self.source.calls, 0)
            self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)[1].split(";")[0]
            saved = self.view()["schedule"]
            self.assertEqual(saved["config"], config)
            self.assertEqual(saved["status"], "REAUTHORIZE")
            self.assertIsNone(saved["next_ms"])
            self.assertEqual(self.save(3, True, config)["status"], "ACTIVE")
            self.now += (ACCOUNT_TTL - SESSION_TTL)*1000
            with self.accounts._writer() as (db, _):
                for table in ("schedules", "schedule_runs"):
                    self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_worker_disabled_without_current_source_or_outside_server_lifetime(self):
        for public in (False, True):
            self.source.public = public
            with self.assertRaisesRegex(ValueError, "SCHEDULE_OFFLINE"):
                self.save()
        self.source.public = False
        with self.running():
            self.assertEqual(self.view()["schedule"]["status"], "OFFLINE")
            with self.assertRaisesRegex(ValueError, "SCHEDULE_OFFLINE"):
                self.save()
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 0)

    def test_no_backfill_after_sleep_or_duplicate_on_backwards_clock(self):
        with self.running():
            self.save(config=dict(self.config(), positions=True))
        self.advance(15)
        self.scheduler = schedule.Scheduler(self.desk, self.source)
        with self.running():
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 0)
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 1)
            self.assertEqual([item["state"] for item in self.view()["schedule"]["history"]],
                             ["SKIPPED", "SKIPPED"])
            self.now -= 5*INTERVAL_MS
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 1)

    def test_stale_retry_after_restart_then_accepted_exactly_once(self):
        with self.running():
            self.now = self.save()["next_ms"]
            self.source.data["status"] = "DELAYED"
            self.scheduler.tick()
            first = self.view()["schedule"]
            self.assertEqual(first["history"][0]["state"], "RETRY")
        self.scheduler = schedule.Scheduler(self.desk, self.source)
        with self.running():
            self.source.data["status"] = "CURRENT"
            self.now = first["next_ms"]-1
            self.scheduler.tick()
            self.assertEqual(self.source.calls, 1)
            self.now += 1
            self.scheduler.tick()
            self.scheduler.tick()
            status = self.view()["schedule"]["history"][0]
            self.assertEqual((status["state"], status["attempts"]), ("DONE", 2))
            self.assertEqual(self.source.calls, 2)

    def test_changed_worker_and_failed_retry_never_publish_partial_committee_or_details(self):
        from agents.analysis_team import identity

        def conflicting_worker(frozen, compute=calculate, names=None):
            rows = first_round(frozen, compute, names)
            if names is None:
                # A newly started worker and the reviewing server disagree.
                memory = next(row for row in rows if row["agent"] == "MEMORY")
                memory["summary"] += " earlier code"
                memory["opinion_id"] = identity({k:v for k,v in memory.items() if k != "opinion_id"})
            return rows

        with self.running():
            self.now = self.save()["next_ms"]
            with patch.object(session, "first_round", conflicting_worker):
                self.scheduler.tick()
            failed = self.view()
            first, = failed["schedule"]["history"]
            self.assertEqual((failed["version"], first["state"]), (0, "RETRY"))
            self.assertIsNone(failed["team"])
            self.assertIn("재계산", first["message"])
            self.assertNotIn("earlier code", first["message"])
            self.now = failed["schedule"]["next_ms"]
            with patch.object(self.source, "report", side_effect=ValueError("RESEARCH_REPLAY_MISMATCH private")):
                self.scheduler.tick()
            second = self.view()
            self.assertNotIn("private", second["schedule"]["history"][0]["message"])
            self.assertEqual(second["version"], 0)
            self.now = second["schedule"]["next_ms"]
            self.scheduler.tick()
            self.scheduler.tick()
            restored = self.view()
            last, = restored["schedule"]["history"]
            self.assertEqual((last["state"], last["attempts"], restored["version"]), ("DONE", 3, 3))
            self.assertTrue(restored["team"]["finished"])
            self.assertFalse(restored["paper"]["history"])

    def test_bad_prices_stale_or_real_scope_never_commit_and_retries_are_finite(self):
        with self.running():
            self.now = self.save()["next_ms"]
            self.source.data["market"]["bars"][-2]["high"] = -1
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 0)
            self.now += schedule.RETRY_MS
            self.source.data = report(candles(200))
            self.source.data["orders_enabled"] = True
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 0)
            self.now += schedule.RETRY_MS
            with patch.object(self.source, "report", side_effect=RuntimeError(self.code)):
                for _ in range(5):
                    self.scheduler.tick()
                    self.now += 1_000
            stored = self.view()
            self.assertEqual(stored["version"], 0)
            row, = stored["schedule"]["history"]
            self.assertEqual((row["attempts"], row["state"]), (3, "FAILED"))
            self.assertNotIn(self.code, json.dumps(stored))

    def test_later_round_scores_matured_history_only_then_memory_can_read_it(self):
        with self.running():
            self.now = self.save()["next_ms"]
            self.scheduler.tick()
            for revision, step in enumerate((6, 7, 8), 1):
                self.advance(step)
                self.now -= 1000
                self.now = self.save(revision)["next_ms"]
                self.scheduler.tick()
                desk = self.view()
                self.assertEqual(desk["audit"]["scored"], 0 if step < 7 else 2)
                self.assertFalse(desk["audit"]["used_for_book"])
                latest, *_, first = desk["schedule"]["history"]
                self.assertEqual(first["review_seq"], 2)
                self.assertNotIn("audit_seq", first)
                self.assertNotIn("audit", latest["topics"])
                if step == 7:
                    # A legacy meeting can grade prior work without the
                    # independent catch-up switch. This is not its own grade.
                    self.assertEqual((latest["seq"], latest["review_seq"], latest["audit_seq"]), (7, 8, 10))
                    self.assertEqual({r["seq"] for r in desk["audit"]["items"] if r.get("audit_seq") == 10},
                                     {1, 2})
                else:
                    self.assertNotIn("audit_seq", latest)
                records = self.desk.journal.read(self.cookie, self.owner)
                last = next(e for e in reversed(records) if e["kind"] == "RESEARCH")
                memory = last["data"]["frame"]["inputs"].get("memory", [])
                # Prior conclusions may be remembered before an assessment.
                # The six-bar outcome must still appear no earlier than step 8.
                audits = [m for m in memory if m["kind"] == "AUDIT"]
                reviews = [m for m in memory if m["kind"] == "REVIEW"]
                self.assertEqual(len(memory), len(reviews) + len(audits))
                self.assertEqual(len(reviews), revision)
                self.assertEqual(len(audits), 2 if step == 8 else 0)
                self.assertTrue(all(m["finished_ms"] < self.close and "change_pct" not in m for m in reviews))
                self.assertTrue(all(m["created_ms"] < self.close for m in audits))
                if step == 8:
                    self.assertEqual({m["subject_seq"] for m in audits}, {1, 2})
                else:
                    opinion = next(o for o in last["data"]["opinions"] if o["agent"] == "MEMORY")
                    self.assertIsNone(opinion["metrics"]["committee_last"]["audit_seq"])
                    self.assertNotIn("audit_last", opinion["metrics"])
                self.assertEqual(desk["paper"]["history"], [])
                self.assertFalse(any(e["kind"].startswith("PAPER_") for e in records))

    def test_manual_stop_is_still_latched_even_when_every_topic_overlaps(self):
        with self.running():
            self.desk.handle(self.cookie, dict(owner=self.owner, action="risk_stop", expected=0,
                                              request_id="a"*32), self.source.report)
            self.now = self.save()["next_ms"]
            self.scheduler.tick()
            desk = self.view()
            self.assertTrue(desk["risk"]["halted"])
            self.assertTrue(desk["team"]["review"]["shield_veto"])
            self.assertEqual(desk["team"]["review"]["decision"], "HALTED")
            self.assertEqual(desk["version"], 4)

    def test_cold_start_completes_observer_then_chart_without_full_retry(self):
        with self.running():
            self.now = self.save()["next_ms"]
            queued = [dict(status="HISTORY", pending=["bybit"]),
                      dict(status="DELAYED", pending=["market"]), self.source.data]
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=queued) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 3)
            run, = self.view()["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"]), (1, "DONE"))

    def test_peer_collection_gets_a_turn_when_btc_first_arrives_at_the_eighth_check(self):
        with self.running():
            self.now = self.save()["next_ms"]
            cold = dict(status="HISTORY", pending=["bybit", "market"])
            first = dict(self.source.data, peer_coverage=dict(collecting=True),
                         pending=["bybit"], observations={"bybit":dict(status="PENDING")})
            later = dict(self.source.data, peer_coverage=dict(collecting=False))
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[cold]*8 + [first, later]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 10)
            self.assertEqual(self.view()["schedule"]["history"][0]["state"], "DONE")
            shield = next(o for o in self.view()["team"]["opinions"] if o["agent"] == "SHIELD")
            self.assertEqual(shield["status"], "OBSERVED")

    def test_only_a_due_session_can_prepare_the_page_without_claim_or_renewal(self):
        self.source.sources = object()
        with self.running(), patch.object(self.source, "prime_sources", create=True) as prepare:
            self.now = self.close + 2000
            self.scheduler.tick()
            prepare.assert_not_called()
            saved = self.save()
            self.scheduler.tick()
            prepare.assert_called_once_with(self.close)
            self.assertEqual(self.view()["schedule"], saved)
            self.assertEqual(self.source.calls, 0)
            self.assertEqual(self.view()["version"], 0)
            self.save(1, False)
            self.scheduler.tick()
            prepare.assert_called_once()
            self.save(2)
            self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
            self.scheduler.tick()
            prepare.assert_called_once()

    def test_failed_early_read_does_not_consume_or_delay_the_scheduled_attempt(self):
        self.source.sources = object()
        with self.running(), patch.object(self.source, "prime_sources", create=True, side_effect=OSError) as prepare:
            scheduled = self.save()
            self.now = self.close + 1999
            self.scheduler.tick()
            prepare.assert_not_called()
            self.now += 1
            with self.assertLogs(level="WARNING"):
                self.scheduler.tick()
            prepare.assert_called_once_with(self.close)
            self.now = self.close + 9000
            self.scheduler.tick()
            prepare.assert_called_once()
            self.now = scheduled["next_ms"]
            self.scheduler.tick()
            run, = self.view()["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"]), (1, "DONE"))
            self.assertEqual(self.source.calls, 1)

    def test_new_sources_get_one_bounded_wait_even_without_peer_comparisons(self):
        with self.running():
            self.now = self.save()["next_ms"]
            first = dict(self.source.data, source_coverage=dict(collecting=True))
            later = dict(self.source.data, source_coverage=dict(collecting=False))
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[first, later]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 2)
            run, = self.view()["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"]), (1, "DONE"))

    def test_pending_news_without_peer_sources_enters_the_same_scheduled_round(self):
        with self.running():
            self.now = self.save()["next_ms"]
            first = dict(self.source.data, pending=["news"], news_health=dict(status="PENDING"))
            checked = datetime.fromtimestamp(self.now/1000, timezone.utc)
            sources = ("coindesk", "cointelegraph")
            news = dict(observed=checked.isoformat(), degraded=False, topic_articles=[],
                        sources={k:dict(status="OK", stale=0, invalid=0) for k in sources},
                        articles=[article("Bitcoin", "one", seen=checked),
                                  article("Inflation", "two", source="cointelegraph", seen=checked)])
            health = dict(status="OK", checked=news["observed"], sources=dict.fromkeys(sources, "OK"),
                          accepted=dict.fromkeys(sources, 1))
            ready = dict(self.source.data, asof=news["observed"], pending=[], news=news, news_health=health)
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[first, ready]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)), \
                    patch.object(session, "first_round",
                                 lambda f, compute=peer.calculate, names=None: peer.first_round(f, compute, names)):
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 2)
            desk = self.view()
            run, = desk["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"], run["review_seq"]), (1, "DONE", 2))
            pulse = next(o for o in desk["team"]["opinions"] if o["agent"] == "PULSE")
            self.assertEqual((pulse["metrics"]["rss_status"], pulse["metrics"]["article_count"]), ("OK", 2))
            self.assertEqual(desk["team"]["review"]["votes"]["PULSE"], "WAIT")
            self.assertFalse(desk["orders_enabled"] or desk["paper"]["history"])

    def test_stalled_news_shares_the_eight_refresh_limit_and_abstains_without_retry(self):
        with self.running():
            self.now = self.save()["next_ms"]
            first = dict(self.source.data, pending=["news"], news_health=dict(status="PENDING"),
                         source_coverage=dict(collecting=True))
            pending = dict(first, source_coverage=dict(collecting=False))
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[first]*3 + [pending]*6) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)), \
                    patch.object(session, "first_round",
                                 lambda f, compute=peer.calculate, names=None: peer.first_round(f, compute, names)):
                self.scheduler.tick()
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 1 + 8)
            desk = self.view()
            run, = desk["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"], desk["version"]), (1, "DONE", 3))
            pulse = next(o for o in desk["team"]["opinions"] if o["agent"] == "PULSE")
            self.assertEqual((pulse["status"], pulse["direction"], pulse["metrics"]), ("INSUFFICIENT", "WAIT", {}))
            self.assertFalse(desk["orders_enabled"] or desk["paper"]["history"])

    def test_stalled_optional_comparison_has_bounded_grace_and_never_triggers_a_retry(self):
        with self.running():
            self.now = self.save()["next_ms"]
            self.source.data["peer_coverage"] = dict(collecting=True)
            wait = self.scheduler._stop.wait
            with patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
            self.assertEqual(self.source.calls, 1+8)
            run, = self.view()["schedule"]["history"]
            self.assertEqual((run["attempts"], run["state"]), (1, "DONE"))

    def test_stalled_feed_has_one_grace_period_per_close_and_no_order_path(self):
        with self.running():
            self.now = self.save()["next_ms"]
            self.source.data = dict(status="DELAYED", pending=["bybit", "market"])
            wait = self.scheduler._stop.wait
            with patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                for _ in range(4):
                    self.scheduler.tick()
                    self.now += schedule.RETRY_MS
            self.assertEqual(self.source.calls, 8+3)
            self.assertEqual(self.view()["version"], 0)
            self.assertEqual(self.view()["schedule"]["history"][0]["state"], "FAILED")
