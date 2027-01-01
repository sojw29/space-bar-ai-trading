"""Exercise signed-in desk commands against local closed candles only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from agents import analysis_committee_archive as committees
from agents.analysis_accounts import Accounts, SESSION_TTL
from agents.analysis_app import SAFETY, market_view
from agents.analysis_desk_evidence import NAMES
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report as live_report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report as live_report


class DeskTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        bars = candles(200)
        bars[-1]["volume"] = 2000.
        self.market = market_view(bars)
        self.close = self.market["close_ms"]
        self.now = self.close/1000 + 20.125
        self.accounts = Accounts(Path(folder.name), "https://preview.example", clock=lambda: self.now)
        user, self.cookie = self.accounts.handle({"action": "create"}, "", None)
        self.owner = user["id"]
        self.store = DeskStore(self.accounts)

    def report(self, **changes):
        result = dict(**SAFETY, symbol="BTCUSDT", source="CSV", status="HISTORY", market=self.market,
                      asof=datetime.fromtimestamp(self.now, timezone.utc).isoformat())
        return dict(result, **changes)

    def command(self, action="run", version=0, **changes):
        body = dict(action=action, agent="ALL", owner=self.owner, source="CSV", close_ms=self.close,
                    request_id=f"{version:032x}", expected=version)
        return dict(body, **changes)

    def execute(self, *args, **changes):
        return self.store.handle(self.cookie, self.command(*args, **changes), self.report)

    def view(self):
        return self.store.handle(self.cookie, {"action": "view"}, None)

    def test_convene_recalculate_ask_and_submit_without_an_order(self):
        start = self.execute("convene")
        first = start["events"][0]
        meeting = first["request_id"]
        self.assertEqual(first["kind"], "CONVENE")
        self.assertEqual(first["created_ms"], int(self.now*1000))
        self.assertEqual(start["active"], dict(meeting_id=meeting, close_ms=self.close, source="CSV"))
        self.assertEqual(first["data"]["rows"]["COMMANDER"]["decision"], "LONG")
        self.assertEqual(start["session_remaining_ms"], SESSION_TTL*1000-125)
        self.assertEqual(start["session_expires"], int(self.now)+SESSION_TTL)
        with self.assertRaisesRegex(ValueError, "DESK_MEETING_OPEN"):
            self.execute("convene", 1)

        # A revised server snapshot must replace the volume confirmation for
        # committee review, while the first stored opinion remains unchanged.
        self.now += 1
        self.market = market_view(candles(200))
        updated = self.execute("run", 1, agent="ORBIT")["events"][-1]["data"]
        self.assertEqual(updated["agent"], "ORBIT")
        self.assertEqual(set(updated["rows"]), set(NAMES))
        self.assertEqual(updated["rows"]["ORBIT"]["decision"], "WAIT")
        self.assertTrue(any(turn["target"] == "ORBIT" for turn in updated["discussion"]))
        question = "왜 판단을 바꿨어? 반대 근거와 위험, 무효 조건, 지표도 알려 줘."
        asked = self.execute("ask", 2, agent="ORBIT", question=question)["events"][-1]["data"]
        self.assertEqual(asked["question"], question)
        self.assertEqual(set(asked["rows"]), {"ORBIT"})
        row = asked["rows"]["ORBIT"]
        for key in ("result", "evidence", "counter", "risk", "invalid_if"):
            self.assertIn(row[key], asked["answer"])
        self.assertIn("거래량 배수", asked["answer"])

        finish = self.execute("submit", 3)
        self.assertEqual(finish, self.view())
        self.assertEqual(finish["events"][0], first)
        self.assertIsNone(finish["active"])
        self.assertTrue(finish["paper_only"])
        self.assertFalse(finish["orders_enabled"])
        self.assertEqual([e["kind"] for e in finish["events"]], ["CONVENE", "RUN", "ASK", "SUBMIT"])
        self.assertTrue(all(e["data"]["meeting_id"] == meeting for e in finish["events"]))
        final = finish["events"][-1]["data"]
        chair = final["rows"]["COMMANDER"]
        self.assertEqual(chair["decision"], "WAIT")
        self.assertIn("거래량", chair["result"])
        self.assertIn(chair["result"], final["discussion"][-1]["text"])
        with self.assertRaisesRegex(ValueError, "DESK_MEETING_REQUIRED"):
            self.execute("submit", 4)
        self.assertEqual(self.view()["version"], 4)

    def test_full_history_distinguishes_unsubmitted_expired_and_superseded_calls(self):
        from agents.analysis_desk_store import meeting_coverage

        def fetch(n, **extra):
            body = dict(action="audit_history", expected=n, owner=self.owner, **extra)
            return self.store.handle(self.cookie, body, Mock(side_effect=AssertionError))

        def live(action, version, **args):
            return self.store.handle(self.cookie, self.command(action, version, source="BYBIT", **args),
                                     lambda: self.report(source="BYBIT", status="CURRENT"))

        self.assertNotIn("calls", fetch(0))
        self.assertEqual(fetch(0, calls=True)["calls"], [])
        with self.assertRaisesRegex(ValueError, "DESK_REQUEST_INVALID"):
            fetch(0, calls=1)
        start = live("convene", 0)
        self.assertEqual(start["version"], 1)
        self.assertEqual(live("run", 1, agent="ATLAS")["version"], 2)
        live("ask", 2, agent="ATLAS", question="판단 근거는?")
        open_call, = fetch(3, calls=True)["calls"]
        self.assertEqual(open_call, dict(seq=1, source="BYBIT", close_ms=self.close,
                         created_ms=start["events"][0]["created_ms"], state="OPEN", runs=1, questions=1,
                         initial=start["events"][0]["data"]["rows"]["COMMANDER"]["decision"], submit_seq=None))
        self.now = (self.close+INTERVAL_MS)/1000
        self.assertEqual(fetch(3, calls=True)["calls"], [dict(open_call, state="EXPIRED")])
        self.execute("convene", 3)
        self.execute("submit", 4)
        self.execute("convene", 5)
        self.store = DeskStore(self.accounts)
        report = fetch(6, calls=True)
        self.assertEqual(report["audit_history"], fetch(6)["audit_history"])
        self.assertEqual(report["audit_history"]["audit"]["total"], 1)
        newest, submitted, first = report["calls"]
        self.assertEqual(first, dict(open_call, state="REPLACED"))
        self.assertEqual((newest["seq"], newest["state"], newest["submit_seq"]), (6, "OPEN", None))
        self.assertEqual((submitted["seq"], submitted["state"], submitted["submit_seq"]), (4, "SUBMITTED", 5))
        self.assertEqual(self.view()["version"], 6)
        for text in ("판단 근거는?", self.owner, "meeting_id", "request_id", "rows", "bars"):
            self.assertNotIn(text, json.dumps(report["calls"], ensure_ascii=False))
        with self.assertRaisesRegex(OverflowError, "TEAM_VERSION_CONFLICT"):
            fetch(5, calls=True)
        events = self.store.journal.read(self.cookie, self.owner)
        for index, key, value in [(1, "meeting_id", "f"*32), (4, "close_ms", self.close+INTERVAL_MS),
                                  (4, "meeting_id", events[0]["request_id"]), (0, "source", "OTHER")]:
            with self.subTest(index=index, key=key):
                original = events[index]["data"]
                events[index]["data"] = dict(original, **{key:value})
                self.assertIsNone(meeting_coverage(events, int(self.now*1000)))
                events[index]["data"] = original

    def test_full_history_reconciles_same_close_resubmissions_outside_recent_events(self):
        for i in range(17):
            self.execute("convene", 2*i)
            self.execute("submit", 2*i+1)
        self.assertEqual(len(self.view()["events"]), 30)
        report = self.store.handle(self.cookie, dict(action="audit_history", owner=self.owner,
                                   expected=34, calls=True), Mock(side_effect=AssertionError))
        self.assertEqual([(r["seq"], r["submit_seq"]) for r in report["calls"]],
                         [(2*i+1, 2*i+2) for i in reversed(range(17))])
        self.assertTrue(all(e["status"] == "ARCHIVE" for e in report["audit_history"]["audit"]["items"]))

    def test_single_and_organization_runs_are_separate_from_meetings(self):
        first = self.execute(agent="ATLAS")["events"][0]["data"]
        self.assertEqual(set(first["rows"]), {"ATLAS"})
        self.assertEqual(first["discussion"], [])
        self.assertIsNone(first["meeting_id"])
        second = self.execute("run", 1)["events"][1]["data"]
        self.assertEqual(set(second["rows"]), set(NAMES))
        self.assertFalse(second["discussion"])
        with self.assertRaisesRegex(ValueError, "DESK_MEETING_REQUIRED"):
            self.execute("submit", 2)
        self.assertIsNone(self.view()["active"])

    def test_recall_projects_only_a_saved_research_or_revision_at_its_own_cutoff(self):
        def current():
            return self.report(status="CURRENT", source="BYBIT")

        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)

        with patch("agents.analysis_team_session.first_round", local):
            for i, action in enumerate(("research", "review", "revise", "finish")):
                self.market = market_view(candles(200 + int(i >= 2)))
                self.close = self.market["close_ms"]
                self.now = self.close / 1000 + 21
                self.store.handle(self.cookie, self.command(action, i, source="BYBIT"), current)
        self.store = DeskStore(self.accounts)
        before = self.view()
        body = dict(action="recall", expected=4, owner=self.owner)
        for seq, count in ((1, 200), (3, 201)):
            result = self.store.handle(self.cookie, dict(body, round_seq=seq), None)
            recall = result["recall"]
            self.assertEqual(recall["round_seq"], seq)
            self.assertEqual(recall["cutoff_ms"], market_view(candles(count))["close_ms"])
            self.assertEqual(recall["archive"]["asof_ms"], recall["cutoff_ms"] - 1)
            self.assertFalse(recall["archive"]["items"])
            detail = self.store.handle(self.cookie, dict(body, action="recall_library", round_seq=seq), None)
            self.assertEqual(detail, dict(owner=self.owner, version=4, paper_only=True, orders_enabled=False,
                                          recall_library=dict(recall=recall, details=[])))
        for seq in (2, 4, 5):
            with self.assertRaisesRegex(ValueError, "^RECALL_UNAVAILABLE$"):
                self.store.handle(self.cookie, dict(body, round_seq=seq), None)
        request = dict(body, action="archive")
        saved = self.store.handle(self.cookie, request, None)
        rows = [dict(seq=1, round_seq=3, review_seq=None, finish_seq=4, state="UNREVIEWED",
                     round_audit_seq=None, review_audit_seq=None)]
        self.assertNotIn("coverage", saved)
        self.assertEqual(self.store.handle(self.cookie, dict(request, coverage=True), None),
                         dict(saved, coverage=rows))
        self.assertEqual(self.view(), before)

    def test_archive_coverage_requires_explicit_owner_opt_in_and_current_version(self):
        body = dict(action="archive", owner=self.owner, expected=0, coverage=True)
        for flag in (False, 1, "true", {}, None):
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, dict(body, coverage=flag), None)
        for action in ("library", "trade_review", "outcomes", "audit_history", "recall"):
            request = dict(body, action=action)
            if action == "recall":
                request["round_seq"] = 1
            with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
                self.store.handle(self.cookie, request, None)
        self.assertEqual(self.store.handle(self.cookie, body, None)["coverage"], [])
        account, token = self.accounts.handle({"action": "create"}, "", None)
        with self.assertRaises(PermissionError):
            self.store.handle(token, body, None)
        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, dict(body, owner=account["id"]), None)
        render = committees.archive_with_coverage

        def stop(events, now):
            self.store.handle(self.cookie, dict(action="risk_stop", owner=self.owner, expected=0,
                                                request_id="d"*32), None)
            return render(events, now)

        with patch.object(committees, "archive_with_coverage", side_effect=stop):
            with self.assertRaisesRegex(OverflowError, "^TEAM_VERSION_CONFLICT$"):
                self.store.handle(self.cookie, body, None)
        self.assertTrue(self.view()["risk"]["halted"])

    def test_recall_library_keeps_the_selected_cutoff_after_reopening_the_journal(self):
        def current():
            return self.report(status="CURRENT", source="BYBIT")

        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)

        with patch("agents.analysis_team_session.first_round", local):
            for i, (n, action) in enumerate(((200, "research"), (200, "review"), (200, "finish"),
                                             (201, "research"), (207, "audit"), (208, "research"))):
                self.market = market_view(candles(n))
                self.close = self.market["close_ms"]
                self.now = self.close / 1000 + 21
                body = self.command(action, i, source="BYBIT")
                if action == "audit":
                    body = {k: body[k] for k in ("action", "owner", "expected", "request_id")}
                self.store.handle(self.cookie, body, current)
        self.store = DeskStore(self.accounts)
        before = self.view()
        for seq, prices in ((4, (None, None)), (6, (candles(207)[-6]["open"], candles(207)[-1]["close"]))):
            body = dict(action="recall_library", owner=self.owner, expected=6, round_seq=seq)
            doc = self.store.handle(self.cookie, body, None)["recall_library"]
            self.assertEqual(doc["recall"], self.store.handle(self.cookie, dict(body, action="recall"), None)["recall"])
            item, = doc["details"]
            self.assertEqual(item["seq"], 2)
            self.assertEqual((item["opening"], item["closing"]), prices)
        self.assertEqual(self.view(), before)

    def test_library_survives_restart_and_discards_snapshots_on_stop_or_expiry(self):
        def current():
            return self.report(status="CURRENT", source="BYBIT")

        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)

        self.market = market_view(candles(200))
        with patch("agents.analysis_team_session.first_round", local):
            for i, action in enumerate(("research", "review", "finish")):
                self.store.handle(self.cookie, self.command(action, i, source="BYBIT"), current)
        self.market = market_view(candles(207))
        self.now = self.market["close_ms"]/1000 + 10
        self.store.handle(self.cookie, dict(action="audit", owner=self.owner, expected=3, request_id="e"*32), current)
        self.store = DeskStore(self.accounts)
        before = self.view()
        body = dict(action="library", owner=self.owner, expected=4)
        result = self.store.handle(self.cookie, body, None)
        self.assertEqual(set(result), {"owner", "version", "library", "paper_only", "orders_enabled"})
        doc = result["library"]
        self.assertEqual(doc["archive"], self.store.handle(self.cookie, dict(body, action="archive"), None)["archive"])
        item, = doc["details"]
        self.assertEqual((item["seq"], item["opening"], item["closing"]),
                         (2, candles(207)[-6]["open"], candles(207)[-1]["close"]))
        self.assertEqual({r["agent"]: r["direction"] for r in item["opinions"]}, before["team"]["review"]["votes"])
        self.assertEqual(self.view(), before)
        other, token = self.accounts.handle({"action": "create"}, "", None)
        with self.assertRaises(PermissionError):
            self.store.handle(token, body, None)
        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, dict(body, owner=other["id"]), None)
        with self.assertRaisesRegex(ValueError, "^DESK_REQUEST_INVALID$"):
            self.store.handle(self.cookie, dict(body, details=[]), None)
        original = committees.library

        def stop(events, now):
            with self.assertRaisesRegex(OverflowError, "^RESEARCH_BUSY$"):
                self.store.handle(self.cookie, dict(body, action="archive"), None)
            response = self.store.handle(self.cookie, dict(body, action="risk_stop", request_id="d"*32), None)
            self.assertTrue(response["risk"]["halted"])
            return original(events, now)

        with patch.object(committees, "library", side_effect=stop):
            with self.assertRaisesRegex(OverflowError, "^TEAM_VERSION_CONFLICT$"):
                self.store.handle(self.cookie, body, None)
        with self.assertRaisesRegex(OverflowError, "^TEAM_VERSION_CONFLICT$"):
            self.store.handle(self.cookie, body, None)
        self.assertEqual(self.store.handle(self.cookie, dict(body, expected=5), None)["library"], doc)

        def expire(events, now):
            self.now += SESSION_TTL
            return original(events, now)

        with patch.object(committees, "library", side_effect=expire):
            with self.assertRaises(PermissionError):
                self.store.handle(self.cookie, dict(body, expected=5), None)

    def test_closed_candle_and_venue_scope_are_mandatory(self):
        # BYBIT may have been enabled but still be displaying the CSV archive.
        history = self.store.handle(self.cookie, self.command("convene"),
                                    lambda: self.report(source="BYBIT"))
        self.assertEqual(history["events"][0]["data"]["source"], "CSV")
        current = lambda: self.report(status="CURRENT", source="BYBIT")
        with self.assertRaisesRegex(ValueError, "DESK_MEETING_REQUIRED"):
            self.store.handle(self.cookie, self.command("submit", 1, source="BYBIT"), current)
        live = self.store.handle(self.cookie, self.command("convene", 1, source="BYBIT"), current)
        self.assertEqual(live["active"]["source"], "BYBIT")
        self.now += INTERVAL_MS / 1000
        self.market = market_view(candles(201))
        with self.assertRaisesRegex(ValueError, "DESK_MARKET_CHANGED"):
            self.store.handle(self.cookie, self.command("submit", 2, source="BYBIT"), current)
        self.close = self.market["close_ms"]
        with self.assertRaisesRegex(ValueError, "DESK_MEETING_REQUIRED"):
            self.store.handle(self.cookie, self.command("submit", 2, source="BYBIT"), current)
        self.assertEqual(self.view()["version"], 2)

    def test_delayed_unsafe_or_malformed_reports_do_not_commit(self):
        body = self.command(source="BYBIT")
        for change in (dict(status="DELAYED"), dict(status="UNKNOWN"), dict(source="CSV"),
                       dict(orders_enabled=True), dict(paper_only=False), dict(live_trading_approved=True),
                       dict(market={"close_ms": self.close}), dict(symbol="ETHUSDT"), dict(asof="invalid"),
                       dict(asof="2021-12-01T00:00:00"), dict(asof="2020-01-01T00:00:00+00:00"),
                       dict(asof="2025-01-01T00:00:00+00:00")):
            report = dict(self.report(status="CURRENT", source="BYBIT"), **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.handle(self.cookie, body, lambda: report)
        self.assertEqual(self.view()["events"], [])

    def test_no_client_computation_or_free_form_commands(self):
        report = Mock(side_effect=AssertionError("Unexpected market retrieval"))
        bad = [None, [], {"action": "submit"}, {"action": "view", "owner": self.owner},
               self.command("ask"), self.command("ask", question="근거는?"), self.command("trade"),
               self.command("submit", agent="APEX"), self.command("convene", agent="ORBIT")]
        for change in (dict(rows={}), dict(decision="LONG"), dict(expected=False), dict(expected=-1),
                       dict(agent="FAKE"), dict(agent=[]), dict(source="OKX"), dict(question="질문"),
                       dict(close_ms=True), dict(close_ms=1.0), dict(request_id="f"*33), dict(owner=None)):
            bad.append(self.command(**change))
        for text in (None, "", " ", 1, "\n", "가"*81, "<script>", "\ud800"):
            bad.append(self.command("ask", agent="ATLAS", question=text))
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.store.handle(self.cookie, body, report)
        self.assertEqual(self.view()["total"], 0)
        asked = self.execute("ask", agent="ATLAS", question="가"*80)
        self.assertIn("규칙 기반", asked["events"][0]["data"]["answer"])

    def test_session_isolation_and_expiry_during_research(self):
        other, cookie = self.accounts.handle({"action": "create"}, "", None)
        for token, body in (("", {"action": "view"}), (None, self.command()), (cookie, self.command()),
                            (self.cookie, self.command(owner=other["id"]))):
            with self.assertRaises(PermissionError):
                self.store.handle(token, body, None)
        self.execute(agent="QUANT")
        self.assertEqual(self.store.handle(cookie, {"action": "view"}, None)["events"], [])

        def expire():
            self.now += SESSION_TTL
            return self.report()

        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, self.command("convene", 1), expire)
        with self.assertRaises(PermissionError):
            self.view()
        self.now -= SESSION_TTL
        self.assertEqual(self.view()["version"], 1)

    def test_restart_and_replay_do_not_read_a_new_report_or_duplicate(self):
        body = self.command("ask", agent="QUANT", question="어떤 위험이 있어?")
        saved = self.store.handle(self.cookie, body, self.report)
        self.store = DeskStore(Accounts(self.accounts.path.parent, self.accounts.origin, clock=lambda: self.now))
        self.assertEqual(self.store.handle(self.cookie, body, None), saved)
        for change in (dict(expected=1), dict(agent="APEX"), dict(question="다시 말해 줘"),
                       dict(close_ms=1), dict(source="BYBIT"), dict(request_id="f"*32)):
            with self.assertRaises(OverflowError):
                self.store.handle(self.cookie, dict(body, **change), None)
        self.assertEqual(self.view(), saved)

    def test_concurrent_identical_commands_with_distinct_report_times(self):
        gate = Barrier(2, timeout=5)
        body = self.command("convene")

        def compute():
            stamp = self.now + gate.wait()
            return self.report(asof=datetime.fromtimestamp(stamp, timezone.utc).isoformat())

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(self.store.handle, self.cookie, body, compute) for _ in range(2)]
        self.assertEqual(tasks[0].result(), tasks[1].result())
        self.assertEqual(self.view()["version"], 1)

    def test_history_window_retains_active_meeting_and_filters_other_journal_kinds(self):
        self.store.journal.append(self.cookie, self.owner, expected=0, request_id="f"*32,
                                  kind="OPINION", data={"other": "private opinion"})
        opened = self.execute("convene", 1)
        for i in range(2, 32):
            reply = self.execute("ask", i, agent="ECHO", question="어떤 조건이야?")
            if i < 31:
                self.assertNotIn("meeting_history", reply)
        self.store = DeskStore(self.accounts)
        latest = self.view()
        self.assertEqual(latest["active"], opened["active"])
        self.assertEqual((latest["version"], latest["total"]), (32, 31))
        self.assertEqual([e["seq"] for e in latest["events"]], list(range(3, 33)))
        opening, = opened["events"]
        self.assertEqual(latest["meeting_history"], dict(opening=opening, final=None, omitted=0))
        self.assertNotIn("private opinion", json.dumps(latest))
        closed = self.execute("submit", 32)
        self.assertIsNone(closed["active"])
        self.assertEqual(closed["events"][-1]["data"]["meeting_id"], opened["active"]["meeting_id"])
        self.assertEqual(closed["meeting_history"], dict(opening=opening, final=closed["events"][-1], omitted=1))
        self.assertEqual(self.view(), closed)
        self.assertNotIn("meeting_history", self.execute("convene", 33))

    def test_restore_closed_call_and_page_only_its_own_missing_entries(self):
        live = live_report(self.market["bars"])

        def send(action, i, **extra):
            return self.store.handle(self.cookie, self.command(action, i, source="BYBIT", **extra), lambda: live)

        opening, = send("convene", 0)["events"]
        for i in range(1, 13):
            send("ask", i, agent="ATLAS", question=f"근거 {i}")
        send("run", 13, agent="ORBIT")
        submitted = send("submit", 14)["events"]
        final = submitted[-1]
        private = self.store.journal.read(self.cookie, self.owner)[-1]["data"]
        self.assertIn("audit_bars", private)
        self.assertIn("audit_quote_id", private)
        for i in range(15, 45):
            send("ask", i, agent="ATLAS", question="별개 질문")
        self.store = DeskStore(self.accounts)
        restored = self.view()
        self.assertEqual(restored["meeting_history"], dict(opening=opening, final=final, omitted=13))
        self.assertTrue(all(not e["data"]["meeting_id"] for e in restored["events"]))
        self.assertIsNone(restored["active"])
        for key in ("audit_bars", "audit_quote_id", self.owner, "별개 질문"):
            self.assertNotIn(key, json.dumps(restored["meeting_history"], ensure_ascii=False))

        # A later call with the very same close must not be mixed into the old one.
        send("convene", 45)
        send("ask", 46, agent="ECHO", question="다른 회의")
        self.now += INTERVAL_MS / 1000
        before = self.view()
        self.assertNotIn("meeting_history", before)

        def fetch(n):
            body = dict(action="meeting_entries", owner=self.owner, expected=47, opening_seq=1, before_seq=n)
            doc = self.store.handle(self.cookie, body, Mock(side_effect=AssertionError))
            self.assertEqual(doc, dict(owner=self.owner, version=47, paper_only=True, orders_enabled=False,
                                       meeting_entries=doc["meeting_entries"]))
            return doc["meeting_entries"]

        first = fetch(15)
        self.assertEqual(first, dict(opening_seq=1, before_seq=15, remaining=3, items=submitted[13:3:-1]))
        self.assertEqual(fetch(48), dict(first, before_seq=48))
        second = fetch(first["items"][-1]["seq"])
        self.assertEqual(second, dict(opening_seq=1, before_seq=5, remaining=0, items=submitted[3:0:-1]))
        self.assertEqual(fetch(2)["items"], [])
        self.assertEqual(self.view(), before)

    def test_meeting_entries_stop_at_replacement_and_reject_conflicting_links(self):
        self.execute("convene", 0)
        old = self.execute("ask", 1, agent="ECHO", question="근거")["events"][-1]
        self.market = market_view(candles(201))
        self.close = self.market["close_ms"]
        self.now += INTERVAL_MS / 1000
        self.execute("ask", 2, agent="ECHO", question="다음 봉")
        self.execute("convene", 3)
        self.execute("run", 4, agent="ECHO")
        body = dict(action="meeting_entries", owner=self.owner, expected=5, opening_seq=1, before_seq=6)
        page = self.store.handle(self.cookie, body, None)["meeting_entries"]
        self.assertEqual(page["items"], [old])
        self.assertEqual(page["remaining"], 0)
        events = self.store.journal.read(self.cookie, self.owner)
        for change in (dict(close_ms=self.close), dict(meeting_id="f"*32), dict(source="BYBIT")):
            events[1]["data"] = dict(old["data"], **change)
            with self.subTest(change=change), patch.object(self.store.journal, "read", return_value=events):
                with self.assertRaisesRegex(ValueError, "DESK_MEETING_REQUIRED"):
                    self.store.handle(self.cookie, body, None)

    def test_meeting_entries_require_current_account_session_version_and_integer_bounds(self):
        self.execute("convene", 0)
        self.execute("ask", 1, agent="PULSE", question="이유")
        body = dict(action="meeting_entries", owner=self.owner, expected=2, opening_seq=1, before_seq=3)
        for delta in (dict(opening_seq=True), dict(opening_seq=1.0), dict(before_seq=3.0),
                      dict(before_seq=True), dict(opening_seq=0), dict(before_seq=1), dict(before_seq=4),
                      dict(opening_seq=2), dict(extra=1)):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.store.handle(self.cookie, dict(body, **delta), None)
        with self.assertRaisesRegex(OverflowError, "TEAM_VERSION_CONFLICT"):
            self.store.handle(self.cookie, dict(body, expected=1), None)
        _, other = self.accounts.handle({"action": "create"}, "", None)
        with self.assertRaises(PermissionError):
            self.store.handle(other, body, None)
        self.now += SESSION_TTL + 1
        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, body, None)
