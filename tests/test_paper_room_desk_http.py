"""Loopback HTTP integration for the private desk. No external data providers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, redirect_stderr
from datetime import datetime, timezone
from http.client import HTTPConnection
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts, SESSION_TTL
from agents import analysis_audit as audit
from agents import analysis_committee_archive as committees
from agents import analysis_desk_store as desk
from agents import analysis_trade_review as trades
from agents.analysis_app import SAFETY, WorkspaceServer, handler, market_view
from agents.analysis_desk_evidence import NAMES
from agents.analysis_schedule_timing import DEFAULTS
from agents.analysis_team import first_round, calculate
if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


class DeskHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.market = market_view(candles(200))
        self.now = self.market["close_ms"] / 1000 + 2
        self.accounts = Accounts(Path(temp.name), "https://preview.example", clock=lambda: self.now)
        self.status = "HISTORY"
        self.source = "CSV"
        self.access = StringIO()
        self.enterContext(redirect_stderr(self.access))
        self.address = self.enterContext(self.server(self.accounts))
        data, headers = self.request(200, {"action": "create"}, path="/api/sandbox")
        self.cookie = headers["Set-Cookie"].split(";")[0]
        self.owner = data["id"]
        self.code = data["code"]
        self.ask = dict(action="ask", owner=self.owner, expected=0, request_id="a"*32,
                        agent="ATLAS", source="CSV", close_ms=self.market["close_ms"],
                        question="나만의 질문 721104, 추세 판단 근거는?")

    def report(self):
        return dict(**SAFETY, symbol="BTCUSDT", market=self.market, status=self.status,
                    source=self.source, asof=datetime.fromtimestamp(self.now, timezone.utc).isoformat(),
                    observations={}, trials_path="/api/trials/fixture")

    @contextmanager
    def server(self, accounts):
        with WorkspaceServer(("127.0.0.1", 0), handler(self, accounts)) as server:
            self.scheduler = server.RequestHandlerClass.scheduler
            # A real HH:MM:SS can contain the private "06:15" setting in
            # either pair of fields. Keep every route and message under test.
            self.enterContext(patch.object(server.RequestHandlerClass, "log_date_time_string",
                                           return_value="01/Jan/2027 00:00:00"))
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            worker.start()
            try:
                yield server.server_address
            finally:
                server.shutdown()
                worker.join(3)

    def request(self, status, payload=None, *, method="POST", path="/api/desk",
                headers=None, extra=(), address=None):
        body = payload if type(payload) is bytes else json.dumps(payload, ensure_ascii=False).encode()
        fields = {"Origin": self.accounts.origin, "Content-Type": "application/json",
                  "Content-Length": str(len(body)), "Sec-Fetch-Site": "same-origin"}
        if method != "POST":
            fields = {}
            body = None
        if hasattr(self, "cookie"):
            fields["Cookie"] = self.cookie
        fields.update(headers or {})
        with closing(HTTPConnection(*(address or self.address), timeout=5)) as client:
            client.putrequest(method, path)
            for key, value in (*fields.items(), *extra):
                if value is not None:
                    client.putheader(key, value)
            client.endheaders(body)
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, raw[:100])
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("Cross-Origin-Resource-Policy"), "same-origin")
            self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            if path != "/api/sandbox":
                self.assertIsNone(response.getheader("Set-Cookie"))
            if path == "/api/desk":
                self.assertIsNone(response.getheader("Content-Encoding"))
            if status not in (200, 400) and not (status == 409 and raw in (
                    b'{"reason":"SCHEDULE_CONFLICT"}', b'{"reason":"RESEARCH_BUSY"}')):
                self.assertEqual(raw, b"")
            return json.loads(raw) if raw else None, response.headers

    def test_only_same_origin_dashboard_get_can_signal_optional_public_read(self):
        before = self.request(200, dict(action="view"))[0]
        base = self.report()
        marker = {"X-Research-Page": "dashboard"}
        other = {"Origin": "https://invalid.example"}

        def poll(method="GET", headers=None, extra=(), address=None):
            result, _ = self.request(200, method=method, path="/api/analysis",
                                     headers={"Cookie": None, **(headers or {})}, extra=extra, address=address)
            if method == "HEAD":
                self.assertIsNone(result)
            else:
                self.assertTrue(result["paper_only"])
                self.assertFalse(result["orders_enabled"])
                self.assertTrue({"sources", "owner", "peers"}.isdisjoint(result))
            return result

        def report(*, dashboard=False):
            return dict(base, sources={"trades": {}}, source_refresh_ms=3000) if dashboard else base

        with patch.object(self, "report", side_effect=report):
            self.assertNotIn("source_refresh_ms", poll(headers=marker))
            with patch.object(self, "sources", object(), create=True):
                with self.server(None) as public:
                    self.assertNotIn("source_refresh_ms", poll(headers=marker, address=public))
                for headers in ({}, {"X-Research-Page": "other"}, {**marker, **other},
                                {**marker, "Sec-Fetch-Site": "cross-site"}):
                    self.assertNotIn("source_refresh_ms", poll(headers=headers))
                self.assertNotIn("source_refresh_ms", poll(headers=marker, extra=marker.items()))
                poll("HEAD", marker)
                self.report.assert_called_with()
                self.assertEqual(poll(headers=marker)["source_refresh_ms"], 3000)
                self.assertEqual(poll(headers=dict(marker, Origin=self.accounts.origin,
                                                  **{"Sec-Fetch-Site": "same-origin"}))["source_refresh_ms"], 3000)
        self.assertEqual(self.request(200, dict(action="view"))[0], before)

    def test_archive_is_an_owner_scoped_read_with_no_scheduler_or_private_inputs(self):
        self.request(200, self.ask)
        before = self.request(200, dict(action="view"))[0]
        body = dict(action="archive", owner=self.owner, expected=1)
        token = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        for headers in ({"Cookie": None}, {"Cookie": token}, {"Origin": "https://invalid.example"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Cookie": token + "; " + self.cookie}):
            self.request(403, body, headers=headers)
        self.request(403, body, extra=[("Cookie", token)])
        self.request(403, dict(body, owner="another"))
        self.request(409, dict(body, expected=0))
        for more in (dict(request_id="a"*32), dict(expected=True), dict(expected=-1),
                     dict(items=[]), dict(question="조회"), dict(now=1)):
            self.request(400, dict(body, **more))
        with patch.object(self, "report", side_effect=AssertionError):
            result = self.request(200, body)[0]
        self.assertEqual(result, dict(owner=self.owner, version=1, paper_only=True, orders_enabled=False,
                                      archive=dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=int(self.now * 1000),
                                                   total=0, items=[])))
        self.assertEqual(self.request(200, dict(action="view"))[0], before)
        self.assertNotIn(self.owner, self.access.getvalue())
        with patch.object(committees, "archive", side_effect=ValueError("AUDIT_MISMATCH")):
            self.assertEqual(self.request(400, body)[0], {"reason": "AUDIT_MISMATCH"})
        self.assertEqual(self.request(200, body)[0], result)
        with closing(sqlite3.connect(self.accounts.path)) as db, db:
            db.execute("UPDATE team_events SET data='{}'")
        self.request(503, body)

    def test_archive_coverage_does_not_expand_other_exports_or_leak_after_revocation(self):
        self._recall_target()
        request = dict(action="archive", owner=self.owner, expected=1)
        body = dict(request, coverage=True)
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        for fields in ({"Cookie": None}, {"Cookie": other}, {"Origin": "https://invalid.example"},
                       {"Sec-Fetch-Site": "cross-site"}):
            self.request(403, body, headers=fields)
        self.request(409, dict(body, expected=0))
        self.request(400, dict(body, coverage=1))
        self.request(400, dict(body, action="library"))
        self.request(400, dict(body, request_id="f"*32))
        with patch.object(self, "report", side_effect=AssertionError), \
                patch.object(self.scheduler, "view", side_effect=AssertionError):
            baseline = self.request(200, request)[0]
            self.assertNotIn("coverage", baseline)
            self.assertEqual(self.request(200, body)[0], dict(baseline, coverage=[
                dict(seq=1, round_seq=1, review_seq=None, finish_seq=None, state="ACTIVE",
                     round_audit_seq=None, review_audit_seq=None)]))
        with patch.object(committees, "archive_with_coverage", side_effect=ValueError("AUDIT_MISMATCH")):
            self.assertEqual(self.request(400, body)[0], {"reason": "AUDIT_MISMATCH"})
        original = committees.archive_with_coverage

        def expire(events, stamp):
            self.now += SESSION_TTL
            return original(events, stamp)

        with patch.object(committees, "archive_with_coverage", side_effect=expire):
            self.request(403, body)

    def test_trade_review_uses_same_owner_and_snapshot_checks_without_disclosing_inputs(self):
        self.check_report_access("trade_review", "review", "TRADE_REVIEW_INVALID")

    def test_order_review_cannot_request_another_owner_or_supply_fills(self):
        self.check_report_access("order_review", "order_review", "ORDER_REVIEW_INVALID")

    def test_call_history_is_optional_owned_read_only_and_rechecked_after_projection(self):
        self.status, self.source = "CURRENT", "BYBIT"
        opened, _ = self.request(200, dict(action="convene", owner=self.owner, expected=0, agent="ALL",
                                          request_id="a"*32, source="BYBIT", close_ms=self.market["close_ms"]))
        request = dict(action="audit_history", owner=self.owner, expected=1)
        body = dict(request, calls=True)
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        for fields in ({"Cookie": None}, {"Cookie": other}, {"Origin": "https://invalid.example"},
                       {"Sec-Fetch-Site": "cross-site"}):
            self.request(403, body, headers=fields)
        self.request(409, dict(body, expected=0))
        self.request(400, dict(body, calls=1))
        self.request(400, dict(body, action="archive"))
        self.request(400, dict(body, request_id="b"*32))
        with patch.object(self, "report", side_effect=AssertionError):
            baseline = self.request(200, request)[0]
            self.assertNotIn("calls", baseline)
            event = opened["events"][0]
            self.assertEqual(self.request(200, body)[0], dict(baseline, calls=[
                dict(seq=1, created_ms=event["created_ms"], source="BYBIT", close_ms=self.market["close_ms"],
                     state="OPEN", initial=event["data"]["rows"]["COMMANDER"]["decision"],
                     submit_seq=None, runs=0, questions=0)]))
        original = desk.meeting_coverage

        def expire(events, stamp):
            self.now += SESSION_TTL
            return original(events, stamp)

        with patch.object(desk, "meeting_coverage", side_effect=expire):
            self.request(403, body)

    def test_audit_history_is_a_read_only_owner_snapshot_without_raw_questions(self):
        self.check_report_access("audit_history", "audit_history", "AUDIT_MISMATCH", audit)

    def test_library_requires_a_current_owner_and_rechecks_revocation(self):
        self.check_report_access("library", "library", "AUDIT_MISMATCH", committees)

    def test_library_uses_one_read_only_snapshot_and_no_live_report(self):
        self._recall_target()
        for i, action in enumerate(("review", "finish"), 1):
            self.request(200, dict(action=action, owner=self.owner, expected=i, agent="ALL", source=self.source,
                                   close_ms=self.market["close_ms"], request_id=f"{i:032x}"))
        self._current(candles(207))
        self.request(200, dict(action="audit", owner=self.owner, expected=3, request_id="c"*32))
        before, _ = self.request(200, dict(action="view"))
        body = dict(action="library", owner=self.owner, expected=4)
        with patch.object(self, "report", side_effect=AssertionError), \
                patch.object(self.scheduler, "view", side_effect=AssertionError):
            for more in (dict(details=[]), dict(archive={}), dict(now=1), dict(round_seq=1), dict(asof_ms=1)):
                self.request(400, dict(body, **more))
            doc = self.request(200, body)[0]["library"]
            self.assertEqual(doc["archive"], self.request(200, dict(body, action="archive"))[0]["archive"])
            item, = doc["details"]
            self.assertEqual((item["seq"], item["opening"], item["closing"]),
                             (2, candles(207)[-6]["open"], candles(207)[-1]["close"]))
            self.assertEqual({row["agent"]: row["direction"] for row in item["opinions"]},
                             before["team"]["review"]["votes"])
            self.assertEqual(self.request(200, body)[0]["library"], doc)
        self.assertEqual(self.request(200, dict(action="view"))[0], before)
        public = self.request(200, method="GET", path="/api/analysis", headers={"Cookie": None})[0]
        self.assertNotIn("library", public)
        for secret in (self.owner, self.cookie, self.code, "request_id", "opinion_id", "frame_id", "digest"):
            self.assertNotIn(secret, json.dumps(doc))
        with closing(sqlite3.connect(self.accounts.path)) as db, db:
            db.execute("UPDATE team_events SET data='{}' WHERE seq=1")
        self.request(503, body)

    def test_outcomes_share_owner_authentication_and_never_export_private_questions(self):
        self.check_report_access("outcomes", "outcomes", "OUTCOME_INVALID")

    def test_outcomes_module_is_static_and_needs_no_private_data(self):
        with patch.object(self, "report", side_effect=AssertionError):
            _, headers = self.request(200, method="HEAD", path="/outcomes.js", headers={"Cookie": None})
        self.assertEqual(headers.get_content_type(), "text/javascript")
        self.assertGreater(int(headers["Content-Length"]), 0)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_outcomes_replay_requires_an_explicit_read_after_assist_and_no_public_market(self):
        self._submissions(200)
        before, _ = self.request(200, dict(action="view"))
        request = dict(action="outcomes", owner=self.owner, expected=2)
        with patch.object(self, "report", side_effect=AssertionError), \
                patch.object(self.scheduler, "view", side_effect=AssertionError):
            with patch.object(trades, "outcomes", side_effect=AssertionError) as renderer:
                for text, seq in (("7인 제출 결과 비교", None), ("7인 제출 #2 체결 결과 보여줘", 2)):
                    answer, _ = self.request(200, dict(request, action="assist", question=text))
                    self.assertEqual(answer["suggestion"], dict(view="OUTCOMES", seq=seq))
                    self.assertNotIn("outcomes", answer)
                for fields in (dict(seq=2), dict(asof_ms=1), dict(now=1), dict(round_seq=1),
                               dict(audit={}), dict(orders=[]), dict(settlements=[]), dict(source="BYBIT")):
                    self.request(400, dict(request, **fields))
                renderer.assert_not_called()
            result, _ = self.request(200, request)
            doc = result["outcomes"]
            self.assertEqual(result, dict(outcomes=doc, owner=self.owner, version=2,
                                          paper_only=True, orders_enabled=False))
            self.assertEqual(doc["asof_ms"], int(self.now * 1000))
            self.assertEqual(doc["audit"], before["audit"])
            self.assertEqual([(row["seq"], row["state"]) for row in doc["items"]], [(2, "NO_ORDER")])
            self.assertEqual((doc["orders"], doc["settlements"]), ([], []))
            self.assertEqual(self.request(200, request)[0], result)
            for secret in (self.owner, self.cookie, "audit_bars", "request_id", "digest", "evidence_id"):
                self.assertNotIn(secret, json.dumps(doc))
        self.assertEqual(self.request(200, dict(action="view"))[0], before)
        public, _ = self.request(200, method="GET", path="/api/analysis", headers={"Cookie": None})
        self.assertNotIn("outcomes", public)
        with closing(sqlite3.connect(self.accounts.path)) as db, db:
            db.execute("UPDATE team_events SET data='{}' WHERE seq=2")
        self.request(503, request)

    def _recall_target(self):
        self._current(candles(200))
        with patch("agents.analysis_team_session.first_round", lambda f: first_round(f, calculate)):
            self.request(200, dict(action="research", owner=self.owner, expected=0, agent="ALL",
                                   source=self.source, close_ms=self.market["close_ms"], request_id="b"*32))
        return dict(action="recall", expected=1, owner=self.owner, round_seq=1)

    def test_recall_requires_exact_owner_and_round_without_market_or_schedule_access(self):
        self.check_recall_access("recall")

    def test_recall_library_shares_the_read_only_session_and_round_guards(self):
        self.check_recall_access("recall_library")

    def check_recall_access(self, action):
        body = dict(self._recall_target(), action=action)
        before, _ = self.request(200, dict(action="view"))
        other, token = self.accounts.handle({"action": "create"}, "", None)
        headers = {"Cookie": token.split(";")[0]}
        with patch.object(committees, action, side_effect=AssertionError) as render:
            for fields in (headers, {"Cookie": None}, {"Origin": "https://other.example"},
                           {"Sec-Fetch-Site": "cross-site"}):
                self.request(403, body, headers=fields)
            self.request(403, dict(body, owner=other["id"]))
            self.request(403, body, extra=[("Cookie", headers["Cookie"])])
            self.request(409, dict(body, expected=0))
            self.request(400, {k: v for k, v in body.items() if k != "round_seq"})
            for seq in (None, True, False, -1, 0, 1.0, "1", [], {}, 2**53):
                self.request(400, dict(body, round_seq=seq))
            for more in (dict(expected=True), dict(expected=-1), dict(request_id="a"*32),
                         dict(close_ms=self.market["close_ms"]), dict(asof_ms=1), dict(cutoff_ms=1),
                         dict(memory=[]), dict(now=1), dict(question="조회"), dict(details=[]),
                         dict(agent="CHART"), dict(review_seq=1), dict(assessment={})):
                self.request(400, dict(body, **more))
            render.assert_not_called()
        with patch.object(self, "report", side_effect=AssertionError), \
                patch.object(self.scheduler, "view", side_effect=AssertionError):
            result, _ = self.request(200, body)
            row = self.request(200, dict(body, action="recall"))[0]["recall"]
            expected = row if action == "recall" else dict(recall=row, details=[])
            self.assertEqual(result, dict(owner=self.owner, version=1, paper_only=True,
                                          orders_enabled=False, **{action: expected}))
            self.assertEqual(row["format"], "SPACE_BAR_RECALL_V1")
            self.assertEqual(row["asof_ms"], int(self.now*1000))
            self.assertEqual(row["round_seq"], 1)
            self.assertEqual(row["cutoff_ms"], self.market["close_ms"])
            self.assertEqual(self.request(400, dict(body, round_seq=2))[0], {"reason": "RECALL_UNAVAILABLE"})
            with patch.object(committees, action, side_effect=ValueError("AUDIT_MISMATCH")):
                self.assertEqual(self.request(400, body)[0], {"reason": "AUDIT_MISMATCH"})
            self.assertEqual(self.request(200, body)[0], result)
        self.assertEqual(self.request(200, dict(action="view"))[0], before)

    def test_recall_rechecks_session_even_for_unavailable_rounds(self):
        self.check_recall_expiry("recall")

    def test_recall_library_rechecks_session_even_for_unavailable_rounds(self):
        self.check_recall_expiry("recall_library")

    def check_recall_expiry(self, action):
        body = dict(self._recall_target(), action=action)
        original, start = getattr(committees, action), self.now

        def expire(events, stamp, seq):
            self.now = start + SESSION_TTL
            return original(events, stamp, seq)

        with patch.object(committees, action, side_effect=expire) as render:
            for seq in (1, 2):
                self.now = start
                self.request(403, dict(body, round_seq=seq))
            self.request(403, body)
            self.assertEqual(render.call_count, 2)

    def check_report_access(self, action, renderer, error, module=trades):
        self.request(200, self.ask)
        body = dict(action=action, owner=self.owner, expected=1)
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        for headers in ({"Cookie": None}, {"Cookie": other}, {"Origin": "https://invalid.example"}):
            self.request(403, body, headers=headers)
        for more in (dict(request_id="b"*32), dict(expected=True), dict(items=[]), dict(submission=1),
                     dict(history=[]), dict(remaining=0), dict(grade="SCORED")):
            self.request(400, dict(body, **more))
        self.request(409, dict(body, expected=0))
        with patch.object(self, "report", side_effect=AssertionError):
            result = self.request(200, body)[0]
        now = int(self.now*1000)
        if module is audit:
            empty = dict(asof_ms=now, audit=audit.summary([], now))
        elif action == "library":
            empty = dict(format="SPACE_BAR_LIBRARY_V1", source="BYBIT", symbol="BTCUSDT", interval_ms=300000,
                         paper_only=True, orders_enabled=False, used_for_book=False,
                         archive=committees.archive([], now), details=[])
        elif action == "outcomes":
            empty = dict(format="SPACE_BAR_OUTCOMES_V1", asof_ms=now, audit=audit.summary([], now),
                         items=[], orders=[], settlements=[])
        else:
            empty = dict(symbol="BTCUSDT", source="BYBIT", asof_ms=now, items=[])
        self.assertEqual(result, {"owner": self.owner, "version": 1, "paper_only": True, "orders_enabled": False,
                                  action: empty})
        with patch.object(module, renderer, side_effect=ValueError(error)):
            self.assertEqual(self.request(400, body)[0], {"reason": error})
        self.assertEqual(self.request(200, body)[0], result)

        original = getattr(module, renderer)

        def revoke(events, stamp):
            self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
            return original(events, stamp)

        with patch.object(module, renderer, side_effect=revoke):
            self.request(403, body)

    def test_archive_rechecks_revocation_and_clock_after_processing(self):
        body = dict(action="archive", owner=self.owner, expected=0)
        original, now = committees.archive, self.now

        def move_clock(events, stamp):
            self.now = now + delta
            return original(events, stamp)

        for delta, status in ((-1, 503), (SESSION_TTL, 403)):
            self.now = now
            with patch.object(committees, "archive", side_effect=move_clock):
                self.request(status, body)
        self.now = now

        def logout(events, stamp):
            self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
            return original(events, stamp)

        with patch.object(committees, "archive", side_effect=logout):
            self.request(403, body)
        self.request(403, body)

    def test_archive_does_not_block_protective_stop_or_return_an_outdated_record(self):
        self.check_concurrent_stop("archive", committees)

    def test_library_cannot_block_emergency_stop_or_keep_stale_results(self):
        self.check_concurrent_stop("library", committees)

    def test_order_review_yields_to_protective_stop_and_discards_stale_snapshot(self):
        self.check_concurrent_stop("order_review", trades)

    def test_complete_audit_history_cannot_delay_stop_or_leak_old_results(self):
        self.check_concurrent_stop("audit_history", audit)

    def test_submission_evidence_discards_stale_read_during_protective_stop(self):
        self._submissions(200)
        self._current(candles(207))
        self.request(200, dict(action="audit", owner=self.owner, expected=2, request_id="c"*32))
        self.check_concurrent_stop("submission_evidence", audit,
                                   dict(action="submission_evidence", owner=self.owner, expected=3, submission_seq=2))

    def test_recall_shares_export_budget_and_discards_results_after_emergency_stop(self):
        self.check_concurrent_stop("recall", committees, self._recall_target())

    def test_recall_library_does_not_block_a_stop_and_rejects_an_obsolete_result(self):
        self.check_concurrent_stop("recall_library", committees, dict(self._recall_target(), action="recall_library"))

    def test_outcomes_cannot_block_protective_stop_or_return_a_stale_result(self):
        self.check_concurrent_stop("outcomes", trades)

    def check_concurrent_stop(self, action, module, body=None):
        body = body or dict(action=action, owner=self.owner, expected=0)
        fields = dict(owner=self.owner, expected=body["expected"])
        original, started, release = getattr(module, action), Event(), Event()

        def replay(events, stamp, *args):
            started.set()
            release.wait(4)
            return original(events, stamp, *args)

        with patch.object(module, action, side_effect=replay), ThreadPoolExecutor(1) as pool:
            saving = pool.submit(self.request, 409, body)
            try:
                self.assertTrue(started.wait(2))
                for task in ("order_review", "trade_review", "archive", "audit_history", "audit_check", "outcomes", "library"):
                    self.assertEqual(self.request(409, dict(fields, action=task))[0], {"reason": "RESEARCH_BUSY"})
                for task in ("recall", "recall_library"):
                    recall = dict(fields, action=task, round_seq=1)
                    self.assertEqual(self.request(409, recall)[0], {"reason": "RESEARCH_BUSY"})
                stopped, _ = self.request(200, dict(fields, action="risk_stop", request_id="d"*32))
                self.assertTrue(stopped["risk"]["halted"])
                self.assertFalse(saving.done())
            finally:
                release.set()
            self.assertIsNone(saving.result()[0])
        refreshed = self.request(200, dict(body, expected=body["expected"] + 1))[0]
        self.assertEqual(refreshed["version"], body["expected"] + 1)
        self.assertEqual(self.request(200, dict(action="view"))[0], stopped)

    def test_schedule_requires_session_owner_origin_live_worker_and_revision(self):
        config = dict(DEFAULTS, morning="06:15")
        body = dict(action="schedule", owner=self.owner, enabled=True, expected=0, config=config)
        data, _ = self.request(400, body)
        self.assertEqual(data, dict(reason="SCHEDULE_OFFLINE"))
        self.public = True
        self.status, self.source = "CURRENT", "BYBIT"
        other = self.accounts.handle(dict(action="create"), "", None)[1].split(";")[0]
        with patch("agents.analysis_schedule.POLL_SECONDS", 3600), self.scheduler.running():
            for headers in ({"Cookie": other}, {"Origin": "https://example.net"},
                            {"Sec-Fetch-Site": "cross-site"}, {"Cookie": None}):
                self.request(403, body, headers=headers)
            self.request(403, body, extra=[("Cookie", other)])
            for more in (dict(action="paper_buy"), dict(request_id="c"*32), dict(expected=False),
                         dict(enabled=1), dict(config=dict(config, owner=self.owner)),
                         dict(config=dict(config, movement_bps=3)), dict(config=dict(config, morning="05:31"))):
                self.request(400, dict(body, **more))
            active, _ = self.request(200, body)
            self.assertEqual(active["version"], 0)
            self.assertEqual(active["schedule"]["status"], "ACTIVE")
            self.assertEqual(self.request(409, body)[0], {"reason": "SCHEDULE_CONFLICT"})
            self.assertEqual(self.request(200, dict(action="view"), headers={"Cookie": other})[0]
                             ["schedule"]["status"], "OFF")
            self.assertNotIn("schedule", self.request(200, path="/api/analysis", method="GET")[0])
            self.now = active["schedule"]["next_ms"]/1000
            self.scheduler.tick()
            stored = self.request(200, dict(action="view"))[0]
            self.assertEqual(stored["schedule"]["history"][0]["state"], "SKIPPED")
            self.assertEqual(stored["version"], 0)
            paused = self.request(200, dict(body, expected=1, enabled=False))[0]
            self.assertEqual(paused["schedule"]["status"], "PAUSED")
            self.assertIsNone(paused["schedule"]["next_ms"])
            self.assertNotIn(self.owner, self.access.getvalue())
            self.assertNotIn("06:15", self.access.getvalue())

    def test_authenticated_roundtrip_cannot_leak_to_get_or_other_account(self):
        data, _ = self.request(200, self.ask, headers={"Accept-Encoding": "gzip, br"})
        self.assertEqual(data["owner"], self.owner)
        self.assertEqual(data["events"][0]["data"]["question"], self.ask["question"])
        self.assertEqual(self.request(200, {"action": "view"})[0], data)
        self.assertEqual(self.request(200, self.ask)[0], data)
        self.request(404, method="GET")
        self.request(404, method="HEAD")
        self.request(404, method="GET", path="/api/desk?" + self.ask["request_id"])
        analysis, _ = self.request(200, method="GET", path="/api/analysis")
        self.assertEqual(set(analysis["desk"]["rows"]), set(NAMES))
        self.assertEqual(analysis["desk"]["status"], "READY")
        anonymous, _ = self.request(200, method="GET", path="/api/analysis", headers={"Cookie": None})
        self.assertEqual(analysis, anonymous)
        other, token = self.accounts.handle({"action": "create"}, "", None)
        headers = {"Cookie": token.split(";")[0]}
        self.request(403, self.ask, headers=headers)
        view, _ = self.request(200, {"action": "view"}, headers=headers)
        self.assertEqual(view["owner"], other["id"])
        self.assertEqual(view["events"], [])
        for secret in (self.cookie, self.owner, self.ask["question"], self.ask["request_id"],
                       data["events"][0]["digest"], str(self.accounts.path)):
            self.assertNotIn(secret, json.dumps([analysis, view], ensure_ascii=False))
            self.assertNotIn(secret, self.access.getvalue())

    def test_audit_enforces_origin_ownership_cutoff_and_server_only_prices(self):
        self.status, self.source = "CURRENT", "BYBIT"
        for i, action in enumerate(("convene", "submit")):
            result, _ = self.request(200, dict(action=action, owner=self.owner, expected=i, agent="ALL",
                                               request_id=f"{i:032x}", source="BYBIT", close_ms=self.market["close_ms"]))
        self.assertEqual(result["audit"]["pending"], 1)
        self.assertNotIn("audit_bars", json.dumps(result))
        body = dict(action="audit", owner=self.owner, expected=2, request_id="c"*32)
        other, cookie = self.accounts.handle({"action": "create"}, "", None)
        headers = {"Cookie": cookie.split(";")[0]}
        for change in (headers, {"Cookie": None}, {"Origin": "https://other.example"}):
            self.request(403, body, headers=change)
        for field in ("agent", "source", "close_ms", "records", "bars", "hit", "used_for_book"):
            self.request(400, dict(body, **{field: True}))
        check = dict(action="audit_check", owner=self.owner, expected=2)
        for change in (headers, {"Cookie": None}, {"Origin": "https://other.example"}):
            self.request(403, check, headers=change)
        for field in ("request_id", "seq", "items", "source", "close_ms", "bars", "state", "save_blocked"):
            self.request(400, dict(check, **{field: 1}))
        self.request(409, dict(check, expected=1))
        self.assertEqual(self.request(200, check)[0]["audit_check"]["items"], [])
        self.assertEqual(self.request(400, body)[0], dict(reason="AUDIT_NOT_DUE"))
        self.market = market_view(candles(207)[-200:])
        self.now = self.market["close_ms"]/1000 + 2
        self.status = "DELAYED"
        self.assertEqual(self.request(400, body)[0], dict(reason="AUDIT_STALE"))
        self.assertEqual(self.request(400, check)[0], dict(reason="AUDIT_STALE"))
        self.status = "CURRENT"
        with patch("agents.analysis_team_store.MAX_EVENTS", 2):
            limited = self.request(200, check)[0]
            self.assertEqual(limited, dict(owner=self.owner, version=2, paper_only=True, orders_enabled=False,
                             audit_check=dict(asof_ms=int(self.now*1000), close_ms=self.market["close_ms"],
                                              items=[dict(seq=2, state="DIRECT")], save_blocked="TEAM_CAPACITY")))
            self.request(403, check, headers=headers)
        self.assertEqual(self.request(200, check)[0], dict(owner=self.owner, version=2, paper_only=True,
                         orders_enabled=False, audit_check=dict(asof_ms=int(self.now*1000),
                         close_ms=self.market["close_ms"], items=[dict(seq=2, state="DIRECT")])))
        saved, _ = self.request(200, body)
        self.assertEqual((saved["version"], saved["audit"]["scored"]), (3, 1))
        inquiry = dict(action="audit_history", owner=self.owner, expected=3)
        with patch.object(self, "report", side_effect=AssertionError):
            doc, _ = self.request(200, inquiry)
        self.assertEqual(doc["audit_history"], dict(asof_ms=int(self.now * 1000), audit=saved["audit"]))
        self.assertNotIn("audit_bars", json.dumps(doc))
        self.request(403, inquiry, headers=headers)
        self.assertEqual(self.request(200, body)[0], saved)
        self.request(409, dict(body, request_id="d"*32))
        anonymous, _ = self.request(200, method="GET", path="/api/analysis", headers={"Cookie": None})
        self.assertNotIn("audit", anonymous)
        self.assertNotIn(self.owner, json.dumps(anonymous))
        separate, _ = self.request(200, dict(action="view"), headers=headers)
        self.assertEqual(separate["owner"], other["id"])
        self.assertFalse(separate["audit"]["items"])

    def _current(self, bars):
        self.status, self.source = "CURRENT", "BYBIT"
        self.market = market_view(bars)
        self.now = self.market["close_ms"]/1000 + 2

    def _submissions(self, *lengths):
        for index, length in enumerate(lengths):
            self._current(candles(length))
            for expected, action in enumerate(("convene", "submit"), 2*index):
                self.request(200, dict(action=action, agent="ALL", source=self.source, owner=self.owner,
                                       close_ms=self.market["close_ms"], expected=expected,
                                       request_id=f"{expected:032x}"))

    def test_ungraded_original_requires_explicit_owner_snapshot_and_no_market(self):
        self._submissions(200)
        body = dict(action="submission_evidence", owner=self.owner, expected=2, submission_seq=2, ungraded=True)
        history = dict(action="audit_history", owner=self.owner, expected=2, calls=True, anchors=True)
        other = self.accounts.handle(dict(action="create"), "", None)[1].split(";")[0]
        with patch.object(self, "report", side_effect=AssertionError("unexpected market read")):
            before = self.request(200, dict(action="view"))[0]
            old = self.request(200, dict(action="audit_history", owner=self.owner, expected=2, calls=True))[0]
            full = self.request(200, history)[0]
            anchors = full.pop("anchors")
            self.assertEqual(full, old)
            self.assertEqual(len(anchors), 1)
            self.assertEqual(anchors[0]["seq"], 2)
            self.assertRegex(anchors[0]["digest"], r"^[a-f0-9]{64}$")
            doc = self.request(200, body)[0]["submission_evidence"]
            self.assertIsNone(doc["audit_seq"])
            self.assertEqual(len(doc["rows"]), 7)
            self.assertEqual(len(doc["discussion"]), 13)
            for req, key in ((body, "ungraded"), (history, "anchors")):
                self.request(403, req, headers={"Cookie": other})
                self.request(409, dict(req, expected=1))
                for invalid in (1, None, False, "true", {}):
                    self.request(400, dict(req, **{key: invalid}))
            self.request(400, dict(body, audit_seq=None))
            self.request(400, dict(body, submission_seq=1))
            self.request(400, dict(history, calls=False))
            self.assertEqual(self.request(200, dict(action="view"))[0], before)
        self._current(candles(207))
        self.request(200, dict(action="audit", owner=self.owner, expected=2, request_id="e"*32))
        self.request(409, body)
        self.assertEqual(self.request(400, dict(body, expected=3))[0], dict(reason="AUDIT_MISMATCH"))
        self.assertEqual(self.request(200, dict(history, expected=3))[0]["anchors"], anchors)

    def test_submission_evidence_is_one_read_only_owned_replay_without_current_prices(self):
        self._submissions(200)
        action = "submission_evidence"
        body = dict(action=action, owner=self.owner, expected=2, submission_seq=2)
        self.assertEqual(self.request(400, body)[0], dict(reason="AUDIT_MISMATCH"))
        self._current(candles(207))
        before, _ = self.request(200, dict(action="audit", owner=self.owner, expected=2, request_id="c"*32))
        self.request(409, body)
        body["expected"] = 3
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        with patch.object(self, "report", side_effect=AssertionError("unexpected market read")):
            for headers in ({"Cookie": None}, {"Cookie": other}, {"Origin": "https://other.example"},
                            {"Sec-Fetch-Site": "cross-site"}):
                self.request(403, body, headers=headers)
            self.request(403, dict(body, owner="other"))
            self.request(400, dict(action=action, owner=self.owner, expected=3))
            for bad in (None, False, True, 0, -1, 2.0, "2", 2**53):
                self.request(400, dict(body, submission_seq=bad))
            for field in ("audit_seq", "request_id", "rows", "agent", "bars", "discussion"):
                self.request(400, dict(body, **{field: "PRIVATE_INJECTION"}))
            for bad in (1, 3, 4):
                self.assertEqual(self.request(400, dict(body, submission_seq=bad))[0], dict(reason="AUDIT_MISMATCH"))
            result, _ = self.request(200, body)
            doc = result.pop(action)
            self.assertEqual(result, dict(owner=self.owner, version=3, paper_only=True, orders_enabled=False))
            self.assertEqual((doc["seq"], doc["audit_seq"]), (2, 3))
            saved = before["events"][-1]["data"]
            self.assertEqual(doc["discussion"], saved["discussion"])
            self.assertEqual({k: json.loads(v) for k, v in doc["rows"].items()}, saved["rows"])
            self.assertEqual(self.request(200, dict(action="view"))[0], before)
            original = audit.submission_evidence

            def revoke(*args):
                result = original(*args)
                self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
                return result

            with patch.object(audit, action, side_effect=revoke):
                self.request(403, body)

    def test_blocked_audit_preview_is_explicit_owned_and_revocable(self):
        self._submissions(200)
        self._current(candles(207))
        check = dict(action="audit_check", owner=self.owner, expected=2)
        body = dict(check, preview=True)
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        with patch.object(self, "report", side_effect=AssertionError):
            for headers in ({"Cookie": None}, {"Cookie": other}, {"Origin": "https://other.example"},
                            {"Sec-Fetch-Site": "cross-site"}):
                self.request(403, body, headers=headers)
            self.request(409, dict(body, expected=1))
            for value in (False, 0, 1, "true", None, [], {"seq": 2}):
                self.request(400, dict(check, preview=value))
            for field in ("seq", "bars", "records", "open", "close", "change_pct", "rows", "hit",
                          "previous_hit", "reference", "save_blocked", "request_id"):
                self.request(400, dict(body, **{field: 1}))
            for action in ("audit_history", "archive", "outcomes", "trade_review", "order_review", "library"):
                self.request(400, dict(body, action=action))
            self.request(400, dict(body, action="audit", request_id="b"*32))
            self.request(400, dict(action="view", preview=True))
        self.assertEqual(self.request(200, body)[0], self.request(200, check)[0])
        before = self.request(200, dict(action="view"))[0]
        with patch("agents.analysis_team_store.MAX_EVENTS", 2):
            plain = self.request(200, check)[0]
            self.assertNotIn("preview", plain["audit_check"])
            self.assertEqual(plain["audit_check"]["save_blocked"], "TEAM_CAPACITY")
            limited = self.request(200, body)[0]
            projected, = limited["audit_check"].pop("preview")
            self.assertEqual(limited, plain)
            self.assertEqual(set(projected), {"seq", "open", "close", "change_pct", "rows"})
            self.assertEqual(projected["seq"], 2)
            self.assertEqual([r["agent"] for r in projected["rows"]], list(NAMES))
            for key in (self.owner, self.cookie, "audit_bars", "digest", "request_id", "timestamp_ms"):
                self.assertNotIn(key, json.dumps(projected))
            self.assertEqual(self.request(200, dict(action="view"))[0], before)
            self.status = "DELAYED"
            self.assertEqual(self.request(400, body)[0], dict(reason="AUDIT_STALE"))
            self.status = "CURRENT"
            original = audit.readiness

            def revoke(*args, **kwargs):
                result = original(*args, **kwargs)
                self.assertIn("preview", result)
                self.accounts.handle(dict(action="logout", account=self.owner), self.cookie, None)
                return result

            with patch.object(audit, "readiness", side_effect=revoke):
                self.request(403, body)

    def test_manual_audit_omits_amended_window_and_reports_only_the_current_attempt(self):
        self._submissions(200, 262)
        self._current(candles(269))
        # The two meetings pin [145,206] and [207,268], including the skipped bars.
        self.market["bars"][190-69]["volume"] += 1
        body = dict(action="audit", owner=self.owner, expected=4, request_id="b"*32)
        before, _ = self.request(200, dict(action="view"))
        with patch("agents.analysis_team_store.MAX_EVENTS", 4):
            check = dict(action="audit_check", owner=self.owner, expected=4, preview=True)
            blocked = self.request(200, check)[0]["audit_check"]
            self.assertEqual(blocked["items"], [dict(seq=2, state="CONFLICT"), dict(seq=4, state="DIRECT")])
            eligible, = blocked["preview"]
            self.assertEqual(eligible["seq"], 4)
        for extra in (dict(audit_queue={}), dict(conflicts=0), dict(skip=[2])):
            self.assertIsNone(self.request(400, dict(body, **extra))[0])
        saved, _ = self.request(200, body)
        self.assertEqual(saved.pop("audit_queue"), dict(scored=1, missing=0, conflicts=1, remaining=0))
        self.assertEqual((saved["version"], saved["audit"]["pending"]), (5, 1))
        recent, pending = saved["audit"]["items"]
        self.assertEqual(eligible, {k: recent[k] for k in ("seq", "open", "close", "change_pct", "rows")})
        self.assertEqual((recent["seq"], recent["audit_seq"], pending["seq"], pending["status"]),
                         (4, 5, 2, "READY"))
        with patch.object(self, "report", side_effect=AssertionError):
            self.assertEqual(self.request(200, dict(action="view"))[0], saved)
            self.assertEqual(self.request(200, body)[0], saved)
        again = dict(body, expected=5, request_id="c"*32)
        denied, _ = self.request(400, again)
        self.assertEqual(denied, dict(reason="AUDIT_CONFLICT",
                                     audit_queue=dict(scored=0, missing=0, conflicts=1, remaining=0)))
        self.assertEqual(self.request(200, dict(action="view"))[0], saved)
        self._current(candles(270))
        recovered, _ = self.request(200, again)
        self.assertNotIn("audit_queue", recovered)
        self.assertEqual((recovered["version"], recovered["audit"]["scored"]), (6, 2))
        self.assertEqual(recovered["audit"]["items"][0], recent)
        self.assertEqual(recovered["audit"]["items"][1]["audit_seq"], 6)
        self.assertEqual(self.request(200, again)[0], recovered)
        done = dict(body, expected=6, request_id="d"*32)
        self.assertEqual(self.request(400, done)[0], dict(reason="AUDIT_NOT_DUE"))
        for result in (saved, recovered):
            self.assertTrue(result["paper_only"])
            self.assertFalse(result["orders_enabled"])
            for key in ("paper", "risk", "events", "team"):
                self.assertEqual(result[key], before[key])

    def test_manual_audit_counts_gaps_and_conflicts_without_leaking_prices_or_committing_empty_batches(self):
        self._submissions(200, 220)
        # A complete 200-bar chart no longer covers bar 200. Renew the expired
        # synthetic login rather than moving its clock or extending the TTL.
        self._current(candles(401))
        login, headers = self.request(200, dict(action="login", code=self.code), path="/api/sandbox")
        self.assertEqual(login["id"], self.owner)
        self.cookie = headers["Set-Cookie"].split(";")[0]
        self.market["bars"][215-201]["volume"] += 1
        body = dict(action="audit", owner=self.owner, expected=4, request_id="e"*32)
        before, _ = self.request(200, dict(action="view"))
        _, other = self.accounts.handle({"action": "create"}, "", None)
        self.request(403, body, headers={"Cookie": other.split(";")[0]})
        self.assertEqual(self.request(400, body)[0], dict(reason="AUDIT_CONFLICT",
                          audit_queue=dict(scored=0, missing=1, conflicts=1, remaining=0)))
        self.assertEqual(self.request(200, dict(action="view"))[0], before)
        self._current(candles(402))
        partial, _ = self.request(200, body)
        self.assertEqual(partial["audit_queue"], dict(scored=1, missing=1, conflicts=0, remaining=0))
        self.assertEqual(partial["audit"]["items"][0]["seq"], 4)
        again = dict(body, expected=5, request_id="f"*32)
        self.assertEqual(self.request(400, again)[0], dict(reason="AUDIT_GAP"))
        self._current(candles(403))
        self.scheduler.desk.history = lambda prior, chart: (candles(203)[200:], 0)
        clean, _ = self.request(200, again)
        self.assertNotIn("audit_queue", clean)
        self.assertEqual((clean["version"], clean["audit"]["scored"]), (6, 2))
        self.assertEqual([r["audit_seq"] for r in clean["audit"]["items"]], [5, 6])
        self.assertEqual(clean["paper"], before["paper"])

    def test_manual_audit_reports_only_unprocessed_tail_at_batch_limit(self):
        self._submissions(*([200]*25))
        self._current(candles(207))
        body = dict(action="audit", owner=self.owner, expected=50, request_id="a"*32)
        basic = dict(action="audit_check", owner=self.owner, expected=50)
        page = dict(basic, preview=True, preview_page=1)
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        with patch.object(self, "report", side_effect=AssertionError):
            self.request(403, page, headers={"Cookie": other})
            for value in (None, False, True, 0, -1, 1.0, "1", [], {}, 3):
                self.request(400, dict(page, preview_page=value))
            self.request(400, dict(page, expected=24))
            self.request(409, dict(page, expected=25))
            self.request(400, dict(basic, preview_page=1))
            self.request(400, dict(page, action="audit_history"))
            self.request(400, dict(body, preview_page=1))
            self.request(400, dict(page, page={"number": 1, "items": []}))
        before = self.request(200, dict(action="view"))[0]
        with patch("agents.analysis_team_store.MAX_EVENTS", 50):
            limited = self.request(200, page)[0]
            status = limited["audit_check"]
            self.assertEqual(status["items"][-1], dict(seq=50, state="QUEUED"))
            self.assertEqual(status.pop("page"), dict(number=1, items=[dict(seq=50, state="DIRECT")]))
            queued, = status.pop("preview")
            self.assertEqual(queued["seq"], 50)
            self.assertEqual(limited, self.request(200, basic)[0])
            self.assertIsNone(self.request(400, dict(page, preview_page=2))[0])
            self.assertEqual(self.request(200, dict(action="view"))[0], before)
        self.assertEqual(self.request(200, page)[0], self.request(200, basic)[0])
        first, _ = self.request(200, body)
        self.assertEqual(first.pop("audit_queue"), dict(scored=24, missing=0, conflicts=0, remaining=1))
        self.assertEqual(first["audit"]["items"][0]["status"], "READY")
        self.assertEqual(self.request(200, body)[0], first)
        final, _ = self.request(200, dict(body, expected=51, request_id="b"*32))
        self.assertNotIn("audit_queue", final)
        self.assertEqual((final["audit"]["scored"], final["audit"]["pending"]), (25, 0))
        self.assertEqual([r["audit_seq"] for r in final["audit"]["items"]], [52]+[51]*24)
        latest = final["audit"]["items"][0]
        self.assertEqual(queued, {k: latest[k] for k in ("seq", "open", "close", "change_pct", "rows")})
        self.assertEqual(final["paper"], first["paper"])

    def test_no_session_invalid_origin_and_duplicate_session_tokens(self):
        other = self.accounts.handle({"action": "create"}, "", None)[1].split(";")[0]
        for fields in ({"Cookie": None}, {"Cookie": "x=not-a-session"}, {"Origin": None},
                       {"Origin": "https://preview.example.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                       {"Content-Type": "text/plain"}, {"Transfer-Encoding": "chunked"},
                       {"Cookie": other + "; " + self.cookie}, {"Cookie": self.cookie + "; " + other}):
            with self.subTest(fields=tuple(fields)):
                self.request(403, self.ask, headers=fields)
        for key, value in (("Origin", self.accounts.origin), ("Content-Type", "application/json"),
                           ("Sec-Fetch-Site", "cross-site"), ("Cookie", other)):
            self.request(403, self.ask, extra=[(key, value)])
        view, _ = self.request(200, {"action": "view"}, headers={"Cookie": "theme=dark; " + self.cookie})
        self.assertEqual(view["version"], 0)
        with self.server(None) as address:
            self.request(405, self.ask, address=address)

    def test_json_validation_payload_limits_and_field_injection(self):
        self.request(413, b"x"*513)
        self.request(413, self.ask, extra=[("Content-Length", "0")])
        for bad in (b"\xff", b"{}", b"{", b"[]", b'{"action":"submit","action":"view"}',
                    b'{"action":"ask","act\\u0069on":"view"}', dict(self.ask, decision="LONG"),
                    dict(self.ask, rows={}), dict(self.ask, expected=True)):
            data, _ = self.request(400, bad)
            self.assertIsNone(data)
        invalid, _ = self.request(400, dict(self.ask, question="가"*81))
        self.assertEqual(invalid, {"reason": "DESK_QUESTION_INVALID"})
        data, _ = self.request(200, dict(self.ask, question="가"*80))
        self.assertEqual(data["version"], 1)

    def test_stale_requests_and_changed_market_do_not_mutate_history(self):
        data, _ = self.request(200, self.ask)
        self.request(409, dict(self.ask, question="다른 내용"))
        self.request(409, dict(self.ask, request_id="b"*32))
        request = dict(self.ask, request_id="b"*32, expected=1)
        changed, _ = self.request(400, dict(request, close_ms=1))
        self.assertEqual(changed, {"reason": "DESK_MARKET_CHANGED"})
        missing, _ = self.request(400, {**self.ask, "action": "view"})
        self.assertIsNone(missing)
        self.status = "DELAYED"
        delayed, _ = self.request(400, request)
        self.assertEqual(delayed, {"reason": "DESK_DELAYED"})
        self.assertEqual(self.request(200, {"action": "view"})[0], data)
        self.now += SESSION_TTL
        self.request(403, {"action": "view"})
        self.request(403, self.ask)

    def test_tampered_journal_fails_closed_without_disclosing_internal_errors(self):
        self.request(200, self.ask)
        with closing(sqlite3.connect(self.accounts.path)) as db, db:
            db.execute("UPDATE team_events SET data='{}'")
        self.request(503, {"action": "view"})
        self.request(503, self.ask)
        analysis, _ = self.request(200, method="GET", path="/api/analysis")
        self.assertEqual(analysis["desk"]["status"], "READY")
        for secret in (self.ask["question"], self.owner, self.cookie, "TEAM_HISTORY", str(self.accounts.path)):
            self.assertNotIn(secret, self.access.getvalue())

    def test_stored_research_uses_its_original_source_and_account_during_outage(self):
        def body(action, expected, **fields):
            base = dict(action=action, expected=expected, agent="ALL", source="CSV",
                        owner=self.owner, close_ms=self.market["close_ms"], request_id=f"{expected:032x}")
            return dict(base, **fields)

        with patch("agents.analysis_team_session.first_round", lambda f: first_round(f, calculate)):
            first, _ = self.request(200, body("research", 0))
        question = body("consult", 1, agent="CHART", question="특정 질문 831 · 판단 반대 근거는?")
        reference = next(o for o in first["team"]["opinions"] if o["agent"] == "CHART")
        other, token = self.accounts.handle({"action": "create"}, "", None)
        cookie = {"Cookie": token.split(";")[0]}
        with patch.object(self, "report", side_effect=TimeoutError) as unavailable:
            self.request(403, question, headers=cookie)
            self.request(400, dict(question, agent="COMMANDER"))
            self.request(400, dict(question, agent="SHIELD", veto=False))
            self.request(400, dict(question, source="BYBIT"))
            self.request(400, dict(question, question="<script>"))
            asked, _ = self.request(200, question)
            self.assertEqual(asked, self.request(200, question)[0])
            reply = asked["team"]["questions"][0]
            self.assertEqual(reply["reference"], reference["opinion_id"])
            self.assertIn(reference["counter"][0], reply["answer"])
            self.assertEqual(asked["scene"]["entries"][-1]["turns"][0]["reference"], reply["reference"])
            self.assertNotIn(question["question"], json.dumps(asked["scene"],ensure_ascii=False))
            with patch("agents.analysis_desk_store.scene", side_effect=ValueError("SCENE_MISMATCH")):
                paused, _ = self.request(200, body("pause", 2))
                self.assertTrue(paused["team"]["paused"])
                self.assertIsNone(paused["scene"])
                self.assertEqual(paused["scene_error"], "SCENE_MISMATCH")
                self.assertFalse(paused["orders_enabled"])
            recovered, _ = self.request(200, {"action": "view"})
            self.assertIsNone(recovered["scene_error"])
            self.assertEqual(recovered["scene"]["phase"], "PAUSED")
            blocked, _ = self.request(400, body("consult", 3, agent="SHIELD", question="거부 이유"))
            self.assertEqual(blocked["reason"], "RESEARCH_PAUSED")
            self.assertFalse(self.request(200, body("resume", 3))[0]["team"]["paused"])
            unavailable.assert_not_called()
            self.request(503, body("review", 4))
            ended, _ = self.request(200, body("finish", 4))
            self.assertTrue(ended["team"]["finished"])
            self.assertIsNone(ended["team"]["review"])
            self.assertEqual(ended["team"]["opinions"], first["team"]["opinions"])
            self.assertEqual(ended["version"], 5)
        public = self.request(200, method="GET", path="/api/analysis")[0]
        private = self.request(200, {"action": "view"}, headers=cookie)[0]
        self.assertEqual(private["owner"], other["id"])
        self.assertIsNone(private["team"])
        self.assertIsNone(private["scene"])
        self.assertNotIn("scene", public)
        self.assertNotIn(reference["opinion_id"], json.dumps([public, private]))
        self.assertEqual(ended["scene"]["phase"], "FINISHED")
        self.assertNotIn(question["question"], json.dumps([public, private], ensure_ascii=False))
        self.assertNotIn(question["question"], self.access.getvalue())

    def test_text_suggestions_are_private_read_only_and_expire_with_session(self):
        payload = dict(action="assist", owner=self.owner, expected=0, question="모든 신규 모의거래를 중지해.")
        view, _ = self.request(200, {"action": "view"})
        with patch.object(self, "report", side_effect=TimeoutError) as provider:
            result, _ = self.request(200, payload)
            self.assertEqual(result["suggestion"], {"view": "STOP"})
            self.assertFalse(result["orders_enabled"])
            self.assertTrue(result["paper_only"])
            with patch.object(trades, "order_review", side_effect=AssertionError):
                lookup = dict(payload, question="내 주문 3번은 왜 취소됐어?")
                answer, _ = self.request(200, lookup)
                self.assertEqual(answer["suggestion"], {"view": "ORDERS", "seq": 3})
                self.assertNotIn("order_review", answer)
                self.request(403, lookup, headers={"Cookie": None})
            self.request(409, dict(payload, expected=1))
            self.request(400, dict(payload, task="VERIFY"))
            self.request(403, payload, headers={"Cookie": None})
            for base in (payload, self.ask):
                failure, _ = self.request(400, dict(base, question="A"*43))
                self.assertEqual(failure, {"reason": "DESK_QUESTION_PRIVATE"})
            self.assertEqual(view, self.request(200, {"action": "view"})[0])
            self.now += SESSION_TTL
            self.request(403, payload)
            provider.assert_not_called()
        self.assertNotIn(payload["question"], self.access.getvalue())

    def test_group_brief_is_owner_only_offline_idempotent_and_never_executes_text(self):
        with patch("agents.analysis_team_session.first_round", lambda f: first_round(f, calculate)):
            before, _ = self.request(200, dict(action="research", owner=self.owner, expected=0,
                request_id="b"*32, agent="ALL", source="CSV", close_ms=self.market["close_ms"]))
        body = dict(action="brief", owner=self.owner, request_id="c"*32, expected=1,
                    round_seq=1, reply_seq=0, task="ASK", agent="ORG", question="비공개 7281 · 긴급 정지해")
        with patch.object(self, "report", side_effect=TimeoutError) as provider:
            self.request(400, dict(body, order="BUY"))
            result, _ = self.request(200, body)
            item, = result["dialogue"]["items"]
            self.assertEqual(len(item["replies"]), 15)
            self.assertEqual([r["reference"] for r in item["replies"]],
                             [o["opinion_id"] for o in before["team"]["opinions"]])
            for key in ("risk", "paper", "events", "team"):
                self.assertEqual(result[key], before[key])
            self.assertEqual(self.request(200, body)[0], result)
            self.request(409, dict(body, task="VERIFY"))
            _, second = self.accounts.handle({"action":"create"}, "", None)
            headers = {"Cookie": second.split(";")[0]}
            self.request(403, body, headers=headers)
            self.assertEqual(self.request(200, {"action":"view"}, headers=headers)[0]["dialogue"]["items"], [])
            with self.server(self.accounts) as addr:
                self.assertEqual(self.request(200, {"action":"view"}, address=addr)[0], result)
            provider.assert_not_called()
        public, _ = self.request(200, method="GET", path="/api/analysis")
        self.assertNotIn("dialogue", public)
        for target in (json.dumps(public, ensure_ascii=False), self.access.getvalue()):
            self.assertNotIn(body["question"], target)
