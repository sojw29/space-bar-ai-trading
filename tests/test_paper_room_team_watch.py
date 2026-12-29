"""Authenticated version hints using a temporary ledger and in-memory HTTP bytes."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from agents import analysis_team_store as journal
from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL
from agents.analysis_app import handler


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
