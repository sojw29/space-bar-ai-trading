"""Authenticated version hints using a temporary ledger and in-memory HTTP bytes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from agents import analysis_team_store as journal
from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL
from agents.analysis_app import handler
from agents.analysis_peer_frame import calculate, first_round, frame
from agents.analysis_schedule_timing import LAG_MS
from agents.analysis_team_activity import Activity
from agents.analysis_team_roles import ROLES
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_source_frame import sample
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_source_frame import sample
    from test_paper_room_team_controls import report


class TeamWatchTests(TestCase):
    def setUp(self):
        self.now = 1700000000.125
        folder = self.enterContext(TemporaryDirectory())
        self.accounts = Accounts(Path(folder), "https://preview.example", clock=lambda: self.now)
        user, header = self.accounts.handle({"action": "create"}, "", None)
        self.owner, self.code = user["id"], user["code"]
        self.cookie = header.split(";")[0]
        self.body = dict(action="watch", owner=self.owner)
        self.service = handler(SimpleNamespace(report=Mock(side_effect=AssertionError)), self.accounts)
        self.scheduler = self.service.scheduler
        self.store = self.scheduler.desk.journal
        self.enterContext(patch.object(self.service, "log_message"))

    def request(self, status, *, body=None, cookie=None, extra="", method="POST"):
        payload = self.body if body is None else body
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        token = self.cookie if cookie is None else cookie
        headers = (f"{method} /api/desk HTTP/1.1\r\nOrigin: {self.accounts.origin}\r\n"
                   f"Cookie: {token}\r\nContent-Type: application/json\r\n"
                   f"Content-Length: {len(raw)}\r\n{extra}\r\n")
        # Exercise the real parser, auth and response handling without a socket.
        conn = Mock()
        conn.gettimeout.return_value = 5
        conn.makefile.return_value = BytesIO()
        conn.recv_into.side_effect = BytesIO(headers.encode()+raw).readinto
        self.service(conn, ("localhost", 0), None)
        response = b"".join(bytes(c.args[0]) for c in conn.sendall.call_args_list)
        fields, data = response.split(b"\r\n\r\n", 1)
        self.assertEqual(int(fields.split()[1]), status)
        self.assertIn(b"Cache-Control: no-store", fields)
        self.assertNotIn(b"Set-Cookie:", fields)
        if status != 200:
            self.assertFalse(data)
            return
        return json.loads(data)

    def append(self, expected, kind="MEETING_OPEN"):
        return self.store.append(self.cookie, self.owner, expected=expected, kind=kind,
                                 request_id=f"{expected:032x}", data={})

    def test_empty_and_committed_hints_read_no_view_schedule_or_market(self):
        result = dict(owner=self.owner, version=0, paper_only=True, orders_enabled=False,
                      session_expires=int(self.now)+SESSION_TTL, session_remaining_ms=SESSION_TTL*1000-125)
        self.assertEqual(self.request(200), result)
        event = self.append(0)
        self.now += 2
        with patch.object(self.scheduler, "view", side_effect=AssertionError), \
                patch.object(self.accounts, "_writer", side_effect=AssertionError), \
                patch.object(self.store, "_verified", side_effect=AssertionError):
            for _ in range(2):
                self.assertEqual(self.request(200), dict(result, version=1,
                                 session_remaining_ms=SESSION_TTL*1000-2125))
        self.assertEqual(self.store.read(self.cookie, self.owner), [event])
        self.assertEqual(self.request(200, body={"action": "view"})["version"], 1)

    def test_no_auth_bypass_or_extra_request_fields(self):
        self.append(0)
        other, header = self.accounts.handle({"action": "create"}, "", None)
        token = header.split(";")[0]
        other_body = dict(self.body, owner=other["id"])
        self.assertEqual(self.request(200, cookie=token, body=other_body)["version"], 0)
        self.request(403, body=other_body)
        for cookie in ("", token, token+"; "+self.cookie, self.cookie+"; "+self.cookie):
            self.request(403, cookie=cookie)
        self.request(403, extra=f"Cookie: {self.cookie}\r\n")
        self.request(403, extra="Sec-Fetch-Site: cross-site\r\n")
        self.request(404, method="GET")
        self.request(400, body={"action": "watch"})
        self.request(400, body=b'{"action":"view","action":"watch"}')
        for fields in (dict(owner=1), dict(owner=""), dict(expected=1), dict(request_id="a"*32),
                       dict(question="조회"), dict(action="WATCH")):
            self.request(400, body=dict(self.body, **fields))

    def test_session_rotation_logout_and_deletion(self):
        self.append(0)
        login = dict(action="login", code=self.code)
        for action in ("logout", "delete"):
            _, renewed = self.accounts.handle(login, "", None)
            self.request(403)
            self.cookie = renewed.split(";")[0]
            self.assertEqual(self.request(200)["version"], 1)
            self.accounts.handle(dict(action=action, account=self.owner), self.cookie, None)
            self.request(403)

    def test_expiry_at_read_completion_and_account_ttl(self):
        start = self.now
        end = int(start) + SESSION_TTL
        with patch.object(self.accounts, "clock", side_effect=[start, start, end]):
            self.request(403)
        self.now = end
        self.request(403)
        self.now = int(start) + ACCOUNT_TTL - 1
        _, renewed = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.cookie = renewed.split(";")[0]
        self.assertEqual(self.request(200)["session_remaining_ms"], 1000)
        self.now += 1
        self.request(403)

    def test_head_or_tail_inconsistency_and_clock_rollback_fail_closed(self):
        self.append(0)
        self.now += 1
        self.append(1)
        self.now -= 1
        self.request(503)
        self.now += 1
        with closing(sqlite3.connect(self.accounts.path)) as db, closing(sqlite3.connect(":memory:")) as copy:
            db.backup(copy)
            for sql in ("DELETE FROM team_heads", "DELETE FROM team_events",
                        "DELETE FROM team_events WHERE seq=1",
                        "UPDATE team_heads SET seq=1", "UPDATE team_heads SET payload_bytes=0",
                        "UPDATE team_heads SET digest='bad'", "UPDATE team_events SET digest='bad'",
                        "UPDATE team_events SET created_ms=0", "UPDATE team_heads SET seq=9000"):
                with self.subTest(sql=sql):
                    with db:
                        db.execute(sql)
                    self.request(503)
                    copy.backup(db)
            # A hint must never replace the full journal's body/chain check.
            with db:
                db.execute("UPDATE team_events SET data='[]' WHERE seq=1")
            self.assertEqual(self.request(200)["version"], 2)
            self.request(503, body={"action": "view"})

    def test_protective_orders_and_emergency_reserve_are_visible(self):
        with patch.object(journal, "MAX_EVENTS", 1), patch.object(journal, "MAX_TOTAL_BYTES", 2):
            self.append(0)
            for i in range(1, 17):
                self.append(i, "PAPER_SYNC")
            self.assertEqual(self.request(200)["version"], 17)
            self.append(17, "RISK_STOP")
            self.assertEqual(self.request(200)["version"], 18)
            with closing(sqlite3.connect(self.accounts.path)) as db, db:
                db.execute("UPDATE team_events SET data='[]' WHERE seq=18")
            self.request(503)

    def test_manual_and_scheduled_review_at_same_close_and_version_are_private(self):
        data = report(candles())
        close = data["market"]["close_ms"]
        self.now = close/1000 - 1
        worker = self.scheduler
        worker.research = SimpleNamespace(public=True, report=lambda: data)
        self.enterContext(patch("agents.analysis_schedule.POLL_SECONDS", 3600))
        self.enterContext(worker.running())
        other, header = self.accounts.handle({"action": "create"}, "", None)
        cookie = header.split(";")[0]
        owner = other["id"]
        watch = dict(self.body, owner=owner)
        # Start the scheduled batch at version one as well. A review must
        # never publish its hint against the not-yet-committed initial round.
        worker.handle(cookie, dict(action="risk_stop", owner=owner, expected=0, request_id="d"*32))
        morning = datetime.fromtimestamp(close/1000, timezone(timedelta(hours=9))).strftime("%H:%M")
        config = dict(interval=0, morning=morning, evening="", weekly="", monthly="",
                      movement_bps=0, positions=False)
        setup = worker.handle(cookie, dict(action="schedule", owner=owner, expected=0, enabled=True, config=config))
        self.assertEqual(setup["schedule"]["next_ms"], close + LAG_MS)
        self.now = (close + LAG_MS)/1000
        body = dict(action="research", owner=self.owner, expected=0, request_id="a"*32,
                    source="BYBIT", close_ms=close, agent="ALL")

        def initial(obs):
            if obs["agent"] == excluded:
                raise ValueError("private")
            return calculate(obs)

        excluded = "NOVA"
        with patch("agents.analysis_peer_frame.team.isolated", initial):
            worker.handle(self.cookie, body)
        original = self.store.read(self.cookie, self.owner)
        before = self.store.read(cookie, owner)
        entered, release, counted = Event(), Event(), Lock()
        running = []

        def replay(obs):
            with counted:
                running.append(obs["agent"])
                if len(running) == 8:
                    entered.set()
            if not release.wait(15):
                raise TimeoutError
            return calculate(obs)

        excluded = "WHALE"
        review = dict(body, action="review", expected=1, request_id="b"*32)
        with patch("agents.analysis_peer_frame.team.isolated", initial), \
                patch("agents.analysis_team_session.calculate", replay), ThreadPoolExecutor(2) as pool:
            manual = pool.submit(worker.handle, self.cookie, review)
            scheduled = pool.submit(worker.tick)
            try:
                self.assertTrue(entered.wait(5))
                for result, skipped in ((self.request(200), "NOVA"),
                                        (self.request(200, body=watch, cookie=cookie), "WHALE")):
                    self.assertEqual(result["version"], 1)
                    roles = result["activity"]["roles"]
                    self.assertEqual(result["activity"], dict(action="review", source="BYBIT",
                                                              close_ms=close, roles=roles))
                    self.assertEqual(set(roles), set(ROLES))
                    self.assertEqual(roles[skipped], "EXCLUDED")
                    self.assertCountEqual(roles.values(), ["EXCLUDED"]+["RUNNING"]*4+["WAITING"]*10)
                self.request(403, body=watch)
                self.assertIsNone(worker.desk.activity.snapshot(owner, 2))
                self.assertEqual(self.store.read(cookie, owner), before)
                self.assertEqual(self.store.read(self.cookie, self.owner), original)
            finally:
                release.set()
            manual.result(timeout=10)
            scheduled.result(timeout=10)
        self.assertCountEqual(running, [role for role in ROLES for skip in ("WHALE", "NOVA") if role != skip])
        for who in (self.owner, owner):
            self.assertIsNone(worker.desk.activity.snapshot(who, 1))
        self.assertEqual(worker.handle(self.cookie, review)["version"], 2)
        self.assertEqual(self.store.read(self.cookie, self.owner)[:1], original)
        batch = self.store.read(cookie, owner)
        self.assertEqual([e["kind"] for e in batch], ["RISK_STOP", "RESEARCH", "REVIEW", "FINISH"])
        self.assertEqual(batch[2]["data"]["review"]["decision"], "HALTED")
        self.assertTrue(all("activity" not in e["data"] for e in batch))

    def test_verify_an_older_department_during_an_outage_never_exposes_a_reply(self):
        desk = self.scheduler.desk
        first, current = report(candles()), report(candles(56))
        first["status"] = "HISTORY"
        with patch("agents.analysis_peer_frame.team.isolated", calculate):
            for i, (source, data) in enumerate((("CSV", first), ("BYBIT", current))):
                self.now = datetime.fromisoformat(data["asof"]).timestamp()
                body = dict(action="research", owner=self.owner, expected=i, request_id=str(i)*32,
                            source=source, close_ms=data["market"]["close_ms"], agent="ALL")
                desk.handle(self.cookie, body, lambda: data)
        before = self.store.read(self.cookie, self.owner)
        verify = dict(action="brief", expected=2, owner=self.owner, request_id="a"*32, agent="MARKET",
                      round_seq=1, reply_seq=0, task="VERIFY", question="과거 자료로 재계산해 줘")
        entered, release, counted = Event(), Event(), Lock()
        running = []

        def repeat(obs):
            with counted:
                running.append(obs["agent"])
                if len(running) == 3:
                    entered.set()
            if not release.wait(15):
                raise TimeoutError
            return calculate(obs)

        offline = Mock(side_effect=AssertionError("must not request the latest price"))
        with patch("agents.analysis_peer_frame.team.isolated", repeat), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(desk.handle, self.cookie, verify, offline)
            try:
                self.assertTrue(entered.wait(5))
                roles = dict.fromkeys(ROLES, "UNASSIGNED")
                roles.update(dict.fromkeys(("CHART","FLOW","HUNTER"), "RUNNING"))
                roles.update(dict.fromkeys(("NOVA","PULSE","WHALE"), "UNAVAILABLE"))
                expected = dict(action="verify", source="CSV", round_seq=1,
                                close_ms=first["market"]["close_ms"], roles=roles)
                self.assertEqual(self.request(200)["activity"], expected)
                self.assertIsNone(desk.activity.snapshot(self.owner, 1))
                self.assertEqual(before, self.store.read(self.cookie, self.owner))
                other, header = self.accounts.handle({"action": "create"}, "", None)
                self.request(403, cookie=header.split(";")[0])
                self.assertIsNone(desk.activity.snapshot(other["id"], 2))
                # Review has a different worker pool, but must never take over
                # the private activity or publish a competing version.
                with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                    desk.handle(self.cookie, dict(body, expected=2, action="review", request_id="b"*32),
                                lambda: current)
                self.assertEqual(self.request(200)["activity"], expected)
            finally:
                release.set()
            result = pending.result(timeout=10)
        self.assertCountEqual(running, ["CHART", "FLOW", "HUNTER"])
        self.assertIsNone(desk.activity.snapshot(self.owner, 2))
        self.assertNotIn("activity", self.request(200))
        self.assertEqual(result["team"]["seq"], 2)
        reply, = result["dialogue"]["items"]
        self.assertEqual(reply["round_seq"], 1)
        self.assertCountEqual([r["verification"] for r in reply["replies"]], ["MATCH"]*3+["UNAVAILABLE"]*3)
        with patch("agents.analysis_team_session.first_round", side_effect=AssertionError):
            self.assertEqual(desk.handle(self.cookie, verify, offline)["version"], 3)
            unavailable = dict(verify, agent="NOVA", expected=3, request_id="c"*32)
            desk.handle(self.cookie, unavailable, offline)
        self.assertIsNone(desk.activity.snapshot(self.owner, 3))
        updated = self.store.read(self.cookie, self.owner)
        self.assertEqual(updated[:2], before)
        self.assertEqual([e["kind"] for e in updated[2:]], ["BRIEF", "BRIEF"])
        self.assertTrue(all("activity" not in e["data"] for e in updated))
        offline.assert_not_called()

    def test_review_replay_failure_drops_hint_and_keeps_original(self):
        data = report(candles())
        self.now = datetime.fromisoformat(data["asof"]).timestamp()
        desk = self.scheduler.desk
        body = dict(action="research", owner=self.owner, expected=0, request_id="a"*32,
                    source="BYBIT", close_ms=data["market"]["close_ms"], agent="ALL")
        with patch("agents.analysis_peer_frame.team.isolated", calculate):
            desk.handle(self.cookie, body, lambda: data)
        original = self.store.read(self.cookie, self.owner)
        review = dict(body, action="review", expected=1, request_id="b"*32)
        with patch("agents.analysis_team_session.calculate", side_effect=RuntimeError("private")):
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                desk.handle(self.cookie, review, lambda: data)
        self.assertNotIn("activity", self.request(200))
        self.assertEqual(self.store.read(self.cookie, self.owner), original)
        self.assertEqual(desk.handle(self.cookie, review, lambda: data)["version"], 2)

    def test_live_watch_does_not_hold_a_writer_or_outlive_an_emergency_stop(self):
        desk = self.scheduler.desk
        data = report(candles())
        self.now = datetime.fromisoformat(data["asof"]).timestamp()
        body = dict(action="research", owner=self.owner, expected=0, request_id="a"*32,
                    source="BYBIT", close_ms=data["market"]["close_ms"], agent="ALL")
        entered, release = Event(), Event()

        def compute(obs):
            entered.set()
            if not release.wait(10):
                raise TimeoutError
            return calculate(obs)

        with patch("agents.analysis_peer_frame.team.isolated", side_effect=compute), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(desk.handle, self.cookie, body, lambda: data)
            try:
                self.assertTrue(entered.wait(5))
                active = self.request(200)["activity"]
                self.assertEqual(set(active), {"action", "source", "close_ms", "roles"})
                self.assertEqual(set(active["roles"]), set(ROLES))
                self.assertIn("RUNNING", active["roles"].values())
                self.assertIn("WAITING", active["roles"].values())
                other, header = self.accounts.handle({"action": "create"}, "", None)
                self.assertNotIn("activity", self.request(200, cookie=header.split(";")[0],
                                                        body=dict(self.body, owner=other["id"])))
                self.request(403, cookie=header.split(";")[0])
                with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                    desk.handle(self.cookie, dict(body, request_id="b"*32), lambda: data)
                self.assertIn("activity", self.request(200))
                stopped = desk.handle(self.cookie, dict(action="risk_stop", owner=self.owner,
                                      expected=0, request_id="c"*32), None)
                self.assertTrue(stopped["risk"]["halted"])
                watch = self.request(200)
                self.assertEqual(watch["version"], 1)
                self.assertNotIn("activity", watch)
                self.assertIsNotNone(desk.activity.snapshot(self.owner, 0))
                self.accounts.handle({"action": "logout", "account": self.owner}, self.cookie, None)
                self.request(403)
            finally:
                release.set()
            with self.assertRaises(PermissionError):
                pending.result(timeout=10)
        self.assertIsNone(desk.activity.snapshot(self.owner, 0))
        _, renewed = self.accounts.handle({"action": "login", "code": self.code}, "", None)
        events = self.store.read(renewed.split(";")[0], self.owner)
        self.assertEqual([e["kind"] for e in events], ["RISK_STOP"])


class WorkStatusTests(TestCase):
    def setUp(self):
        self.activity = Activity()
        self.market = report(candles())
        self.body = dict(action="research", expected=2, source="BYBIT",
                         close_ms=self.market["market"]["close_ms"], request_id="a"*32)

    def snapshot(self):
        return self.activity.snapshot("owner", 2)

    def test_actual_worker_states_are_isolated_and_never_copy_the_request(self):
        frozen = frame(self.market)
        entered, release, counted = Event(), Event(), Lock()
        started = set()

        def compute(obs):
            name = obs["agent"]
            snap = self.snapshot()
            with counted:
                if snap and snap["roles"][name] == "RUNNING":
                    started.add(name)
                if len(started) == 4:
                    entered.set()
            if not release.wait(10):
                raise TimeoutError
            if name == "ATLAS":
                raise ValueError("do not publish exception details")
            if name == "NOVA":
                return {}
            return calculate(obs)

        def work():
            with self.activity.track("owner", self.body):
                self.assertIsNone(self.snapshot())
                rows = first_round(frozen, compute)
                return rows, self.snapshot()

        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(work)
            try:
                self.assertTrue(entered.wait(5))
                snap = self.snapshot()
                expected = dict.fromkeys(ROLES, "WAITING")
                expected.update(dict.fromkeys(started, "RUNNING"))
                self.assertEqual(snap, dict(action="research", source="BYBIT",
                                            close_ms=frozen["close_ms"], roles=expected))
                self.assertIsNone(self.activity.snapshot("owner", 3))
                self.assertIsNone(self.activity.snapshot("other", 2))
                self.assertIsNone(Activity().snapshot("owner", 2))
                snap["roles"].clear()
                with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                    with self.activity.track("owner", self.body):
                        first_round(frozen, calculate)
                # An untracked calculation on another request cannot update
                # this desk, even with the exact same candle and participants.
                first_round(frozen, calculate)
                self.assertEqual(self.snapshot()["roles"], expected)
            finally:
                release.set()
            rows, finished = pending.result(timeout=10)
        self.assertEqual(started, set(ROLES))
        self.assertEqual({o["agent"] for o in rows if o["status"] == "ERROR"}, {"ATLAS", "NOVA"})
        self.assertEqual(finished["roles"], dict(dict.fromkeys(ROLES, "RETURNED"), ATLAS="ERROR", NOVA="ERROR"))
        self.assertIsNone(self.snapshot())

    def test_skipped_replay_and_exception_cleanup(self):
        frozen = frame(self.market)
        with self.activity.track("owner", dict(self.body, action="review")):
            first_round(frozen, calculate, tuple(ROLES))
            self.assertIsNone(self.snapshot())
        with self.assertRaisesRegex(RuntimeError, "dispatch failed"):
            with self.activity.track("owner", self.body):
                copied = copy_context()
                first_round(frozen, calculate, ["CHART"])
                self.assertIsNone(self.snapshot())
                with patch("agents.analysis_peer_frame.team.first_round", side_effect=RuntimeError("dispatch failed")):
                    first_round(frozen)
        self.assertIsNone(self.snapshot())
        copied.run(first_round, frozen, calculate)
        self.assertIsNone(self.snapshot())

    def test_failed_pool_submissions_are_not_left_waiting(self):
        frozen = frame(self.market)
        with self.activity.track("owner", self.body):
            with patch.object(ThreadPoolExecutor, "submit", side_effect=RuntimeError):
                results = first_round(frozen, calculate)
            self.assertEqual([row["status"] for row in results], ["ERROR"]*15)
            self.assertEqual(self.snapshot()["roles"], dict.fromkeys(ROLES, "ERROR"))
        self.assertIsNone(self.snapshot())

    def test_extended_isolated_opinions_are_unchanged_and_csv_revision_tracks(self):
        extended = frame(dict(self.market, sources=sample(self.market)))
        self.assertIn("trades", extended["inputs"])
        expected = first_round(extended, calculate)
        with self.activity.track("owner", self.body):
            self.assertEqual(first_round(extended), expected)
            self.assertEqual(self.snapshot()["roles"], dict.fromkeys(ROLES, "RETURNED"))
        self.assertIsNone(self.snapshot())
        historical = frame(dict(self.market, status="HISTORY"))
        with self.activity.track("owner", dict(self.body, source="CSV", action="revise")):
            self.assertEqual(first_round(historical, calculate), first_round(historical, calculate, tuple(ROLES)))
            self.assertEqual(self.snapshot(), dict(action="revise", source="CSV", close_ms=historical["close_ms"],
                                                   roles=dict.fromkeys(ROLES, "RETURNED")))
        self.assertIsNone(self.snapshot())
