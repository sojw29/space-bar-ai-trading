"""Opt-in forward grading on closed Bybit bars, independent of new committees."""
from datetime import datetime, timezone
from threading import Lock
from unittest.mock import Mock, patch

from agents.analysis_app import Research
from agents.analysis_observers import observation_status
from agents.paper_room_advisors import TRAIN_BARS
from agents.analysis_schedule import RETRY_MS, EARLY_START_MS
from agents.analysis_schedule_timing import INTERVAL_MS, LAG_MS
from agents.ohlcv_indicators_v225 import PROVIDERS
if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_schedule import BASE, ScheduleFixture
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_advisors import history
    from test_paper_room_schedule import BASE, ScheduleFixture
    from test_paper_room import candles
    from test_paper_room_team_controls import report


ONLY = dict(BASE, audit=True)


class CatchUpTests(ScheduleFixture):
    def login_before_wake(self):
        # advance() lands on the scheduled wake. Authenticate one second
        # earlier, before start() enrolls the job one millisecond before it.
        self.now = self.close + LAG_MS - 1000
        _, self.cookie = self.accounts.handle(dict(action="login", code=self.code), "", None)

    def test_manual_check_and_scheduler_share_audit_only_history_without_filling_orders(self):
        self.submit()
        self.advance(208)
        self.login_before_wake()
        rows = candles(408)
        check = dict(action="audit_check", owner=self.owner, expected=2)
        # No evidence yet. This must stay read-only and retryable.
        self.assertEqual(self.scheduler.handle(self.cookie, check)["audit_check"]["items"],
                         [dict(seq=2, state="GAP")])
        bridge = Mock(return_value=(rows[200:208], 6))
        paper = Mock(side_effect=AssertionError("separate execution history"))
        self.desk.audit_bridge, self.desk.history = bridge, paper
        self.desk.reconcile = Mock(return_value=True)
        self.assertEqual(self.scheduler.handle(self.cookie, check)["audit_check"]["items"],
                         [dict(seq=2, state="BRIDGE")])
        self.assertEqual(len(self.events()), 2)
        with self.running():
            self.start()
            before = self.view()
            self.scheduler.tick()
            after = self.view()
            self.assertEqual((after["audit"]["scored"], after["version"]), (1, 3))
            item, = after["audit"]["items"]
            self.assertEqual((item["open"], item["close"]), (rows[201]["open"], rows[206]["close"]))
            self.assertEqual((item["bridged"], item["indirect"]), (8, 6))
            self.assertEqual(after["paper"], before["paper"])
            self.assertEqual(after["risk"], before["risk"])
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 3)
        self.assertEqual(bridge.call_count, 2)
        paper.assert_not_called()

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

    def test_later_submission_proves_prices_after_rollover_without_retry_or_new_order(self):
        self.submit()
        self.submit(7)
        # The first 7 measured candles no longer fit in the chart. Log back
        # in before enabling the schedule, then let the server grade alone.
        self.advance(208)
        self.login_before_wake()
        with self.running():
            self.start()
            before = self.view()
            self.scheduler.tick()
            saved = self.view()
            job = saved["schedule"]["history"][0]
            self.assertEqual((job["topics"], job["state"], job["audit_seq"]), (["audit"], "DONE", 5))
            self.assertIsNone(job["seq"])
            self.assertEqual(saved["version"], 5)
            self.assertEqual(saved["paper"], before["paper"])
            self.assertEqual(saved["risk"], before["risk"])
            unanswered, recovered = saved["audit"]["items"]
            self.assertEqual((unanswered["seq"], unanswered["status"]), (4, "READY"))
            self.assertEqual((recovered["seq"], recovered["quote_submission_seq"]), (2, 4))
            self.assertEqual(len(recovered["rows"]), 7)
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 5)
            self.advance(209)
            self.scheduler.tick()
            final = self.view()
            self.assertEqual(final["audit"], saved["audit"])
            self.assertEqual(final["version"], 5)

    def test_audit_waits_for_an_inflight_observer_when_the_quote_is_outside_the_chart(self):
        self.submit()
        self.submit(7)
        self.advance(208)
        self.login_before_wake()
        # The chart has refreshed, but the Bybit journal read is still
        # checking the previous close. Its match can unlock the stored quote.
        delayed = dict(self.source.data, pending=["bybit"], observations={"bybit": dict(status="DELAYED")})
        with self.running():
            self.start()
            before = self.view()
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[delayed, self.source.data]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
                self.scheduler.tick()
            after = self.view()
            job = after["schedule"]["history"][0]
            self.assertEqual((job["state"], job["attempts"]), ("DONE", 1), job["message"])
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual((job["topics"], job["audit_seq"]), (["audit"], 5))
            self.assertEqual(after["audit"]["items"][1]["quote_submission_seq"], 4)
            self.assertEqual(after["paper"], before["paper"])
            self.assertEqual(after["risk"], before["risk"])
            self.assertEqual(after["version"], 5)

    def test_inflight_recheck_after_a_failed_local_read_unlocks_the_old_submission(self):
        self.submit()
        self.submit(7)
        self.advance(208)
        self.login_before_wake()
        # Research keeps the previous failure while the next worker is
        # active. Use its real publication logic but control both reads.
        archive = history(TRAIN_BARS)
        for bar in archive:
            bar["timestamp_ms"] -= TRAIN_BARS*INTERVAL_MS
        app = Research(archive, public=True, clock=lambda: datetime.fromtimestamp(self.now/1000, timezone.utc))
        app.latest = self.source.data["market"]
        app.next_attempt.update(news=float("inf"), bybit=0)
        verified = dict(self.source.data["observations"]["bybit"], incident=None,
                        _price_window=(app.latest["bars"], 200, 0))
        del verified["chart_check"]
        reader = app.observers["bybit"] = Mock()
        reader.read.side_effect = [OSError(), verified]
        with self.assertLogs(level="WARNING"):
            app.update("bybit")
        with patch("agents.analysis_app.Thread") as worker:
            pending = app.report()
            worker.return_value.start.assert_called_once()
            self.assertEqual((pending["pending"], pending["failed"]), (["bybit"], ["bybit"]))
            self.assertEqual(pending["observations"]["bybit"], dict(status="UNVERIFIED"))
            app.update("bybit")
            fresh = app.report()
            self.assertEqual(fresh["observations"]["bybit"]["chart_check"]["status"], "MATCHED")
        with self.running():
            self.start()
            before = self.view()
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[pending, fresh]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
                self.scheduler.tick()
            after = self.view()
            job = after["schedule"]["history"][0]
            self.assertEqual((job["state"], job["attempts"], fetch.call_count), ("DONE", 1, 2))
            self.assertEqual((after["version"], after["audit"]["items"][1]["quote_submission_seq"]), (5, 4))
            self.assertEqual(after["paper"], before["paper"])
            self.assertEqual(after["risk"], before["risk"])

    def test_failed_incident_needs_an_active_recheck_and_a_new_positive_match(self):
        self.submit()
        self.submit(7)
        self.advance(208)
        self.login_before_wake()
        with self.running():
            self.start()
            original = self.events()
            wait = self.scheduler._stop.wait
            for step in range(208, 215):
                self.advance(step)
                current = self.source.data
                incident = dict(current["observations"]["bybit"], incident=dict(recovery="PENDING"))
                del incident["chart_check"]
                failed = observation_status(incident, datetime.fromisoformat(current["asof"]))
                self.assertEqual(failed["status"], "FAILED")
                busy = dict(current, pending=["bybit"], observations={"bybit": failed})
                idle = dict(busy, pending=[])
                cases = {
                    208: [idle],
                    209: [dict(busy, market_waits={"bybit": dict(reason="RATE_LIMIT")})],
                    210: [busy, idle],
                    211: [busy]*9,
                    212: [dict(busy, observations={"bybit": dict(status="UNVERIFIED")}, failed=["news"])],
                    213: [dict(idle, observations={"bybit": dict(status="UNVERIFIED")}, failed=["bybit"])],
                    214: [busy, current],
                }
                reports = cases[step]
                with patch.object(self.source, "report", side_effect=reports) as fetch, \
                        patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                    self.scheduler.tick()
                self.assertEqual(fetch.call_count, len(reports))
                after = self.view()
                job = after["schedule"]["history"][0]
                if step < 214:
                    self.assertEqual((job["state"], job["attempts"]), ("SKIPPED", 1))
                    self.assertEqual(self.events(), original)
                else:
                    self.assertEqual((job["state"], job["audit_seq"]), ("DONE", 5))
                    self.assertEqual(after["audit"]["items"][1]["quote_submission_seq"], 4)

    def test_old_research_and_review_share_chart_grace_without_retrying_a_stalled_observer(self):
        self.advance(0)
        for action in ("research", "review", "finish"):
            self.post(action)
        self.submit(7)
        self.advance(208)
        self.login_before_wake()
        original = self.events()
        cold = dict(status="HISTORY", pending=["market"])
        loading = dict(self.source.data, pending=["bybit"], observations={"bybit": dict(status="PENDING")})
        with self.running():
            self.start()
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=[cold]*4 + [loading]*5) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
                self.now += RETRY_MS
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 1+8)
            job = self.view()["schedule"]["history"][0]
            self.assertEqual((job["state"], job["attempts"]), ("SKIPPED", 1))
            self.assertEqual(self.events(), original)
            self.advance(209)
            self.scheduler.tick()
            saved = self.events()
            self.assertEqual(saved[:-1], original)
            self.assertEqual(saved[-1]["kind"], "AUDIT")
            self.assertEqual([(r["seq"], r["quote_submission_seq"]) for r in saved[-1]["data"]["records"]],
                             [(1, 5), (2, 5)])

    def _grade_two_owners(self, *, stalled):
        older = self.owner, self.cookie, self.code
        account, header = self.accounts.handle(dict(action="create"), "", None)
        recent = account["id"], header.split(";")[0], account["code"]
        self.submit()
        self.submit(7)
        self.owner, self.cookie, self.code = recent
        self.advance(200)
        self.login_before_wake()
        self.submit(201)
        self.advance(208)
        cold = dict(status="HISTORY", pending=["market"])
        delayed = dict(self.source.data, pending=["bybit"], observations={"bybit": dict(status="DELAYED")})
        with self.running():
            users = []
            for self.owner, self.cookie, self.code in (recent, older):
                self.login_before_wake()
                self.start()
                users.append((self.owner, self.cookie, self.view()))
            # Order the two jobs explicitly even if SQLite breaks ties differently.
            with self.accounts._writer() as (db, _):
                db.execute("UPDATE schedules SET ready_ms=ready_ms+1 WHERE owner=?", (older[0],))
            self.now += 2
            # One extra read for the chart, then at most seven for the
            # second owner. Each job also has one initial report.
            reports = [cold, delayed, delayed] + ([delayed] * 8 if stalled else [self.source.data])
            wait = self.scheduler._stop.wait
            with patch.object(self.source, "report", side_effect=reports) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=lambda t: False if t == 1 else wait(t)):
                self.scheduler.tick()
                self.scheduler.tick()
            results = []
            for self.owner, self.cookie, before in users:
                after = self.view()
                self.assertEqual(after["paper"], before["paper"])
                self.assertEqual(after["risk"], before["risk"])
                job = after["schedule"]["history"][0]
                results.append((job["state"], job["attempts"], after["version"]))
            return results, fetch.call_count, after

    def test_second_owner_can_use_remaining_refreshes_for_a_late_observer(self):
        results, count, after = self._grade_two_owners(stalled=False)
        self.assertEqual((results, count), ([("DONE", 1, 3), ("DONE", 1, 5)], 4))
        self.assertEqual(after["audit"]["items"][1]["quote_submission_seq"], 4)

    def test_second_owner_cannot_restart_the_refresh_budget(self):
        results, count, _ = self._grade_two_owners(stalled=True)
        self.assertEqual((results, count), ([("DONE", 1, 3), ("SKIPPED", 1, 4)], 2+8))

    def test_direct_grading_does_not_wait_for_the_observer(self):
        self.submit()
        self.advance(7)
        self.source.data.update(pending=["bybit"], observations={"bybit": dict(status="PENDING")})
        with self.running():
            self.start()
            with patch.object(self.scheduler, "_refresh", side_effect=AssertionError):
                self.scheduler.tick()
            self.assertEqual(self.view()["audit"]["scored"], 1)

    def test_rate_limit_idle_journal_and_expiring_close_never_extend_the_wait(self):
        self.submit()
        self.advance(208)
        self.login_before_wake()
        with self.running():
            self.start()
            for step in (208, 209, 210):
                self.advance(step)
                self.source.data.update(pending=["bybit"], observations={"bybit": dict(status="DELAYED")})
                if step == 208:
                    self.source.data["market_waits"] = {"bybit": dict(reason="RATE_LIMIT", remaining_seconds=20)}
                elif step == 209:
                    self.source.data["pending"] = ["okx"]
                else:
                    self.now = self.close + INTERVAL_MS - 500
                with patch.object(self.scheduler, "_refresh", side_effect=AssertionError):
                    self.scheduler.tick()
                job = self.view()["schedule"]["history"][0]
                self.assertEqual((job["close_ms"], job["state"]), (self.close, "SKIPPED"))
            self.assertEqual(self.view()["version"], 2)

    def test_pausing_the_schedule_while_waiting_cancels_before_another_read(self):
        self.submit()
        self.submit(7)
        self.advance(208)
        self.login_before_wake()
        loading = dict(self.source.data, pending=["bybit"], observations={"bybit": dict(status="PENDING")})
        with self.running():
            self.start()
            wait = self.scheduler._stop.wait

            def pause(seconds):
                if seconds != 1:
                    return wait(seconds)
                self.save(1, False, ONLY)
                return False

            with patch.object(self.source, "report", side_effect=[loading, self.source.data]) as fetch, \
                    patch.object(self.scheduler._stop, "wait", side_effect=pause):
                self.scheduler.tick()
            self.assertEqual(fetch.call_count, 1)
            view = self.view()
            self.assertEqual(view["schedule"]["history"][0]["state"], "CANCELLED")
            self.assertEqual(view["version"], 4)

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
            self.assertIsNone(run["review_seq"])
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
            self.assertTrue(all(r["review_seq"] is None for r in self.view()["schedule"]["history"]))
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
            self.assertEqual((first["seq"], first["review_seq"], first["audit_seq"]), (3, 4, 6))
            self.assertEqual(first["topics"], ["morning", "evening", "audit"])
            old = events[2]["data"]["frame"]["inputs"]["memory"]
            self.assertEqual([r["kind"] for r in old], ["SUBMIT"])
            self.advance(8)
            self.start(dict(self.config(), audit=True), 1)
            self.scheduler.tick()
            later = self.events()[6]["data"]["frame"]["inputs"]["memory"]
            self.assertEqual([(r["seq"], r["subject_seq"]) for r in later if r["kind"]=="AUDIT"], [(6, 2)])
            self.assertEqual(self.events()[:6], events)
            self.advance(14)
            self.start(ONLY, 2)
            self.scheduler.tick()
            view = self.view()
            graded, _, earlier = view["schedule"]["history"]
            self.assertEqual(earlier, first)
            self.assertIsNone(graded["review_seq"])
            actual = next(row for row in view["audit"]["items"] if row["seq"] == earlier["review_seq"])
            self.assertEqual((actual["kind"], actual["prior_seq"], actual["audit_seq"]),
                             ("REVIEW", 3, graded["audit_seq"]))
            self.assertNotEqual(earlier["audit_seq"], actual["audit_seq"])

    def test_only_the_owners_scheduled_batch_can_supply_a_review_number(self):
        with self.running():
            self.start(self.config())
            self.scheduler.tick()
            for action in ("research", "review", "finish"):
                self.post(action)
            original = self.events()
            self.assertEqual([e["kind"] for e in original], ["RESEARCH", "REVIEW", "FINISH"]*2)
            self.assertEqual(self.view()["schedule"]["history"][0]["review_seq"], 2)
            calls = self.source.calls
            # A manual round can have exactly the same close and timestamp.
            # An altered scheduling index cannot relabel it as automatic.
            with self.accounts._writer() as (db, _):
                db.execute("UPDATE schedule_runs SET seq=4 WHERE owner=?", (self.owner,))
            row, = self.view()["schedule"]["history"]
            self.assertIsNone(row["seq"])
            self.assertIsNone(row["review_seq"])
            self.assertNotIn("audit_seq", row)
            self.assertEqual(self.source.calls, calls)
            self.assertEqual(self.events(), original)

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

    def test_amended_prior_does_not_starve_disjoint_window_or_retry_in_same_slot(self):
        # Pinned input and observation bars are [145,206] and [207,268].
        self.submit()
        self.submit(62)
        self.advance(69)
        self.source.data["market"]["bars"][190-69]["volume"] += 1
        original = self.events()
        with self.running():
            self.start(dict(self.config(), audit=True))
            before = self.view()
            self.scheduler.tick()
            partial = self.view()
            run = partial["schedule"]["history"][0]
            self.assertEqual(run["state"], "DONE", run["message"])
            self.assertEqual((run["topics"], run["audit_seq"]), (["audit"], 5))
            self.assertIsNone(run["seq"])
            self.assertIn("시세 불일치로 회의 보류", run["message"])
            self.assertIn("이전 의견 1건 사후 평가", run["message"])
            self.assertIn("시세 불일치 1건 보류", run["message"])
            self.assertNotIn("시세 누락", run["message"])
            recent, held = partial["audit"]["items"]
            self.assertEqual((recent["seq"], recent["audit_seq"], held["seq"], held["status"]),
                             (4, 5, 2, "READY"))
            saved = self.events()
            self.assertEqual(saved[:-1], original)
            self.assertEqual([r["seq"] for r in saved[-1]["data"]["records"]], [4])
            self.advance(70)
            self.source.data["market"]["bars"][190-70]["volume"] += 1
            self.scheduler.tick()
            skipped = self.view()
            run = skipped["schedule"]["history"][0]
            self.assertEqual((run["state"], run["attempts"], run["seq"]), ("SKIPPED", 1, None))
            self.assertNotIn("audit_seq", run)
            self.assertIn("시세 불일치 1건 보류", run["message"])
            self.assertEqual(skipped["audit"], partial["audit"])
            self.now += RETRY_MS
            with patch.object(self.source, "report", side_effect=AssertionError):
                self.scheduler.tick()
            self.assertEqual(self.events(), saved)
            self.advance(71)
            self.scheduler.tick()
            recovered = self.view()
            self.assertEqual((recovered["audit"]["scored"], recovered["audit"]["pending"]), (2, 0))
            self.assertEqual(recovered["audit"]["items"][0], recent)
            self.assertEqual(recovered["audit"]["items"][1]["audit_seq"], 6)
            self.assertEqual(self.events()[:-1], saved)
            self.assertEqual([r["seq"] for r in self.events()[-1]["data"]["records"]], [2])
            self.advance(72)
            self.scheduler.tick()
            self.assertEqual(self.view()["version"], 6)
            for result in (partial, skipped, recovered):
                self.assertIsNone(result["audit_error"])
                self.assertFalse(result["orders_enabled"])
                for key in ("paper", "risk", "team", "events"):
                    self.assertEqual(result[key], before[key])

    def test_missing_and_conflicting_prices_are_reported_separately(self):
        for step in (0, 20, 82):
            self.submit(step)
        self.advance(89)
        # Bar 200 is missing for #2. Bar 215 disagrees only with #4.
        self.source.data = report(candles(289)[201:])
        self.source.data["market"]["bars"][215-201]["volume"] += 1
        with self.running():
            self.start()
            self.scheduler.tick()
            status = self.view()
            run = status["schedule"]["history"][0]
            self.assertEqual(run["state"], "DONE", run["message"])
            self.assertEqual(run["audit_seq"], 7)
            for message in ("시세 누락 1건 보류", "시세 불일치 1건 보류"):
                self.assertIn(message, run["message"])
            self.assertEqual([r["seq"] for r in self.events()[-1]["data"]["records"]], [6])
            self.advance(90)
            self.scheduler.tick()
            self.assertEqual([r["seq"] for r in self.events()[-1]["data"]["records"]], [2, 4])
            self.assertEqual(self.view()["audit"]["scored"], 3)

    def test_disputed_chart_is_never_pinned_by_a_meeting_before_or_after_grading(self):
        self.submit()
        original = self.events()
        with self.running():
            for revision, step in enumerate((6, 7)):
                self.advance(step)
                self.source.data["market"]["bars"][190-step]["volume"] += 1
                self.start(dict(self.config(), audit=True), revision)
                self.scheduler.tick()
                result = self.view()
                run = result["schedule"]["history"][0]
                self.assertEqual((run["state"], run["attempts"], run["seq"]), ("SKIPPED", 1, None))
                self.assertNotIn("audit_seq", run)
                self.assertIn("시세 불일치로 회의 보류", run["message"])
                self.assertEqual(result["audit"]["items"][0]["status"], "PENDING" if step == 6 else "READY")
                self.assertEqual(self.events(), original)
            # No conflicting new research frame can prevent subsequent recovery.
            self.advance(8)
            self.scheduler.tick()
            saved = self.events()
            self.assertEqual(saved[:-1], original)
            self.assertEqual([r["seq"] for r in saved[-1]["data"]["records"]], [2])
            self.assertEqual(self.view()["audit"]["scored"], 1)
            # A later report amends an already assessed observation, outside
            # the submission's original 55-bar input. No subjects remain due.
            self.advance(9)
            self.source.data["market"]["bars"][205-9]["volume"] += 1
            self.start(dict(self.config(), audit=True), 2)
            self.scheduler.tick()
            run = self.view()["schedule"]["history"][0]
            self.assertEqual(run["state"], "SKIPPED")
            self.assertIn("시세 불일치로 회의 보류", run["message"])
            self.assertEqual(self.events(), saved)

    def test_blocked_meeting_without_audit_grant_cannot_grade_a_disjoint_window(self):
        self.submit()
        self.submit(62)
        self.advance(69)
        self.source.data["market"]["bars"][190-69]["volume"] += 1
        original = self.events()
        with self.running():
            self.start(self.config())
            self.scheduler.tick()
            run = self.view()["schedule"]["history"][0]
            self.assertEqual(run["state"], "SKIPPED")
            self.assertIn("시세 불일치로 회의 보류", run["message"])
            self.assertNotIn("audit_seq", run)
            self.assertEqual(self.events(), original)

    def test_matched_submission_after_rate_recovery_avoids_wait_for_observer_bridge(self):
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
            saved = self.view()
            self.assertEqual((saved["audit"]["scored"], saved["audit"]["pending"]), (2, 0))
            latest, earlier = saved["audit"]["items"]
            self.assertEqual(earlier["quote_submission_seq"], latest["seq"])
            self.assertNotIn("quote_submission_seq", latest)
            self.assertEqual(earlier["audit_seq"], latest["audit_seq"])
            self.assertFalse(saved["paper"]["history"])

    def test_lost_market_and_unavailable_history_then_observer_recovery(self):
        self.submit()
        # A matched second submission at +53 would now close the gap
        # before the observer returns. Keep testing an unverified source.
        self.advance(53)
        self.now = self.close + 10_000
        self.source.data["observations"] = {}
        self.post("convene")
        self.post("submit")
        self.assertNotIn("audit_quote_id", self.events()[-1]["data"])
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
