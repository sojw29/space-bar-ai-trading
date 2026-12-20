from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from agents.paper_room import replay
from agents.paper_room_checks import assess, verify_risk
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode, observe
from agents.paper_room_poll_health import reconcile_polls
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_news_health import partial
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room import candles
    from test_paper_room_news_health import partial
    from test_paper_room_observer import NOW, market, rss


class RiskTraceTests(unittest.TestCase):
    def test_audited_entries_exits_and_delayed_protective_exits(self):
        rows = candles(58)
        rows[55].update(low=80.,close=80.,volume=0)
        steps = replay(rows,trace=True)["timeline"]
        result = verify_risk(steps,rows)
        self.assertEqual(result["buys"],1)
        self.assertEqual(result["sells"],1)
        self.assertEqual(result["rejected"],1)
        self.assertEqual(result["active_guard"],"DAILY_STOP")
        self.assertTrue(verify_risk(steps[:-1],rows[:-1])["exits_pending"])
        steps[2]["next_intent"] = None
        with self.assertRaisesRegex(ValueError,"MISSING_PROTECTIVE_EXIT"):
            verify_risk(steps,rows)

    def test_entry_veto_size_capacity_and_execution_pairing(self):
        rows = candles(68)
        original = replay(rows,trace=True)["timeline"]
        self.assertEqual(verify_risk(original,rows)["sells"],1)
        for field in ("veto","size","volume","missing","exposure","fill_quantity","guard","alignment"):
            with self.subTest(field=field):
                steps = deepcopy(original)
                if field=="veto":
                    steps[0]["meeting"]["analysis"]["commander"]["risk_veto"] = True
                elif field=="size":
                    steps[0]["next_intent"]["quantity"] *= 2
                elif field=="volume":
                    steps[0]["next_intent"]["volume"] *= 2
                elif field=="missing":
                    steps[1]["execution"] = None
                elif field=="exposure":
                    steps[1]["execution"]["fill"]["notional"] = 3000.
                elif field=="fill_quantity":
                    steps[1]["execution"]["fill"]["quantity"] *= 2
                elif field=="guard":
                    steps[1]["guard"] = "DAILY_STOP"
                else:
                    steps[0]["bar_open_ms"] += 300000
                with self.assertRaises(ValueError):
                    verify_risk(steps,rows)

    def test_cash_and_costs_are_recomputed_even_when_position_is_correct(self):
        rows = candles(68)
        original = replay(rows,trace=True)["timeline"]
        for field in ("fee", "reference_price", "fill_price"):
            steps = deepcopy(original)
            steps[1]["execution"]["fill"][field] += 0.01
            with self.assertRaisesRegex(ValueError,"INVALID_PAPER_FILL_COST"):
                verify_risk(steps,rows)
        with self.assertRaisesRegex(ValueError,"INVALID_PAPER_FILL_COST"):
            verify_risk(original,rows,stress=True)
        original[-1]["equity"] += .01
        with self.assertRaisesRegex(ValueError,"PAPER_EQUITY_MISMATCH"):
            verify_risk(original,rows)

    def test_check_each_leg_even_when_total_costs_and_equity_are_unchanged(self):
        rows=candles(68)
        trace=replay(rows,trace=True)["timeline"]
        for index in (1,-1):
            with self.subTest(index=index):
                altered=deepcopy(trace)
                fill=altered[index]["execution"]["fill"]
                fill["spread_cost"]+=.01
                fill["slippage_cost"]-=.01
                with self.assertRaisesRegex(ValueError,"INVALID_PAPER_FILL_COST"):
                    verify_risk(altered,rows)
                altered=deepcopy(trace)
                altered[index]["execution"]["realized_pnl"]+=1
                with self.assertRaisesRegex(ValueError,"PAPER_REALIZED_MISMATCH"):
                    verify_risk(altered,rows)

    def test_no_cash_flow_or_realized_pnl_on_capacity_rejection(self):
        rows=candles(56)
        # Use a liquid signal but a capacity limit below the intended size.
        from unittest.mock import patch
        from agents.paper_room import POLICY
        rows[54]["volume"]=2000.
        with patch.dict(POLICY,max_participation=1e-9):
            result=replay(rows,trace=True)
            steps=result["timeline"]
            self.assertEqual(steps[-1]["execution"]["status"],"CAPACITY_REJECTED")
            checked=verify_risk(steps,rows,summaries=result["summaries"])
            self.assertEqual(checked["rejected"],1)
            self.assertEqual(checked["settlement"]["total"],0.)
            steps[-1]["execution"]["realized_pnl"]=0.
            with self.assertRaisesRegex(ValueError,"UNFILLED_PAPER_PNL"):
                verify_risk(steps,rows)

    def test_verify_every_summary_including_intermediate_marks(self):
        rows=candles(68)
        result=replay(rows,trace=True)
        for field in result["summary"]:
            with self.subTest(field=field):
                summaries=deepcopy(result["summaries"])
                summaries[3][field]+=1
                with self.assertRaisesRegex(ValueError,"PAPER_SUMMARY_MISMATCH"):
                    verify_risk(result["timeline"],rows,summaries=summaries)
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_SUMMARIES"):
            verify_risk(result["timeline"],rows,summaries=result["summaries"][:-1])

    def test_open_entry_cost_is_deferred_until_close_in_both_scenarios(self):
        for stress in (False,True):
            rows=candles(68)
            result=replay(rows,trace=True,stress=stress)
            buy,sell=[ev["fill"] for ev in result["executions"]]
            def check(n):
                return verify_risk(result["timeline"][:n],rows[:54+n],stress=stress,
                                   summaries=result["summaries"][:n])["settlement"]
            entry=check(2)
            self.assertEqual(entry["realized"],0.)
            self.assertAlmostEqual(entry["unrealized"],buy["quantity"]*(rows[55]["close"]-buy["fill_price"])-buy["fee"])
            self.assertAlmostEqual(entry["total"],buy["fee"]+buy["spread_cost"]+buy["slippage_cost"])
            done=check(14)
            self.assertEqual(done["unrealized"],0.)
            self.assertAlmostEqual(done["fees"],buy["fee"]+sell["fee"])
            gross=(sell["reference_price"]-buy["reference_price"])*buy["quantity"]
            self.assertAlmostEqual(done["realized"],gross-done["total"])
            self.assertAlmostEqual(done["realized"],result["summary"]["realized_pnl"])

    def test_fake_capacity_rejection_and_missing_timeout_exit(self):
        rows = candles(68)
        steps = replay(rows,trace=True)["timeline"]
        steps[1]["execution"]["status"] = "CAPACITY_REJECTED"
        del steps[1]["execution"]["fill"]
        with self.assertRaisesRegex(ValueError,"INVALID_PAPER_FILL_STATUS"):
            verify_risk(steps,rows)
        steps = replay(rows,trace=True)["timeline"]
        exit_step = next(s for s in steps if s["reason"] == "TIME_LIMIT")
        exit_step["next_intent"] = None
        with self.assertRaisesRegex(ValueError,"MISSING_PROTECTIVE_EXIT"):
            verify_risk(steps,rows)

    def test_multiple_development_histories_respect_guard_and_capacity(self):
        rows = candles(600)
        for i in range(54,600,17):
            rows[i]["volume"] = 2300.
        for stress in (False,True):
            book = replay(rows,trace=True,stress=stress)
            controls = verify_risk(book["timeline"],rows,stress=stress)
            self.assertEqual(controls["sells"],book["summary"]["closed_trades"])
            self.assertGreater(controls["sells"],1)


class SessionCheckTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Path(root.name)/"room.sqlite"
        self.log = Path(root.name)/"room.jsonl"
        self.first = observe(self.db,provider="bybit",market_fetch=lambda _:market(),
                             news_fetch=rss,clock=lambda:NOW)
        self.write(self.first)

    def write(self,*items):
        self.log.write_text("".join(encode(item)+"\n" for item in items),encoding="utf-8")

    def view(self):
        return snapshot(self.db,clock=NOW.timestamp,poll_log=self.log)

    def test_no_log_or_journal_is_explicit_and_stale_never_counts_as_current(self):
        report = snapshot(self.db,clock=lambda:NOW.timestamp()+300)
        status = report["readiness"]
        self.assertEqual(status["checks"]["market"],"STALE")
        self.assertEqual(status["checks"]["continuity"],"NO_LOG")
        self.assertEqual(status["checks"]["forecasts"],"NO_JOURNAL")
        self.assertIsNone(status["seconds_to_market_day"])
        self.assertFalse(status["unattended_approved"])
        self.assertEqual(status["decision_id"],report["monitor"]["decision_id"])

    def test_same_bar_retry_cannot_invent_news_or_reset_market(self):
        def outage(source):
            raise OSError("offline")
        for i,source in enumerate((outage,rss),1):
            observed = observe(self.db,provider="bybit",market_fetch=lambda _:market(),news_fetch=source,
                               clock=lambda:NOW+timedelta(seconds=i))
            with self.log.open("a",encoding="utf-8") as log:
                log.write(encode(observed)+"\n")
        report = snapshot(self.db,clock=lambda:NOW.timestamp()+2,poll_log=self.log)
        self.assertEqual(report["readiness"]["checks"]["news"],"NO_COVERAGE")
        self.assertEqual(report["poll_health"]["uninterrupted_seconds"],2)
        self.assertEqual(report["poll_health"]["news_covered_seconds"],0)
        self.assertEqual(report["poll_health"]["news_covered_bars"],0)

    def test_recovery_starts_new_streak_and_partial_news_restarts_independently(self):
        entries = [self.first,{"error":"STALE_MARKET","poll_utc":(NOW+timedelta(seconds=5)).isoformat(),
                               "orders_enabled":False,"strategy_approved":False}]
        digests = [sha256(encode(self.first["snapshot"]).encode()).hexdigest()]
        for i in range(1,290):
            entry = deepcopy(self.first)
            row = entry["snapshot"]
            row["bar_open_ms"] += 300000*i
            row["observed_at_utc"] = entry["poll_utc"] = (NOW+timedelta(minutes=5*i)).isoformat()
            if i==2:
                entry["news_status"] = row["news"]["sources"] = {
                    "coindesk":{"status":"UNAVAILABLE"},"cointelegraph":{"status":"INVALID"}}
            entries.append(entry)
            digests.append(sha256(encode(row).encode()).hexdigest())
        self.write(*entries)
        status = reconcile_polls(self.log,digests)
        self.assertTrue(status["uninterrupted_day"])
        self.assertEqual(status["uninterrupted_bars"],289)
        self.assertEqual(status["failures"],1)
        self.assertFalse(status["news_covered_day"])
        self.assertEqual(status["news_covered_bars"],287)
        self.assertEqual(status["news_covered_seconds"],286*300)

    def test_backup_visible_while_primary_outage_is_retained(self):
        now = NOW + timedelta(minutes=5)
        second = observe(self.db,provider="bybit",market_fetch=lambda _:market(1),
                         news_fetch=partial,clock=lambda:now)
        self.write(self.first,second)
        report = snapshot(self.db,clock=now.timestamp,poll_log=self.log)
        self.assertEqual(report["readiness"]["checks"]["news"],"BACKUP")
        self.assertEqual(report["poll_health"]["news_covered_bars"],2)
        self.assertEqual(report["poll_health"]["degraded_news_polls"],1)

    def test_historical_or_cross_venue_evidence_never_satisfies_future_condition(self):
        report = self.view()
        trial = {"source":report["source"],"timing":"HISTORICAL","screen":"REVIEW_REQUIRED",
                 "plan_sha256":"a"*64,"capture_sha256":"b"*64}
        self.assertEqual(assess(report,trial)["checks"]["strategy"],"HISTORICAL_ONLY")
        trial.update(source="OKX_USDT_PERPETUAL_5M")
        self.assertEqual(assess(report,trial)["checks"]["strategy"],"WRONG_VENUE")
        trial.update(source=report["source"],timing="FUTURE_TEST_WINDOW",screen="BLOCKED")
        self.assertEqual(assess(report,trial)["checks"]["strategy"],"BLOCKED")
        report["orders_enabled"] = True
        with self.assertRaisesRegex(ValueError,"UNSAFE_ROOM_REPORT"):
            assess(report,trial)

    def test_all_local_evidence_still_cannot_approve_automatic_operation(self):
        report = self.view()
        report["poll_health"].update(uninterrupted_day=True,news_covered_day=True,
                                     uninterrupted_seconds=86400,news_covered_seconds=86400)
        report["monitor"]["forward_votes"] = {
            "status":"VERIFIED","expired":False,"gap":0,"missing":0,"pending":0,
            "latest_bar_open_ms":report["monitor"]["latest"]["bar_open_ms"],
            "recorded":50,"matured":6, "agents":{n:{"scored":6} for n in ("ATLAS","ORBIT","ECHO")}}
        trial = {"source":report["source"],"timing":"FUTURE_TEST_WINDOW","screen":"REVIEW_REQUIRED",
                 "plan_sha256":"a"*64,"capture_sha256":"b"*64}
        self.assertEqual(assess(report,trial)["outstanding"],["execution"])
        report["monitor"]["forward_votes"]["delayed"] = {
            "market_gaps":0, "missing_records":0, "awaiting_record":0, "screen":"REVIEW_REQUIRED",
            "scenarios":{key:{"reviewed":{"failures":[]},"control_blockers":[]}
                         for key in ("base","double_cost")}}
        control = report["monitor"]["forward_votes"]["delayed"]["scenarios"]["double_cost"]
        for reason,status in (("LOW_SAMPLE","LOW_SAMPLE"),("REJECTED_FILL","CONTROL_BLOCKED")):
            control["control_blockers"] = [reason]
            blocked = assess(report,trial)
            self.assertEqual(blocked["checks"]["execution"],status)
            self.assertEqual(blocked["outstanding"],["execution"])
            self.assertEqual(blocked["evidence_screen"],"BLOCKED")
        control["control_blockers"] = []
        result = assess(report,trial)
        self.assertEqual(result["evidence_screen"],"REVIEW_REQUIRED")
        self.assertEqual(result["outstanding"],[])
        self.assertFalse(result["orders_enabled"])
        self.assertFalse(result["unattended_approved"])
        self.assertFalse(result["live_trading_approved"])
        self.assertIn("INDEPENDENT_EDGE",result["unverified"])
