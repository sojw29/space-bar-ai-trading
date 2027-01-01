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

from agents import analysis_team_dialogue as dialogue, analysis_team_session as session, analysis_team_store as journal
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

    def test_scheduled_origin_cannot_be_claimed_by_watch_or_work_requests(self):
        self.request(400, body=dict(self.body, scheduled=True))
        for action in ("research", "review", "revise"):
            body = dict(action=action, owner=self.owner, expected=0, request_id="a"*32,
                        source="BYBIT", close_ms=1700000100000, agent="ALL", scheduled=True)
            self.request(400, body=body)
        self.assertNotIn("activity", self.request(200))
        self.assertEqual(self.store.read(self.cookie, self.owner), [])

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
                for who, result, skipped in ((self.owner, self.request(200), "NOVA"),
                                             (owner, self.request(200, body=watch, cookie=cookie), "WHALE")):
                    self.assertEqual(result["version"], 1)
                    roles = result["activity"]["roles"]
                    expected = dict(action="review", source="BYBIT", close_ms=close, roles=roles)
                    self.assertEqual(worker.desk.activity.snapshot(who, 1), expected)
                    if who == owner:
                        self.assertIs(result["activity"]["scheduled"], True)
                        expected["scheduled"] = True
                    self.assertEqual(result["activity"], expected)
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

    def answer_round(self):
        data = report(candles())
        self.now = datetime.fromisoformat(data["asof"]).timestamp()
        desk = self.scheduler.desk
        body = dict(action="research", owner=self.owner, expected=0, request_id="a"*32,
                    source="BYBIT", close_ms=data["market"]["close_ms"], agent="ALL")
        with patch("agents.analysis_peer_frame.team.isolated", calculate):
            desk.handle(self.cookie, body, lambda: data)
        consult = dict(body, action="consult", agent="MEMORY", expected=1, request_id="b"*32,
                       question="회의 결과는?")
        ask = dict(action="brief", owner=self.owner, expected=1, request_id="c"*32, task="ASK",
                   round_seq=1, reply_seq=0, agent="MEMORY", question="저장된 근거를 알려줘")
        return desk, consult, ask

    def test_overlapping_replies_and_verify_do_not_compete_with_an_emergency_stop(self):
        desk, consult, ask = self.answer_round()
        verify = dict(ask, request_id="d"*32, task="VERIFY", agent="CHART")
        counter = dict(ask, request_id="e"*32, task="COUNTER", agent="CONTROL")
        original = self.store.read(self.cookie, self.owner)
        prior = self.request(200)
        offline = Mock(side_effect=AssertionError("no price request"))
        gates = {k: (Event(), Event()) for k in ("VERIFY", "CONSULT", "ASK", "COUNTER")}
        answer, replies = session._answer, dialogue.replies

        def wait(task):
            entered, release = gates[task]
            entered.set()
            if not release.wait(15):
                raise TimeoutError

        def verify_chart(obs):
            wait("VERIFY")
            return calculate(obs)

        def consult_memory(*args, **kwargs):
            wait("CONSULT")
            return answer(*args, **kwargs)

        def respond(original, agent, task, *args, **kwargs):
            if task != "VERIFY":
                wait(task)
            if task == "ASK":
                raise RuntimeError("private failure")
            return replies(original, agent, task, *args, **kwargs)

        with patch("agents.analysis_peer_frame.team.isolated", verify_chart), \
                patch.object(dialogue, "replies", respond), patch.object(session, "_answer", consult_memory), \
                ThreadPoolExecutor(4) as pool:
            verification = pool.submit(desk.handle, self.cookie, verify, offline)
            try:
                self.assertTrue(gates["VERIFY"][0].wait(5))
                first = self.request(200)
                self.assertNotIn("answering", first)
                self.assertEqual(first["activity"]["roles"]["CHART"], "RUNNING")
                self.assertEqual(first["activity"]["roles"]["MEMORY"], "UNASSIGNED")
                direct, failed, group = [pool.submit(desk.handle, self.cookie, job, offline)
                                         for job in (consult, ask, counter)]
                for started, _ in gates.values():
                    self.assertTrue(started.wait(5))
                expected = ["SHIELD", "DEVIL", "EXECUTOR", "AUDITOR", "MEMORY"]
                active = dict(first, answering=expected, answering_rounds=[dict(round_seq=1, roles=expected)])
                self.assertEqual(self.request(200), active)
                gates["ASK"][1].set()
                with self.assertRaisesRegex(RuntimeError, "private failure"):
                    failed.result(timeout=5)
                # The other MEMORY job still owns its own count.
                self.assertEqual(self.request(200), active)
                self.assertEqual(self.store.read(self.cookie, self.owner), original)
                stop = dict(action="risk_stop", owner=self.owner, expected=1, request_id="f"*32)
                self.assertTrue(desk.handle(self.cookie, stop, offline)["risk"]["halted"])
                self.assertEqual(self.request(200), dict(prior, version=2))
            finally:
                for _, release in gates.values():
                    release.set()
            for job in (verification, direct, group):
                with self.assertRaisesRegex(OverflowError, "TEAM_VERSION_CONFLICT"):
                    job.result(timeout=10)
        offline.assert_not_called()
        self.assertFalse(desk.activity._answers)
        saved = self.store.read(self.cookie, self.owner)
        self.assertEqual(saved[:-1], original)
        self.assertEqual(saved[-1]["kind"], "RISK_STOP")

    def test_same_close_answers_split_by_verified_publication_until_each_finishes(self):
        desk, consult, ask = self.answer_round()
        # Another publication on the same candle. CONSULT has no client
        # round selector; the server resolves it to the current round (#2).
        data = report(candles())
        publish = dict(action="research", owner=self.owner, expected=1, request_id="d"*32,
                       source="BYBIT", close_ms=consult["close_ms"], agent="ALL")
        with patch("agents.analysis_peer_frame.team.isolated", calculate):
            desk.handle(self.cookie, publish, lambda: data)
        original = self.store.read(self.cookie, self.owner)
        self.assertEqual(original[0]["data"]["close_ms"], original[1]["data"]["close_ms"])
        before = self.request(200)
        offline = Mock(side_effect=AssertionError("no price request"))

        def active(*seqs):
            return dict(before, answering=older_roles if 1 in seqs else ["CHART"],
                        answering_rounds=[dict(round_seq=seq, roles=older_roles if seq == 1 else ["CHART"])
                                          for seq in seqs])

        def hold(seq):
            def held(*args, **kwargs):
                entered[seq].set()
                if not release[seq].wait(10):
                    raise TimeoutError
                # End the assignment without committing a superseding version.
                raise RuntimeError("private failure")
            return held

        with patch.object(dialogue, "replies", hold(1)), patch.object(session, "_answer", hold(2)), \
                ThreadPoolExecutor(2) as pool:
            for first, last, agent in ((1, 2, "CHART"), (2, 1, "MARKET")):
                # CHART is a recipient on both rounds, including when
                # addressed as part of the previous round's market desk.
                jobs = {1: dict(ask, expected=2, agent=agent), 2: dict(consult, expected=2, agent="CHART")}
                older_roles = (["CHART"] if agent == "CHART" else
                               ["NOVA", "CHART", "WHALE", "PULSE", "FLOW", "HUNTER"])
                entered = {seq: Event() for seq in jobs}
                release = {seq: Event() for seq in jobs}
                requests = {}
                try:
                    for seq in (2, 1):  # Start in reverse journal order.
                        requests[seq] = pool.submit(desk.handle, self.cookie, jobs[seq], offline)
                        self.assertTrue(entered[seq].wait(5))
                    self.assertEqual(self.request(200), active(1, 2))
                    release[first].set()
                    with self.assertRaises(RuntimeError):
                        requests[first].result(timeout=5)
                    self.assertEqual(self.request(200), active(last))
                finally:
                    for gate in release.values():
                        gate.set()
                with self.assertRaises(RuntimeError):
                    requests[last].result(timeout=5)
                self.assertEqual(self.request(200), before)
                self.assertFalse(desk.activity._answers)
        self.assertEqual(self.store.read(self.cookie, self.owner), original)
        offline.assert_not_called()

    def test_answering_is_scoped_to_one_authenticated_session_and_owner(self):
        desk, consult, _ = self.answer_round()
        # Align both trial sessions after answer_round advanced the clock.
        _, active = self.accounts.handle(dict(action="login", code=self.code), "", None)
        self.cookie = active.split(";")[0]
        other, header = self.accounts.handle({"action": "create"}, "", None)
        cookie = header.split(";")[0]
        self.store.append(cookie, other["id"], expected=0, kind="MEETING_OPEN", request_id="1"*32, data={})
        first = self.request(200)
        entered, release = Event(), Event()
        answer = session._answer

        def held(*args, **kwargs):
            entered.set()
            if not release.wait(15):
                raise TimeoutError
            return answer(*args, **kwargs)

        with patch.object(session, "_answer", held), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(desk.handle, self.cookie, consult, None)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.request(200), dict(first, answering=["MEMORY"],
                                answering_rounds=[dict(round_seq=1, roles=["MEMORY"])]))
                self.request(403, cookie=cookie)
                other_watch = dict(self.body, owner=other["id"])
                self.assertEqual(self.request(200, cookie=cookie, body=other_watch), dict(first, owner=other["id"]))
                # Same owner, version, issue time and expiration, different login.
                _, renewed = self.accounts.handle(dict(action="login", code=self.code), "", None)
                self.request(403)
                self.cookie = renewed.split(";")[0]
                self.assertEqual(self.request(200), first)
            finally:
                release.set()
            with self.assertRaises(PermissionError):
                pending.result(timeout=10)
        self.assertFalse(desk.activity._answers)
        self.assertEqual(len(self.store.read(self.cookie, self.owner)), 1)

    def test_rotating_login_hides_manual_workers_but_does_not_free_their_slot(self):
        desk = self.scheduler.desk
        first, later = report(candles()), report(candles(56))
        login = dict(action="login", code=self.code)
        for version, action in enumerate(("research", "review", "revise", "verify")):
            data = first if version < 2 else later
            self.now = datetime.fromisoformat(data["asof"]).timestamp()
            _, header = self.accounts.handle(login, "", None)
            self.cookie = header.split(";")[0]
            body = dict(action=action, owner=self.owner, expected=version, request_id=str(version)*32)
            if action == "verify":
                # The active recording is now #3, the requested original is #1.
                body.update(action="brief", task="VERIFY", agent="CHART", round_seq=1,
                            reply_seq=0, question="첫 분석을 재계산해 줘")
            else:
                body.update(source="BYBIT", close_ms=data["market"]["close_ms"], agent="ALL")
            method = ("agents.analysis_team_session.calculate" if action == "review"
                      else "agents.analysis_peer_frame.team.isolated")
            entered, release = Event(), Event()

            def held(obs):
                entered.set()
                if not release.wait(10):
                    raise TimeoutError
                return calculate(obs)

            with patch(method, held), ThreadPoolExecutor(1) as pool:
                for rotate in (True, False):
                    entered.clear()
                    release.clear()
                    baseline = self.request(200)
                    pending = pool.submit(desk.handle, self.cookie, body, lambda: data)
                    try:
                        self.assertTrue(entered.wait(5))
                        active = self.request(200)["activity"]
                        self.assertEqual(active["action"], action)
                        self.assertIn("RUNNING", active["roles"].values())
                        if action == "verify":
                            self.assertEqual(active["round_seq"], 1)
                        if rotate:
                            # Keep owner, version and expiry unchanged across rotation.
                            _, renewed = self.accounts.handle(login, "", None)
                            self.request(403)
                            self.cookie = renewed.split(";")[0]
                            self.assertEqual(self.request(200), baseline)
                            with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                                desk.handle(self.cookie, dict(body, request_id="e"*32), lambda: data)
                            self.assertEqual(self.request(200), baseline)
                    finally:
                        release.set()
                    if rotate:
                        with self.assertRaises(PermissionError):
                            pending.result(timeout=10)
                        self.assertEqual(self.request(200), baseline)
                    else:
                        self.assertEqual(pending.result(timeout=10)["version"], version+1)
                        self.assertNotIn("activity", self.request(200))
        self.assertEqual([e["kind"] for e in self.store.read(self.cookie, self.owner)],
                         ["RESEARCH", "REVIEW", "REVISE", "BRIEF"])

    def test_answering_starts_after_validation_and_ends_before_commit_and_retry(self):
        desk, consult, ask = self.answer_round()
        before = self.request(200)
        first = dict(ask, agent="ORG", task="GAPS")
        second = dict(ask, expected=2, request_id="d"*32, agent="CONTROL", task="CONDITIONS")
        replies, append = dialogue.replies, self.store.append

        def respond(original, agent, *args, **kwargs):
            names = list(ROLES) if agent == "ORG" else ["SHIELD", "DEVIL", "EXECUTOR", "AUDITOR"]
            head = self.request(200)
            self.assertEqual(head, dict(before, version=1 if agent == "ORG" else 2, answering=names,
                                        answering_rounds=[dict(round_seq=1, roles=names)]))
            head["answering"].clear()
            head["answering_rounds"][0]["roles"].clear()
            again = self.request(200)
            self.assertEqual(again["answering"], names)
            self.assertEqual(again["answering_rounds"], [dict(round_seq=1, roles=names)])
            return replies(original, agent, *args, **kwargs)

        def commit(*args, **kwargs):
            self.assertTrue({"answering", "answering_rounds"}.isdisjoint(self.request(200)))
            return append(*args, **kwargs)

        with patch.object(dialogue, "replies", respond), patch.object(self.store, "append", commit):
            for body in (first, second):
                result = desk.handle(self.cookie, body, None)
                self.assertTrue({"answering", "answering_rounds"}.isdisjoint(result))
                self.assertTrue({"answering", "answering_rounds"}.isdisjoint(self.request(200)))
        with patch.object(desk.activity, "answering", side_effect=AssertionError("not a new answer job")):
            self.assertEqual(desk.handle(self.cookie, first, None)["version"], 3)
            with self.assertRaises(OverflowError):
                desk.handle(self.cookie, consult, None)
            for invalid in (dict(ask, round_seq=2), dict(ask, round_seq=True), dict(consult, round_seq=1),
                            dict(ask, reply_seq=2), dict(ask, agent="UNKNOWN"),
                            dict(ask, question=self.owner), dict(consult, close_ms=consult["close_ms"]+1)):
                with self.assertRaises(ValueError):
                    desk.handle(self.cookie, dict(invalid, expected=3, request_id="e"*32), None)
            pause = dict(consult, expected=3, request_id="f"*32, agent="ALL", action="pause")
            del pause["question"]
            desk.handle(self.cookie, pause, None)
            for request in (consult, ask):
                with self.assertRaisesRegex(ValueError, "RESEARCH_PAUSED"):
                    desk.handle(self.cookie, dict(request, expected=4, request_id="0"*32), None)
        fields = {"answering", "answering_rounds"}
        self.assertTrue(fields.isdisjoint(self.request(200)))
        self.assertTrue(all(fields.isdisjoint(e["data"]) for e in self.store.read(self.cookie, self.owner)))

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

    def test_scheduled_tracking_requires_a_live_research_batch(self):
        # The scheduler starts research only. Its review is a transition of
        # the same unpublished job, not a second scheduling request.
        for action, source, scheduled in (("research", "CSV", True), ("revise", "BYBIT", True),
                                          ("review", "BYBIT", True), ("research", "BYBIT", 1)):
            with self.subTest(action=action, source=source, scheduled=scheduled):
                with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                    self.activity.track("owner", dict(self.body, action=action, source=source), scheduled=scheduled)
        self.assertIsNone(self.snapshot())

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
