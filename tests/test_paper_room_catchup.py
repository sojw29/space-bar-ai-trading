"""Opt-in forward grading on closed Bybit bars, independent of new committees."""
from datetime import datetime
from threading import Lock
from unittest.mock import Mock, patch

from agents.analysis_app import Research
from agents.analysis_schedule import RETRY_MS, EARLY_START_MS
from agents.analysis_schedule_timing import LAG_MS
from agents.ohlcv_indicators_v225 import PROVIDERS
if __package__:
    from .test_paper_room_schedule import BASE, ScheduleFixture
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_schedule import BASE, ScheduleFixture
    from test_paper_room import candles
    from test_paper_room_team_controls import report


ONLY = dict(BASE, audit=True)


class CatchUpTests(ScheduleFixture):
    def post(self, action):
        n = len(self.events())
        body = dict(action=action, owner=self.owner, expected=n, request_id=f"{n+1:032x}")
        if action != "audit":
            body.update(close_ms=self.close, agent="ALL", source="BYBIT")
        return self.scheduler.handle(self.cookie, body)

    def events(self):
        return self.desk.journal.read(self.cookie, self.owner)

    def start(self, config=ONLY, revision=0):
        # Journal commands are stamped at +10s. Enable before the +30s wake.
        self.now = self.close + LAG_MS - 1
        self.now = self.save(revision, config=config)["next_ms"]
        self.assertEqual(self.now, self.close+LAG_MS)

    def submit(self, step=0):
        self.advance(step)
        self.now = self.close+10_000
        self.post("convene")
        self.post("submit")

    def test_legacy_skips_without_a_meeting_explicit_grant_closes_the_gap(self):
        self.submit()
        self.advance(7)
        with self.running():
            self.start(dict(BASE, positions=True))
            self.scheduler.tick()
            first = self.view()
            self.assertEqual(first["schedule"]["history"][0]["state"], "SKIPPED")
            self.assertEqual(first["audit"]["items"][0]["status"], "READY")
            self.advance(8)
            self.start(dict(ONLY, positions=True), 1)
            self.scheduler.tick()
            saved = self.view()
            run = saved["schedule"]["history"][0]
            self.assertEqual((run["topics"], run["seq"], run["audit_seq"]), (["audit"], None, 3))
            self.assertIn("개인 모의 보유 없음", run["message"])
            self.assertEqual(saved["audit"]["scored"], 1)
            self.assertIsNone(saved["team"])
            self.assertFalse(saved["paper"]["history"])
            self.assertEqual([e["kind"] for e in self.events()], ["CONVENE", "SUBMIT", "AUDIT"])

    def test_no_work_does_not_prime_trades_or_contact_the_market(self):
        self.submit()
        self.advance(1)
        self.source.sources = object()
        self.source.prime_sources = Mock()
        with self.running(), patch.object(self.source, "report", side_effect=AssertionError) as fetch:
            self.start()
            for n in range(1, 7):
                self.advance(n)
                self.now = self.close + EARLY_START_MS
                self.scheduler.tick()
                self.now = self.close + LAG_MS
                self.scheduler.tick()
            self.assertEqual(self.view()["version"], 2)
            self.assertEqual([r["state"] for r in self.view()["schedule"]["history"]], ["SKIPPED"]*6)
            self.source.prime_sources.assert_not_called()
            fetch.assert_not_called()

    def test_save_rejects_unrequested_or_repeated_topics_before_journal_write(self):
        self.submit()
        self.advance(7)
        with self.running():
            self.start()
            job = self.scheduler._claim(self.owner)
            with patch.object(self.desk.journal, "_append_scheduled") as append:
                for topics in ([], ["audit", "audit"], ["morning", "audit"], ["positions"]):
                    with self.subTest(topics=topics), self.assertRaisesRegex(ValueError, "SCHEDULE_SCOPE"):
                        self.scheduler._save(job, topics, "", batch=[("AUDIT", {})])
                append.assert_not_called()
            self.scheduler._run(job)
            self.assertEqual(self.view()["audit"]["scored"], 1)

    def test_later_research_cannot_use_same_close_results(self):
        self.submit()
        self.advance(7)
        with self.running():
            self.start(dict(self.config(), audit=True))
            self.scheduler.tick()
            events = self.events()
            self.assertEqual([e["kind"] for e in events[2:]], ["RESEARCH", "REVIEW", "FINISH", "AUDIT"])
            first = self.view()["schedule"]["history"][0]
            self.assertEqual((first["seq"], first["audit_seq"]), (3, 6))
            self.assertEqual(first["topics"], ["morning", "evening", "audit"])
            old = events[2]["data"]["frame"]["inputs"]["memory"]
            self.assertEqual([r["kind"] for r in old], ["SUBMIT"])
            self.advance(8)
            self.start(dict(self.config(), audit=True), 1)
            self.scheduler.tick()
            later = self.events()[6]["data"]["frame"]["inputs"]["memory"]
            self.assertEqual([(r["seq"], r["subject_seq"]) for r in later if r["kind"]=="AUDIT"], [(6, 2)])
            self.assertEqual(self.events()[:6], events)

    def test_user_pause_is_neither_resumed_nor_modified_by_audit(self):
        self.submit()
        self.advance(1)
        self.now -= 1000
        self.post("research")
        paused = self.post("pause")
        self.advance(7)
        with self.running():
            self.start(dict(self.config(), audit=True))
            self.scheduler.tick()
            result = self.view()
            run = result["schedule"]["history"][0]
            self.assertIn("일시정지", run["message"])
            self.assertEqual(run["audit_seq"], 5)
            self.assertEqual(result["team"], paused["team"])
            self.assertEqual(result["scene"], paused["scene"])
            self.assertEqual([e["kind"] for e in self.events()], ["CONVENE","SUBMIT","RESEARCH","PAUSE","AUDIT"])

    def test_automatic_check_after_manual_grade_skips_duplicate(self):
        self.submit()
        self.advance(7)
        with self.running():
            self.start()
            expected = self.post("audit")
            with patch.object(self.source, "report", side_effect=AssertionError) as fetch:
                self.scheduler.tick()
                fetch.assert_not_called()
            saved = self.view()
            self.assertEqual(saved["version"], expected["version"])
            self.assertEqual(saved["audit"], expected["audit"])
            self.assertEqual(saved["schedule"]["history"][0]["state"], "SKIPPED")

    def test_lost_market_and_unavailable_history_then_observer_recovery(self):
        self.submit()
        self.submit(53)
        self.advance(60)
        with self.running():
            self.start()
            with patch.object(self.source, "report", return_value={"status": "DELAYED"}):
                self.scheduler.tick()
            self.assertEqual(self.view()["schedule"]["history"][0]["state"], "RETRY")
            self.assertEqual(self.view()["version"], 4)
            self.source.data = report(candles(260)[-55:])
            self.now += RETRY_MS
            self.scheduler.tick()
            partial = self.view()
            self.assertEqual((partial["audit"]["scored"], partial["audit"]["pending"]), (1, 1))
            self.assertIn("시세 누락 1건", partial["schedule"]["history"][0]["message"])
            self.advance(61)
            self.source.data = report(candles(261)[-55:])
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 5)
            self.assertIn("시세 누락", self.view()["schedule"]["history"][0]["message"])
            self.advance(62)
            rows = candles(262)
            self.source.data = report(rows[-55:])
            app = Research.__new__(Research)
            app.public, app.lock, app.history = True, Lock(), {}
            app.clock = lambda: datetime.fromisoformat(self.source.data["asof"])
            app.observations = {"bybit": dict(checked=self.source.data["asof"], close_ms=self.close,
                                             incident=None, _daily_rows=(PROVIDERS["bybit"], rows, {}))}
            self.desk.history = app.paper_history
            self.scheduler.tick()
            final = self.view()
            self.assertEqual(final["version"], 6)
            self.assertEqual((final["audit"]["scored"], final["audit"]["pending"]), (2, 0))
            recent, prior = final["audit"]["items"]
            self.assertEqual(recent, partial["audit"]["items"][0])
            self.assertEqual((prior["seq"], prior["audit_seq"], prior["bridged"]), (2, 6, 7))
            self.assertEqual((prior["open"], prior["close"]), (rows[201]["open"], rows[206]["close"]))
