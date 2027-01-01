"""Exercise signed-in risk changes against private journals and local paper replays."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from agents.analysis_accounts import Accounts, SESSION_TTL
from agents.analysis_app import WorkspaceServer, handler
from agents.analysis_desk_store import DeskStore
from agents.analysis_team import calculate, first_round
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import POLICY
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


DEFAULTS = dict(daily_bps=200, drawdown_bps=500, volatility_bps=200, exposure_bps=2000,
                participation_bps=100)
INITIAL = dict(version=0, effective_ms=None, halted=False, limits=DEFAULTS, history=[])


class RiskPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.data = report(candles(90))
        self.now = datetime.fromisoformat(self.data["asof"]).timestamp()
        self.restart()
        user, self.cookie = self.accounts.handle({"action": "create"}, "", None)
        self.owner = user["id"]
        self.code = user["code"]
        self.version = 0
        # Run all calculators on real inputs in process during repeated rounds.
        def local(frozen, compute=calculate, names=None):
            return first_round(frozen, compute, names)
        self.enterContext(patch("agents.analysis_team_session.first_round", new=local))

    def restart(self):
        self.accounts = Accounts(self.folder, "https://preview.example", clock=lambda: self.now)
        self.store = DeskStore(self.accounts)

    def report(self):
        return self.data

    def view(self):
        return self.store.handle(self.cookie, {"action": "view"}, None)

    def command(self, action, **changes):
        body = dict(action=action, expected=self.version, request_id=f"{self.version+1:032x}", owner=self.owner)
        if action in ("research", "review", "revise"):
            body.update(agent="ALL", source="BYBIT", close_ms=self.data["market"]["close_ms"])
        return dict(body, **changes)

    def send(self, action, **changes):
        # Emergency stop and tightening limits must work during data outages.
        read = None if action in ("risk_stop", "risk_set") else self.report
        result = self.store.handle(self.cookie, self.command(action, **changes), read)
        self.version += 1
        self.assertEqual(result["version"], self.version)
        self.assertFalse(result["orders_enabled"])
        self.assertTrue(result["paper_only"])
        if action.startswith("risk_"):
            risk = result["risk"]
            self.assertEqual(risk["version"], self.version)
            self.assertEqual(risk["effective_ms"], int(self.now * 1000))
            expected = {k: v for k, v in risk.items() if k != "history"}
            self.assertEqual(risk["history"][0], dict(expected, action=action))
        return result

    def test_exact_integer_limits_allow_tightening_only_and_never_mutate_replay_policy(self):
        self.assertEqual(self.view()["risk"], INITIAL)
        policy = deepcopy(POLICY)
        for key, maximum in DEFAULTS.items():
            for value in (True, 1.0, "1", None, 0, -1, maximum+1):
                invalid = self.command("risk_set", limits={**DEFAULTS, key: value})
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "RISK_INVALID"):
                    self.store.handle(self.cookie, invalid, None)
        for body in (self.command("risk_set"), self.command("risk_set", limits={}),
                     self.command("risk_set", limits=dict(DEFAULTS, bypass=True)),
                     self.command("risk_stop", limits=DEFAULTS), self.command("risk_resume", halted=False),
                     self.command("risk_stop", agent="ALL"), self.command("risk_set", source="BYBIT"),
                     self.command("risk_stop", close_ms=1), self.command("risk_stop", expected=True)):
            with self.assertRaises(ValueError):
                self.store.handle(self.cookie, body, None)
        with self.assertRaisesRegex(ValueError, "RISK_UNCHANGED"):
            self.send("risk_set", limits=DEFAULTS)
        self.assertEqual(self.view()["risk"], INITIAL)
        strict = {k: 1 for k in DEFAULTS}
        self.assertEqual(self.send("risk_set", limits=strict)["risk"]["limits"], strict)
        self.assertEqual(self.send("risk_set", limits=DEFAULTS)["risk"]["limits"], DEFAULTS)
        self.assertEqual(POLICY, policy)

    def test_owner_scope_replay_conflicts_and_persistent_stop(self):
        other, token = self.accounts.handle({"action": "create"}, "", None)
        stop = self.command("risk_stop")
        for cookie, body in (("", stop), (token, stop), (self.cookie, dict(stop, owner=other["id"]))):
            with self.assertRaises(PermissionError):
                self.store.handle(cookie, body, None)
        self.assertTrue(self.send("risk_stop")["risk"]["halted"])
        with self.assertRaisesRegex(ValueError, "RISK_UNCHANGED"):
            self.send("risk_stop")
        self.now += .125
        limits = dict(DEFAULTS, daily_bps=90)
        change = self.command("risk_set", limits=limits)
        saved = self.send("risk_set", limits=limits)
        self.assertTrue(saved["risk"]["halted"])
        self.assertEqual(saved["risk"]["limits"], limits)
        self.assertEqual([e["action"] for e in saved["risk"]["history"]], ["risk_set", "risk_stop"])
        self.restart()
        self.assertEqual(self.view(), saved)
        self.assertEqual(self.store.handle(self.cookie, change, None), saved)
        self.assertEqual(self.store.handle(self.cookie, stop, None), saved)
        for collision in (dict(change, limits=DEFAULTS), dict(change, expected=2),
                          dict(change, request_id="f"*32)):
            with self.assertRaises(OverflowError):
                self.store.handle(self.cookie, collision, None)
        self.assertEqual(self.view(), saved)
        self.assertEqual(self.store.handle(token, {"action": "view"}, None)["risk"], INITIAL)
        self.now += SESSION_TTL
        with self.assertRaises(PermissionError):
            self.store.handle(self.cookie, change, None)

    def test_history_is_newest_first_bounded_and_does_not_truncate_the_journal(self):
        for value in range(1, 23):
            self.now += .125
            self.send("risk_set", limits=dict(DEFAULTS, daily_bps=value))
        self.restart()
        history = self.view()["risk"]["history"]
        self.assertEqual([e["version"] for e in history], list(range(22, 2, -1)))
        self.assertEqual([e["limits"]["daily_bps"] for e in history], list(range(22, 2, -1)))
        events = self.store.journal.read(self.cookie, self.owner)
        self.assertEqual(len(events), 22)
        self.assertEqual([e["effective_ms"] for e in history], [e["created_ms"] for e in reversed(events[-20:])])

    def test_resume_requires_reconciled_current_paper_book_and_no_latched_stops(self):
        with self.assertRaisesRegex(ValueError, "RISK_UNCHANGED"):
            self.send("risk_resume")
        stopped = self.send("risk_stop")
        request = self.command("risk_resume")
        bad = deepcopy(self.data)
        bad["observations"]["bybit"]["ledger"]["equity"] += 1
        # A recovered mark can be above both floors with the latched stops still set.
        shock = candles(90)
        shock[55].update(low=30., close=30.)
        latched = report(shock)
        ledger = latched["observations"]["bybit"]["ledger"]
        self.assertTrue(ledger["levels"]["daily_stopped"] and ledger["levels"]["drawdown_halted"])
        self.assertGreater(ledger["equity"], ledger["levels"]["daily_floor"])
        held = candles(90)
        held[-2]["volume"] = 2000.
        for invalid in (dict(self.data, status="HISTORY"), dict(self.data, status="DELAYED"),
                        dict(self.data, source="CSV"), dict(self.data, symbol="ETHUSDT"),
                        dict(self.data, orders_enabled=True), dict(self.data, observations={}),
                        bad, report(held)):
            with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
                self.store.handle(self.cookie, request, lambda: invalid)
        self.assertEqual(self.view(), stopped)
        resumed = self.send("risk_resume")
        self.assertFalse(resumed["risk"]["halted"])
        clearance = self.store.journal.read(self.cookie, self.owner)[-1]["data"]
        self.assertEqual(clearance["policy_version"], stopped["risk"]["version"])
        self.assertEqual(clearance["close_ms"], self.data["market"]["close_ms"])
        self.assertEqual(len(set(clearance["evidence"])), 2)
        for reference in clearance["evidence"]:
            self.assertRegex(reference, r"^[0-9a-f]{64}$")
        self.assertEqual(self.store.handle(self.cookie, request, None), resumed)
        # A late retry must not lift a later emergency stop.
        again = self.send("risk_stop")
        self.assertEqual(self.store.handle(self.cookie, request, None), again)
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.store.handle(self.cookie, self.command("risk_resume"), lambda: latched)
        self.assertEqual(self.view()["risk"]["history"][0]["reason"], "DAILY_STOP")

    def test_resume_refuses_contradictory_chart_receipts_without_clearing_the_stop(self):
        stopped = self.send("risk_stop")
        view = self.data["observations"]["bybit"]
        for change in (dict(differences=1), dict(differences=False), dict(differences=0.0),
                       dict(fields=[]), dict(first_close_ms=view["close_ms"])):
            with self.subTest(change=change):
                view["chart_check"] = dict(status="MATCHED", **change)
                with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
                    self.send("risk_resume")
                self.assertEqual(self.view(), stopped)
        view["chart_check"] = dict(status="MATCHED", differences=0)
        self.assertFalse(self.send("risk_resume")["risk"]["halted"])

    def test_expired_slot_and_concurrent_tightening_cannot_reuse_clearance(self):
        self.send("risk_stop")
        pending = self.command("risk_resume")
        limits = dict(DEFAULTS, exposure_bps=1)

        def update_during_check():
            self.send("risk_set", limits=limits, request_id="f"*32)
            return self.report()

        with self.assertRaises(OverflowError):
            self.store.handle(self.cookie, pending, update_during_check)
        current = self.view()["risk"]
        self.assertTrue(current["halted"])
        self.assertEqual(current["limits"], limits)
        self.send("risk_set", limits=DEFAULTS)
        self.now = (self.data["market"]["close_ms"] + INTERVAL_MS) / 1000
        # The last snapshot still claims CURRENT, but its entire slot has ended.
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")
        self.assertTrue(self.view()["risk"]["halted"])

    def test_all_five_stricter_limits_can_independently_prevent_resume(self):
        bars = candles(90)
        bars[55].update(close=105., low=104.9)
        bars[56].update(open=105., low=104.95)
        self.data = report(bars)
        # Modest realized loss. Default drawdown and daily floors did not latch.
        self.send("risk_stop")
        self.assertFalse(self.send("risk_resume")["risk"]["halted"])
        self.send("risk_stop")
        for key in ("exposure_bps", "participation_bps", "volatility_bps", "drawdown_bps", "daily_bps"):
            with self.subTest(key=key):
                self.send("risk_set", limits={**DEFAULTS, key: 1})
                with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
                    self.send("risk_resume")
                blocked = self.view()
                self.assertTrue(blocked["risk"]["halted"])
                if key in ("drawdown_bps", "daily_bps"):
                    self.assertEqual(blocked["risk"]["history"][0]["action"], "risk_trip")
                    self.assertEqual(blocked["version"], self.version+1)
                    self.version = blocked["version"]
        self.send("risk_set", limits=DEFAULTS)
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")

    def test_denial_at_clearance_persists_daily_stop_and_has_idempotent_receipt(self):
        self.data = self._loss()
        self.send("risk_set", limits=dict(DEFAULTS, daily_bps=10))
        self.send("risk_stop")
        release = self.command("risk_resume")
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.store.handle(self.cookie, release, self.report)
        self.restart()
        stopped = self.view()
        self.assertTrue(stopped["risk"]["halted"])
        self.assertEqual(stopped["risk"]["history"][0]["reason"], "DAILY_STOP")
        self.assertEqual(stopped["version"], 3)
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.store.handle(self.cookie, release, None)
        self.assertEqual(stopped, self.view())
        self.version = stopped["version"]
        self.send("risk_set", limits=DEFAULTS)
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")
        self.assertTrue(self.view()["risk"]["halted"])

    def test_same_close_risk_change_invalidates_review_but_preserves_initial(self):
        saved = self.send("research")
        self.data["observations"]["bybit"]["ledger"]["levels"]["daily_stopped"] = True
        with self.assertRaisesRegex(ValueError, "RESEARCH_LEDGER_CHANGED"):
            self.send("review")
        self.assertEqual(saved, self.view())
        self.assertTrue(self.send("research")["risk"]["halted"])
        self.assertEqual(self.send("review")["team"]["review"]["decision"], "HALTED")

    def _loss(self):
        bars = candles(90)
        bars[55].update(close=105., low=104.9)
        bars[56].update(open=105., low=104.95)
        data = report(bars)
        levels = data["observations"]["bybit"]["ledger"]["levels"]
        self.assertFalse(levels["daily_stopped"] or levels["drawdown_halted"])
        self.assertLess(levels["day_pnl"], -10.)
        return data

    def test_daily_trip_precedes_review_and_survives_relaxation_and_restart(self):
        self.data = self._loss()
        self.send("risk_set", limits=dict(DEFAULTS, daily_bps=10))
        initial = self.send("research")
        self.assertTrue(initial["risk"]["halted"])
        self.assertEqual(initial["risk"]["history"][0]["reason"], "DAILY_STOP")
        self.assertEqual(initial["team"]["policy_version"], 1)
        self.assertEqual(initial["team"]["trip_version"], 2)
        self.restart()
        self.assertEqual(initial, self.view())
        decision = self.send("review")["team"]["review"]
        self.assertEqual(decision["decision"], "HALTED")
        self.assertIn("일일 손실", decision["reason"])
        self.send("risk_set", limits=DEFAULTS)
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")
        # The next UTC day still needs a new, expressly authorized release.
        bars = candles(90)
        for bar in bars:
            bar["timestamp_ms"] += 86_400_000
        self.data = report(bars)
        self.now += 86400
        with self.assertRaises(PermissionError):
            self.view()
        _, self.cookie = self.accounts.handle({"action": "login", "code": self.code}, "", None)
        self.assertTrue(self.view()["risk"]["halted"])
        self.assertFalse(self.send("risk_resume")["risk"]["halted"])

    def test_personal_drawdown_does_not_clear_when_the_owner_changes_limits(self):
        self.data = self._loss()
        self.send("risk_set", limits=dict(DEFAULTS, drawdown_bps=10))
        stopped = self.send("research")
        self.assertEqual(stopped["risk"]["history"][0]["reason"], "DRAWDOWN_HALT")
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")
        self.assertTrue(self.send("risk_set", limits=DEFAULTS)["risk"]["halted"])
        with self.assertRaisesRegex(ValueError, "RISK_RESEARCH_STALE"):
            self.send("review")
        self.assertFalse(self.send("risk_resume")["risk"]["halted"])

    def test_no_current_evidence_from_before_the_latest_policy_change(self):
        self.now += 1
        self.send("risk_stop")
        with self.assertRaisesRegex(ValueError, "RISK_REPORT_STALE"):
            self.send("research")
        with self.assertRaisesRegex(ValueError, "RISK_RESUME_BLOCKED"):
            self.send("risk_resume")
        stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        self.data["asof"] = stamp
        self.data["observations"]["bybit"]["checked"] = stamp
        self.assertFalse(self.send("risk_resume")["risk"]["halted"])
        self.assertEqual(self.send("research")["team"]["policy_version"], 2)

    def test_policy_version_is_the_journal_sequence_and_prevents_stale_review(self):
        initial = self.send("research")["team"]
        self.assertEqual(initial["policy_version"], 0)
        stopped = self.send("risk_stop")
        self.assertEqual(stopped["risk"]["version"], 2)
        self.assertEqual(stopped["team"], initial)
        with self.assertRaisesRegex(ValueError, "RISK_RESEARCH_STALE"):
            self.send("review")
        prior = self.data
        self.data = dict(prior, observations={})
        self.assertEqual(self.send("research")["team"]["policy_version"], 2)
        reviewed = self.send("review")["team"]["review"]
        self.assertEqual(reviewed["decision"], "HALTED")
        self.assertTrue(reviewed["shield_veto"] and reviewed["entry_blocked"])
        self.data = prior
        self.send("risk_resume")
        self.send("research")
        updated = self.send("risk_set", limits=dict(DEFAULTS, exposure_bps=1000))
        with self.assertRaisesRegex(ValueError, "RISK_RESEARCH_STALE"):
            self.send("review")
        fresh = self.send("research")["team"]
        self.assertEqual(fresh["policy_version"], updated["risk"]["version"])
        # The default 10% allocation exceeds a 10% cost cap once costs are included.
        shield = next(row for row in fresh["opinions"] if row["agent"] == "SHIELD")
        self.assertTrue(shield["metrics"]["veto"])
        decision = self.send("review")["team"]["review"]
        self.assertTrue(decision["entry_blocked"] and decision["shield_veto"])
        self.assertFalse(decision["used_for_book"])
        self.assertEqual(self.view()["risk"], updated["risk"])

    def test_concurrent_updates_cannot_both_replace_the_same_version(self):
        commands = [self.command("risk_set", request_id=str(i)*32, limits=dict(DEFAULTS, daily_bps=i))
                    for i in (1, 2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.store.handle, self.cookie, body, None) for body in commands]
        winner, = [job.result() for job in jobs if job.exception() is None]
        self.assertEqual(sum(isinstance(job.exception(), OverflowError) for job in jobs), 1)
        self.assertEqual(self.view(), winner)
        self.assertEqual(len(winner["risk"]["history"]), 1)

    def test_loopback_private_endpoint_reports_safe_errors_and_never_renews_session(self):
        with WorkspaceServer(("127.0.0.1", 0), handler(self, self.accounts)) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
            thread.start()
            try:
                def post(status, body, authenticated=True):
                    headers = {"Origin": self.accounts.origin, "Content-Type": "application/json"}
                    if authenticated:
                        headers["Cookie"] = self.cookie.split(";")[0]
                    with closing(HTTPConnection(*server.server_address, timeout=5)) as client:
                        client.request("POST", "/api/desk", json.dumps(body), headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, status)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        self.assertIsNone(response.getheader("Set-Cookie"))
                        raw = response.read()
                        return json.loads(raw) if raw else None

                stop = self.command("risk_stop")
                self.assertIsNone(post(403, stop, authenticated=False))
                self.assertTrue(post(200, stop)["risk"]["halted"])
                self.assertIsNone(post(409, dict(stop, request_id="e"*32)))
                self.version = 1
                invalid = self.command("risk_set", limits=dict(DEFAULTS, volatility_bps=201))
                self.assertEqual(post(400, invalid), {"reason": "RISK_INVALID"})
                self.data["status"] = "DELAYED"
                self.assertEqual(post(400, self.command("risk_resume")), {"reason": "RISK_RESUME_BLOCKED"})
                self.data["status"] = "CURRENT"
                self.data["observations"]["bybit"]["ledger"]["levels"]["drawdown_halted"] = True
                self.assertEqual(post(400, self.command("risk_resume")),
                                 {"reason": "RISK_RESUME_BLOCKED", "checks": ["DRAWDOWN_HALT"], "recorded": True})
                self.version = 2
                self.data["observations"]["bybit"]["ledger"]["levels"]["drawdown_halted"] = False
                updated = post(200, self.command("risk_resume"))
                self.assertFalse(updated["risk"]["halted"])
                self.assertEqual(updated, post(200, {"action": "view"}))
            finally:
                server.shutdown()
                thread.join(3)
