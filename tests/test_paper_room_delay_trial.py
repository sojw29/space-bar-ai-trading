"""Supplemental, offline checks for the registered daily delay study."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agents import paper_room_delay_trial as delay
from agents import paper_room_trial as trial
from agents import paper_room_monitor as monitor

if __package__:
    from .test_paper_room_trial import page, stamp
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_trial import page, stamp
    from test_paper_room_observer import NOW, market, rss


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.plan,self.extra,self.archive = (Path(temp.name)/name for name in ("plan","extra","archive"))
        with patch.object(trial,"_now_ms",return_value=stamp("2024-09-01")):
            self.digest = trial.register(self.plan,"2024-09-08")
        self.args = (self.plan,self.digest,self.extra)

    def register(self):
        with patch.object(trial,"_now_ms",return_value=stamp("2024-09-07")):
            return delay.register(*self.args)

    def test_workspace_replay_still_uses_registered_meeting_and_model_sources(self):
        # The full historical protocol runs on its pinned revision. Guard
        # the shared meeting and model paths used by analysis_evaluation.
        root = Path(__file__).resolve().parents[1]/"docs"/"paper_room_trials"
        for filename in ("historical-2026-09.json","forward-2026-12.json"):
            parent = json.loads((root/filename).read_bytes())
            extra = json.loads((root/"delayed"/filename).read_bytes())
            sources = {**parent["source_sha256"],**extra["additional_source_sha256"]}
            for name in ("paper_room","multi_agent_v26","paper_room_advisors","paper_room_daily",
                         "paper_room_delayed","paper_room_minutes","paper_room_rule_evidence","paper_room_scoring"):
                with self.subTest(plan=filename,module=name):
                    raw = Path(delay.__file__).with_name(name+".py").read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(),sources[name])

    def test_late_registration_is_never_future_and_no_overwrite(self):
        for day in ("2024-09-08","2024-09-20","2024-09-29"):
            with patch.object(trial,"_now_ms",return_value=stamp(day)),self.assertRaisesRegex(
                    ValueError,"LATE_DELAY_REGISTRATION"):
                delay.register(*self.args)
        self.assertFalse(self.extra.exists())
        pinned = self.register()
        with self.assertRaises(FileExistsError):
            self.register()
        self.assertEqual(sha256(self.extra.read_bytes()).hexdigest(),pinned)
        self.assertEqual(sha256(self.plan.read_bytes()).hexdigest(),self.digest)

    def test_early_scoring_and_any_source_or_gate_drift_fail_before_simulation(self):
        digest = self.register()
        args = (*self.args,digest,self.archive,"0"*64)
        with patch.object(delay,"historical",side_effect=AssertionError),patch("socket.socket",side_effect=AssertionError):
            with patch.object(trial,"_now_ms",return_value=stamp("2024-09-29")-1),self.assertRaisesRegex(
                    ValueError,"TRIAL_NOT_FINISHED"):
                delay.score(*args)
            with patch.dict(trial.POLICY,fee_bps=0),self.assertRaisesRegex(ValueError,"TRIAL_PROTOCOL_CHANGED"):
                delay.score(*args)
            saved = json.loads(self.extra.read_bytes())
            for field,value in (("additional_source_sha256",{}),("minimum_total_trades",1),
                                ("fill_offset_bars",1),("plan_sha256","f"*64),
                                ("require_all_traders_all_offsets",[0])):
                raw = trial._json(dict(saved,**{field:value}))
                self.extra.write_bytes(raw)
                with self.assertRaisesRegex(ValueError,"ARTIFACT_DIGEST_MISMATCH"):
                    delay.score(*args)
                with self.assertRaisesRegex(ValueError,"DELAY_PROTOCOL_CHANGED"):
                    delay.score(*self.args,sha256(raw).hexdigest(),self.archive,"0"*64)

    def test_monitor_rejects_missing_parent_or_unfinished_study_before_reading_a_book(self):
        digest = self.register()
        args = ["monitor","book","--delay-supplement",str(self.extra),digest,"--check"]
        parent = ["--trial",str(self.plan),self.digest,str(self.archive),"f"*64]
        for argv in (args,args+parent):
            with patch("sys.argv",argv),patch("sys.stderr"),patch.object(monitor,"snapshot",
                    side_effect=AssertionError),patch.object(trial,"_now_ms",return_value=stamp("2024-09-10")), \
                    self.assertRaises(SystemExit) as error:
                monitor.main()
            self.assertEqual(error.exception.code,2)

    def test_full_offline_replay_uses_the_same_21_fits_and_never_approves(self):
        digest = self.register()
        def liquid_page(start,end):
            # The parent fixture's 20 BTC volume rejects a 10 BTC position
            # at 1% participation. Exercise the settled comparison here.
            payload = json.loads(page(start,end))
            for row in payload["result"]["list"]:
                row[5:7] = ["2000","202000"]
            return json.dumps(payload).encode()

        with patch("socket.socket",side_effect=AssertionError):
            archive = trial.capture(self.plan,self.digest,self.archive,fetch=liquid_page)
            report = delay.score(*self.args,digest,self.archive,archive)
        self.assertEqual(report["timing"],"FUTURE_TEST_WINDOW")
        self.assertEqual(report["screen"],"BLOCKED")
        self.assertIn("ORIGINAL_TRIAL_BLOCKED",report["failures"])
        self.assertIn("CONTINUOUS_BLOCKED",report["failures"])
        self.assertEqual(report["capture_sha256"],archive)
        self.assertEqual(report["supplement_sha256"],digest)
        self.assertTrue(report["paper_only"])
        for key in ("orders_enabled","live_trading_approved","strategy_approved","validated_edge",
                    "independent_oos_verified","observed_forecasts","unattended_approved"):
            self.assertFalse(report[key])
        full = report["continuous"]
        self.assertEqual(len(full["fit_digests"]),21)
        self.assertEqual(len(report["weeks"]),3)
        self.assertEqual([d for w in report["weeks"] for d in w["fit_digests"]],full["fit_digests"])
        for period in report["weeks"]+[full]:
            for result in period["forecasts"].values():
                self.assertEqual(result["failed_offsets"],list(range(7)))
            for scenario in period["scenarios"].values():
                self.assertEqual(scenario["reviewed"]["closed_trades"],0)
                self.assertIn("LOW_SAMPLE",scenario["reviewed_failures"])
                self.assertEqual(scenario["passive"]["buy_ms"],period["test_first_ms"]+600000)
                self.assertEqual(scenario["passive"]["sell_ms"],period["test_last_ms"])
        with self.assertRaisesRegex(ValueError,"ARTIFACT_DIGEST_MISMATCH"):
            delay.score(*self.args,digest,self.archive,"0"*64)

        from agents.paper_room_observer import observe
        db = self.plan.with_name("room.sqlite")
        observe(db,provider="bybit",market_fetch=lambda _:market(),news_fetch=rss,clock=lambda:NOW)
        def read(result):
            return monitor.snapshot(db,trial=result,clock=NOW.timestamp)["readiness"]
        ready = read(report)
        self.assertEqual(ready["checks"]["strategy"],"BLOCKED")
        self.assertEqual(ready["trial"]["delay"]["supplement_sha256"],digest)
        self.assertEqual(len(ready["trial"]["delay"]["periods"]),4)
        self.assertNotIn("fit_digests",json.dumps(ready))
        other = read(dict(report,source="OKX_USDT_PERPETUAL_5M"))
        self.assertEqual(other["checks"]["strategy"],"WRONG_VENUE")
        self.assertEqual(other["trial"]["delay"]["periods"],[])
        for drift in (dict(orders_enabled=True),dict(screen="REVIEW_REQUIRED"),dict(observed_forecasts=True)):
            with self.assertRaisesRegex(ValueError,"UNSAFE_DELAY_TRIAL"):
                read(dict(report,**drift))


class ControlTests(unittest.TestCase):
    def test_passive_uses_signal_volume_and_delayed_prices_in_both_cost_cases(self):
        bars = [dict(open=100.,close=100.,volume=0.,timestamp_ms=i*300000) for i in range(10)]
        bars[0]["volume"] = bars[-3]["volume"] = 1000.
        bars[2]["open"],bars[-1]["open"] = 101.,110.
        for stress,multiplier in ((False,1),(True,2)):
            result = delay._passive(bars,stress)
            impact,fee = .0004*multiplier,.00055*multiplier
            pnl = 10*(110*(1-impact)*(1-fee)-101*(1+impact)*(1+fee))
            self.assertAlmostEqual(result["return_pct"],pnl/100,places=12)
        for i,reason in ((0,"BUY_CAPACITY_REJECTED"),(-3,"SELL_CAPACITY_REJECTED")):
            bars[i]["volume"] = 999.
            self.assertEqual(delay._passive(bars,False),dict(status=reason,return_pct=None))
            bars[i]["volume"] = 1000.
        bars[2]["open"] = 200.
        self.assertEqual(delay._passive(bars,False)["status"],"EXPOSURE_REJECTED")

    def test_incomplete_or_unfavorable_offsets_cannot_be_selected_away(self):
        grids = []
        for i in range(7):
            n = len(range(i,2016-8,7))
            grids.append(dict(offset_bars=i,windows=n,agents={
                name:dict(scored=n,frequency_minus_model=.001) for name in delay.FEATURES}))
        replay = {"timing_sensitivity":{"grids":grids}}
        grids[0]["agents"]["ATLAS"]["scored"] -= 1
        grids[3]["agents"]["ORBIT"]["frequency_minus_model"] = delay.MARGIN
        grids[6]["agents"]["ORBIT"]["frequency_minus_model"] = -1.
        checks = delay._forecast_checks(replay,2016)
        self.assertEqual(checks["ATLAS"]["failed_offsets"],[0])
        self.assertIsNone(checks["ATLAS"]["gains_by_offset"][0])
        self.assertEqual(checks["ORBIT"]["failed_offsets"],[3,6])
        self.assertEqual(checks["ECHO"]["failed_offsets"],[])
        grids.pop()
        with self.assertRaisesRegex(ValueError,"INCOMPLETE_DELAY_GRIDS"):
            delay._forecast_checks(replay,2016)

    def test_continuous_original_and_each_week_are_required(self):
        periods = [dict(test_first_ms=i,test_last_ms=i+1,fit_digests=[str(i)],failures=[],
                        scenarios={name:{"reviewed":{"closed_trades":34}} for name in trial.SCENARIOS})
                   for i in range(3)]
        full = dict(fit_digests=["0","1","2"],failures=[])
        original = dict(timing="FUTURE_TEST_WINDOW",screen="REVIEW_REQUIRED",walk_forward={
            "folds":[dict(test_first_ms=i,test_last_ms=i+1,training_sha256=str(i)) for i in range(3)]})

        def evaluate():
            with patch.object(delay,"_period",side_effect=[full]+periods):
                return delay._evaluate([],original)

        self.assertEqual(evaluate()["screen"],"REVIEW_REQUIRED")
        original.update(timing="HISTORICAL",screen="BLOCKED")
        full["failures"].append("LOW_SAMPLE")
        periods[1]["failures"].append("UNPROVEN_FORECAST")
        periods[0]["scenarios"]["double_cost"]["reviewed"]["closed_trades"] = 31
        blocked = evaluate()
        self.assertEqual(blocked["screen"],"BLOCKED")
        self.assertCountEqual(blocked["failures"],["HISTORICAL_ONLY","ORIGINAL_TRIAL_BLOCKED",
            "CONTINUOUS_BLOCKED","WEEK_2_BLOCKED","double_cost:LOW_TOTAL_SAMPLE"])
        full["fit_digests"].reverse()
        with self.assertRaisesRegex(ValueError,"INCONSISTENT_DAILY_FITS"):
            evaluate()
        periods[2]["test_last_ms"] += 1
        with self.assertRaisesRegex(ValueError,"UNPAIRED_DELAY_WEEK"):
            evaluate()
