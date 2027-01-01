from base64 import b64encode
from copy import copy
from contextlib import closing
from gzip import decompress
import csv
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from urllib.error import HTTPError, URLError
from ssl import SSLError
from hashlib import sha256
from http.client import HTTPConnection, HTTPResponse, RemoteDisconnected
from io import StringIO
import json
import socket
import subprocess
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from agents.analysis_history import read_desktop_history
from agents.analysis_app import _analysis_response, _response_encoding
from agents.historical_ohlcv_quality_v244 import MAX_BARS, read_history
from agents.paper_room import replay
from agents.analysis_market_waits import MarketWaits
from agents.analysis_news import headline_lists
from agents.analysis_drawdown import drawdown_window
from agents.analysis_folds import chronological_screen
from agents.paper_room_research import evaluate as research
from agents.analysis_app import vote_diagnostics, _RequestInput, chart_studies, compare_venues, model_review, market_view, Research, WorkspaceServer, handler, ASSETS, THREE_FILES, three_assets
from agents.paper_room_advisors import Panel, TRAIN_BARS
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_news import collect_news

if __package__:
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import okx
    from .test_paper_room_news_health import partial as partial_feed
    from .test_paper_room_daily import seed_data
    from .test_paper_room_advisors import history
else:
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import okx
    from test_paper_room_news_health import partial as partial_feed
    from test_paper_room_daily import seed_data
    from test_paper_room_advisors import history


def workspace_seed():
    rows = seed_data()
    rows[-218:] = completed_bars("BTCUSDT",lambda _:market(),now=NOW,strict=True)[:-1]
    return rows


class DesktopHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name)/"BTC_5m.csv"
        self.rows = history(TRAIN_BARS)

    def write(self, rows, *, column="timestamp"):
        with self.file.open("w",newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow([column,"open","high","low","close","volume"])
            for row in rows:
                writer.writerow([row["timestamp_ms"]//1000]+[row[key] for key in ("open","high","low","close","volume")])

    def test_seconds_exactly_match_the_analysis_contract_without_a_file_rewrite(self):
        self.write(self.rows)
        before = self.file.read_bytes()
        bars, total = read_desktop_history(self.file,now=NOW)
        self.assertEqual(total,TRAIN_BARS)
        self.assertEqual(bars,self.rows)
        self.assertEqual(self.file.read_bytes(),before)
        with self.assertRaisesRegex(ValueError,"INVALID_CSV_SCHEMA"):
            read_history(self.file)

    def test_entire_large_export_is_checked_including_prefix_and_window_boundary(self):
        rows = history(MAX_BARS+3)
        self.write(rows)
        bars,total = read_desktop_history(self.file,now=NOW)
        self.assertEqual(total,MAX_BARS+3)
        self.assertEqual(bars,rows[-MAX_BARS:])
        for idx,change,reason in [(0,{"volume":-1},"INVALID_CANDLE_VALUE"),
                                  (MAX_BARS,{"timestamp_ms":rows[MAX_BARS-1]["timestamp_ms"]},"NONCONTIGUOUS"),
                                  (-1,{"high":float("nan")},"NONFINITE")]:
            with self.subTest(idx=idx):
                invalid = rows.copy()
                invalid[idx] = dict(invalid[idx],**change)
                self.write(invalid)
                with self.assertRaisesRegex(ValueError,reason):
                    read_desktop_history(self.file,now=NOW)

    def test_bad_headers_mixed_units_incomplete_and_unclosed_inputs_do_not_pass(self):
        self.write(self.rows)
        raw = self.file.read_text()
        stamp = str(self.rows[-1]["timestamp_ms"]//1000)
        for content,reason in [(raw.replace("timestamp","timestamp_ms"),"INVALID_DESKTOP_CSV_SCHEMA"),
                               (raw.replace("volume","open"),"INVALID_DESKTOP_CSV_SCHEMA"),
                               (raw.replace(stamp,stamp+"000"),"EXPECTED_EPOCH_SECONDS"),
                               (raw.replace(stamp,stamp+".5"),"EXPECTED_EPOCH_SECONDS"),
                               (raw+"1,2,3\n","INVALID_CSV_ROW"),
                               (raw.rstrip()+",1\n","INVALID_CSV_ROW"),
                               (raw.rstrip().rsplit("\n",1)[0],"INVALID_HISTORY_LENGTH")]:
            self.file.write_text(content)
            with self.assertRaisesRegex(ValueError,reason):
                read_desktop_history(self.file,now=NOW)
        self.file.write_text(raw)
        now = datetime.fromtimestamp(int(stamp)+299,timezone.utc)
        with self.assertRaisesRegex(ValueError,"UNFINISHED_CANDLE"):
            read_desktop_history(self.file,now=now)
        for name in ["ETH_5m.csv","BTC_1m.csv","SOL_15m.csv"]:
            with self.assertRaisesRegex(ValueError,"EXPECTED_BTC_5M"):
                read_desktop_history(self.file.with_name(name),now=NOW)
        with patch("agents.analysis_history.MAX_ROWS",TRAIN_BARS-1):
            with self.assertRaisesRegex(ValueError,"HISTORY_ROW_LIMIT"):
                read_desktop_history(self.file,now=NOW)
        with patch("agents.analysis_history.file_identity",side_effect=[(1,2,3,4),(1,2,3,5)]):
            with self.assertRaisesRegex(ValueError,"DESKTOP_HISTORY_CHANGED"):
                read_desktop_history(self.file,now=NOW)

    def test_desktop_mode_never_falls_back_to_public_or_combines_history_inputs(self):
        from agents.analysis_app import main
        for args in [["--public"],["--history","other.csv"],["--compare-okx"],["--training-btc","other.csv"]]:
            with patch("sys.argv",["app","--desktop-history",str(self.file),*args]), \
                    patch("sys.stderr"), patch("agents.analysis_app.WorkspaceServer") as server:
                with self.assertRaises(SystemExit) as exc:
                    main()
                self.assertEqual(exc.exception.code,2)
                server.assert_not_called()

    def test_workspace_desktop_mode_reconciles_both_cost_scenarios(self):
        from agents.analysis_app import main
        self.write(self.rows)
        with patch("sys.argv",["app","--desktop-history",str(self.file)]), \
                patch("agents.analysis_app.WorkspaceServer") as server, \
                patch("agents.analysis_app.handler") as serve, \
                patch("agents.analysis_app.fetch_public",side_effect=AssertionError("offline")):
            main()
            self.assertEqual(server.call_args.args[0],("127.0.0.1",3000))
            app = serve.call_args.args[0]
            report = app.report()
        self.assertEqual(report["history"]["desktop"],dict(input_bars=TRAIN_BARS,excluded_bars=0,timestamp_unit="seconds"))
        self.assertEqual(report["status"],"HISTORY")
        self.assertFalse(report["orders_enabled"] or report["validated_edge"])
        self.assertNotIn(str(self.file),json.dumps(report))
        self.assertEqual(report["market"],market_view(self.rows))
        self.assertEqual([t["summary"] for t in app.trials],
                         [replay(self.rows,stress=cost)["summary"] for cost in (False,True)])


class DrawdownTests(unittest.TestCase):
    def trial(self, values, pct):
        return dict(summary=dict(max_drawdown_pct=pct),
                    summaries=[dict(marked_equity=v,realized_pnl=0) for v in values],
                    timeline=[dict(bar_open_ms=i*300000,execution=None) for i in range(len(values))])

    def test_flat_and_increasing_series_have_no_decline(self):
        for values in ([10000], [10000,10000], [10000,10100,10200]):
            self.assertIsNone(drawdown_window(self.trial(values,0)))

    def test_equal_highs_repeated_bottom_exact_recovery_and_later_tie(self):
        trial = self.trial([10000,10000,9800,9800,9999,10000,9800],2)
        window = drawdown_window(trial)
        self.assertEqual(window["peak_close_ms"],600000)
        self.assertEqual(window["trough_close_ms"],900000)
        self.assertEqual(window["recovery_close_ms"],1800000)
        self.assertEqual(window["observed_bars"],4)
        self.assertEqual(window["decline_bars"],1)

    def test_relative_drop_and_unrecovered_tail_include_only_intervening_fills(self):
        trial = self.trial([10000,9800,12000,11780,13000,12900,12675,12995],2.5)
        steps = trial["timeline"]
        steps[4]["execution"] = dict(status="EXPOSURE_REJECTED")
        steps[5]["execution"] = dict(status="CAPACITY_REJECTED")
        steps[6]["execution"] = dict(status="FILLED",realized_pnl=-300,
                                      fill=dict(fee=1,spread_cost=.2,slippage_cost=.6))
        trial["summaries"][6]["realized_pnl"] = -300
        steps[7]["execution"] = dict(status="FILLED",realized_pnl=0,
                                      fill=dict(fee=9,spread_cost=2,slippage_cost=6))
        window = drawdown_window(trial)
        self.assertIsNone(window["recovery_close_ms"])
        self.assertEqual((window["decline_bars"],window["observed_bars"]),(2,3))
        self.assertEqual((window["peak_equity"],window["trough_equity"]),(13000,12675))
        self.assertEqual((window["change"],window["realized_change"],window["unrealized_change"]),
                         (-325,-300,-25))
        self.assertEqual((window["fills"],window["rejections"]),(1,1))
        self.assertAlmostEqual(window["costs"]["total"],1.8)

    def test_prefer_larger_percentage_to_larger_absolute_loss(self):
        trial = self.trial([10000,9700,12000,11650],3)
        window = drawdown_window(trial)
        self.assertEqual(window["trough_equity"],9700)
        self.assertEqual(window["recovery_close_ms"],900000)
        trial["summary"]["max_drawdown_pct"] = 2.9
        with self.assertRaisesRegex(ValueError,"DRAWDOWN_MISMATCH"):
            drawdown_window(trial)
        trial["summary"]["max_drawdown_pct"] = 3
        trial["summaries"][1]["realized_pnl"] = -300
        with self.assertRaisesRegex(ValueError,"DRAWDOWN_SETTLEMENT_MISMATCH"):
            drawdown_window(trial)


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: NOW)

    def setUp(self):
        self.now = NOW
        self.app = copy(self.archive)
        self.app.clock = lambda:self.now
        self.app.failed = set()
        self.app.market_waits = MarketWaits()
        self.app.chart_incidents = {}
        self.app.news_deadlines = {}
        self.app.pending = set()
        self.app.deferred = {}
        self.app.late_receipts = {}
        self.app.next_attempt = dict(market=0, news=0, reference=0)

    def update(self, raw):
        with patch("agents.analysis_app.fetch_public", return_value=raw) as read:
            self.app.update("market")
            read.assert_called_once_with("BTCUSDT","bybit")

    def daily_slot(self, i):
        self.now = NOW + timedelta(minutes=i*5)
        self.update(market(i))

    def test_daily_uses_only_completed_prior_days_and_matches_journal_fits(self):
        from agents.paper_room_daily import DAY_BARS, DailyModels
        self.app.daily = True
        original = self.app.advisory
        seed = workspace_seed()
        observations = seed[-54:]
        previous = self.app.trial_path
        for i in (0,140,DAY_BARS-1,DAY_BARS,420,2*DAY_BARS-1,2*DAY_BARS):
            self.daily_slot(i)
            rows = completed_bars("BTCUSDT",lambda _:market(i),now=self.now,strict=True)
            last = observations[-1]["timestamp_ms"]
            observations.extend(r for r in rows if r["timestamp_ms"] > last)
            check = self.app.latest["model_check"]
            self.assertEqual(check["status"], "VERIFIED")
            self.assertTrue(check["daily"])
            self.assertFalse(check["used_for_book"])
            self.assertGreater(check["overlap"],0)
            self.assertEqual(len(self.app.training),TRAIN_BARS+1+i%DAY_BARS)
            self.assertLess(check["trained_through_ms"],rows[-1]["timestamp_ms"])
            if i < DAY_BARS:
                self.assertIs(self.app.advisory,original)
            self.assertEqual(self.app.trial_path,previous)
        journal = DailyModels.from_history(seed).bind(observations)
        self.assertEqual(self.app.advisory.panel,journal.active)
        self.assertEqual(self.app.latest["models"]["training_sha256"],journal.active.training_sha256)
        self.assertEqual(list(self.app.training.values()),(seed+observations[54:])[-TRAIN_BARS-1:])
        self.assertNotIn('"weights"',json.dumps(self.app.report()))

    def test_daily_rejects_disconnected_or_changed_history_before_training(self):
        self.app.daily = True
        initial = self.app.training
        changed = market()
        changed["result"]["list"][-1][5] += 1
        with patch("agents.analysis_app.isolated") as run, patch(
                "agents.analysis_app.Advisory.from_history") as fit:
            self.update(changed)
            self.assertEqual(self.app.latest["model_check"]["status"],"UNMATCHED_HISTORY")
            self.daily_slot(218)
            self.assertEqual(self.app.latest["model_check"]["status"],"UNMATCHED_HISTORY")
            self.daily_slot(300)
            self.assertEqual(self.app.latest["model_check"]["status"],"EXPIRED")
            self.assertIsNone(self.app.latest["models"])
            self.assertNotIn("target",self.app.latest["model_check"])
            self.assertEqual(self.app.report()["status"],"CURRENT")
            self.assertIs(self.app.training,initial)
            run.assert_not_called()
            fit.assert_not_called()

    def test_model_target_follows_signal_open_and_keeps_the_publish_time(self):
        from agents.analysis_accounts import snapshot, snapshot_id
        self.now += timedelta(seconds=57,microseconds=123456)
        self.update(market())
        doc = snapshot(self.app.report())
        expected = dict(start_ms=doc["close_ms"],end_ms=doc["close_ms"]+1800000,
                        label_band_pct=.19,checked_utc=self.now.isoformat())
        self.assertEqual(doc["model_check"]["target"],expected)
        self.assertEqual(self.app.latest["checked"],expected["checked_utc"])
        self.now += timedelta(seconds=20)
        later = snapshot(self.app.report())
        self.assertNotEqual(doc["asof"],later["asof"])
        self.assertEqual(snapshot_id(doc),snapshot_id(later))
        changed = dict(doc["model_check"],target=dict(expected,checked_utc=later["asof"]))
        self.assertNotEqual(snapshot_id(doc),snapshot_id(dict(doc,model_check=changed)))
        self.daily_slot(1)
        self.assertEqual(self.app.latest["model_check"]["target"]["start_ms"],doc["close_ms"]+300000)
        self.assertEqual(doc["model_check"]["target"],expected)

    def test_daily_does_not_advance_on_expired_view_or_failed_fit(self):
        self.app.daily = True
        self.daily_slot(125)
        self.daily_slot(287)
        prior, history = self.app.advisory, self.app.training
        with patch("agents.analysis_app.Advisory.from_history",side_effect=ValueError("refit")):
            with self.assertLogs(level="WARNING"):
                self.daily_slot(288)
        self.assertEqual(self.app.latest["model_check"]["status"],"UNVERIFIED")
        self.assertIsNone(self.app.latest["models"])
        self.assertIs(self.app.training,history)
        self.assertIs(self.app.advisory,prior)
        view = self.app.latest
        def expire(*args):
            self.now += timedelta(minutes=5)
            return None, {"status":"UNVERIFIED"}
        with patch("agents.analysis_app.model_review",side_effect=expire):
            with self.assertLogs(level="WARNING"):
                self.daily_slot(289)
        self.assertIs(self.app.training,history)
        self.assertIs(self.app.advisory,prior)
        self.assertIs(self.app.latest,view)
        self.daily_slot(290)
        self.assertIsNot(self.app.advisory,prior)
        self.assertEqual(self.app.latest["model_check"]["status"],"VERIFIED")
        self.assertEqual(len(self.app.training), TRAIN_BARS+3)

    def test_directional_diagnostics_match_each_verified_ballot_and_hide_coefficients(self):
        self.update(market())
        view = self.app.latest
        rows = view["model_check"]["diagnostics"]
        for vote in view["models"]["votes"]:
            scores = vote["probabilities"]
            for side in ("LONG", "SHORT"):
                row = rows[vote["agent"]][side]
                rival = max((k for k in scores if k != side), key=scores.get)
                self.assertEqual(row["rival"], rival)
                self.assertAlmostEqual(row["probability_shortfall_pp"], max(0,50-100*scores[side]))
                self.assertAlmostEqual(row["margin_shortfall_pp"], max(0,10-100*(scores[side]-scores[rival])))
                self.assertEqual(set(row), {"rival", "probability_shortfall_pp", "margin_shortfall_pp",
                                            "bias_for", "feature", "feature_for"})
        self.assertEqual(rows["ATLAS"]["LONG"]["feature"], "sma20_vs_sma50")
        self.assertEqual(rows["ATLAS"]["LONG"]["feature_for"], "SHORT")
        self.assertEqual(rows["ATLAS"]["LONG"]["bias_for"], "LONG")
        self.assertEqual(rows["ORBIT"]["LONG"]["feature"], "volume_ratio_minus_one")
        self.assertEqual(rows["ECHO"]["SHORT"]["feature"], "range_position")
        self.assertGreater(rows["ORBIT"]["LONG"]["margin_shortfall_pp"], 0)
        self.assertEqual(rows["ECHO"]["LONG"]["margin_shortfall_pp"], 0)

    def test_no_invented_driver_for_ties_absent_inputs_or_unreconciled_log_ratio(self):
        self.update(market())
        view = self.app.latest
        panel = self.app.advisory.panel
        stamp = view["bars"][-1]["timestamp_ms"]
        discussion = view["models"]
        from dataclasses import replace
        weights = ((0.,1.,-1.,0.),(0.,0.,0.,0.),(0.,0.,0.,0.))
        tied = replace(panel, models=(replace(panel.models[0],weights=weights),*panel.models[1:]))
        first,second,third = discussion["votes"]
        first.update(features=(1.,1.,0.), probabilities=dict(LONG=1/3,SHORT=1/3,WAIT=1/3))
        second.update(features=None, probabilities=None)
        third.update(probabilities=dict(LONG=.2,SHORT=.1,WAIT=.7))
        rows = vote_diagnostics(tied, stamp, discussion)
        self.assertEqual(rows["ORBIT"], {})
        for name in ("ATLAS","ECHO"):
            for row in rows[name].values():
                self.assertEqual(set(row), {"rival","probability_shortfall_pp","margin_shortfall_pp"})
        self.assertEqual(rows["ATLAS"]["LONG"]["rival"], "SHORT")
        self.assertEqual(rows["ECHO"]["SHORT"]["rival"], "WAIT")

    def test_limits_follow_current_fit_and_reject_impossible_confirmation(self):
        from dataclasses import replace
        panel = self.app.advisory.panel
        def force(choice):
            weights = tuple((10. if k == choice else 0.,0.,0.,0.) for k in range(3))
            fixed = replace(panel,models=tuple(replace(m,weights=weights) for m in panel.models))
            self.app.advisory = replace(self.app.advisory,panel=fixed)
        force(2)
        self.update(market())
        first = self.app.latest["model_check"]
        self.assertEqual(first["limits"]["excluded_consensus"],["LONG","SHORT"])
        force(0)
        self.update(market())
        self.assertEqual(self.app.latest["models"]["decision"],"LONG")
        self.assertEqual(self.app.latest["model_check"]["limits"]["excluded_consensus"],["SHORT"])
        self.assertEqual(first["limits"]["excluded_consensus"],["LONG","SHORT"])
        with patch("agents.analysis_app.joint_vote_limits",return_value=first["limits"]):
            self.update(market())
        self.assertIsNone(self.app.latest["models"])
        self.assertEqual(self.app.latest["model_check"]["status"],"UNVERIFIED")
        self.assertNotIn("limits",self.app.latest["model_check"])
        self.assertNotIn("diagnostics",self.app.latest["model_check"])

    def test_offline_uses_csv_only_and_verifies_both_costs(self):
        with patch("agents.analysis_app.Thread",side_effect=AssertionError("offline")):
            report = self.app.report()
        self.assertEqual(report["status"],"HISTORY")
        self.assertIsNone(report["market"]["models"])
        self.assertFalse(report["orders_enabled"] or report["validated_edge"])
        self.assertEqual(report["trials_path"],"/api/trials/"+sha256(self.app.trial_bytes).hexdigest())
        base, stress = json.loads(self.app.trial_bytes)
        for trial in (base,stress):
            self.assertEqual(trial["checks"]["checked_bars"],TRAIN_BARS-54)
            self.assertEqual(len(trial["equity"]),TRAIN_BARS-54)
            self.assertEqual(trial["equity"][-1],trial["summary"]["marked_equity"])
            window = trial["drawdown"]
            self.assertAlmostEqual(-100*window["change"]/window["peak_equity"],
                                   trial["summary"]["max_drawdown_pct"])
            start,end = window["peak_close_ms"],window["trough_close_ms"]
            attempts = [e for e in trial["executions"] if start <= e["timestamp_ms"] < end]
            self.assertEqual(len(attempts),window["fills"]+window["rejections"])
            self.assertAlmostEqual(window["realized_change"],sum(e.get("realized_pnl",0) for e in attempts))
            self.assertAlmostEqual(window["costs"]["total"],sum(e["fill"][k] for e in attempts if "fill" in e
                                                                  for k in ("fee","spread_cost","slippage_cost")))
        self.assertEqual({k:v*2 for k,v in base["costs"].items()},stress["costs"])

    def test_chronological_screen_matches_fixed_offline_diagnostics_for_both_costs(self):
        book,stress = json.loads(self.app.trial_bytes)
        view = book["research"]
        expected = research(history(TRAIN_BARS))
        self.assertNotIn("research",stress)
        for key in ("screen","failures","minimum_closed_trades_per_fold","input_sha256"):
            self.assertEqual(view[key],expected[key])
        self.assertFalse(view["orders_enabled"] or view["independent_oos_verified"] or view["validated_edge"])
        self.assertEqual(view["screen"],"BLOCKED")
        for shown,original in zip(view["folds"],expected["folds"],strict=True):
            self.assertEqual(shown["first_close_ms"],original["start_ms"]+300000)
            self.assertEqual(shown["last_close_ms"],original["end_ms"]+300000)
            for case in ("base","double_cost"):
                facts = original[case+"_diagnostics"]
                self.assertEqual(shown[case]["summary"],original[case])
                self.assertEqual(shown[case]["passive"],facts["passive"])
                self.assertEqual(shown[case]["wins_erased_by_costs"],facts["closed"]["wins_erased_by_costs"])
                self.assertEqual(shown[case]["gross_closed_pnl"],facts["closed"]["gross_pnl"])
        self.assertIsNone(view["folds"][0]["base"]["passive"]["excess_pct_points"])
        self.assertTrue(view["folds"][0]["base"]["summary"]["open_quantity"])

    def test_uneven_folds_cover_decision_closes_and_ignore_later_price_changes(self):
        from agents.analysis_app import simulation
        rows = history(TRAIN_BARS+2)
        view = chronological_screen(rows,simulation(rows))
        periods = view["folds"]
        self.assertEqual([f["bars"] for f in periods],[654,655,655])
        self.assertEqual(periods[0]["first_close_ms"],rows[54]["timestamp_ms"]+300000)
        self.assertEqual(periods[-1]["last_close_ms"],rows[-1]["timestamp_ms"]+300000)
        for left,right in zip(periods,periods[1:]):
            self.assertEqual(right["first_close_ms"],left["last_close_ms"]+300000)
        for row in rows[-500:]:
            row["volume"]=0.
        changed = chronological_screen(rows,simulation(rows))
        self.assertEqual(changed["folds"][:2],periods[:2])
        self.assertNotEqual(changed["folds"][2],periods[2])
        self.assertNotEqual(changed["input_sha256"],view["input_sha256"])

    def test_inconsistent_or_unsafe_study_cannot_supply_a_screen(self):
        rows = history(TRAIN_BARS)
        original = research(rows)
        malformed = dict(original["folds"][0],bars=2)
        for change in ({"orders_enabled":True},{"validated_edge":True},{"screen":"REVIEW_REQUIRED"},
                       {"folds":original["folds"][:2]},{"folds":[malformed]},
                       {"continuous":dict(original["continuous"],executions=[])}):
            with self.subTest(field=next(iter(change))),patch("agents.analysis_folds.evaluate",
                    return_value=dict(original,**change)), self.assertRaises(ValueError):
                chronological_screen(rows,self.app.trials[0])

    def test_invalid_screen_does_not_replace_the_verified_replays_or_retry_on_read(self):
        with patch("agents.analysis_app.chronological_screen",side_effect=ValueError()) as run, \
                self.assertLogs(level="WARNING"):
            app = Research(history(TRAIN_BARS),clock=lambda:NOW)
        for _ in range(3):
            self.assertFalse(app.report()["orders_enabled"])
        run.assert_called_once()
        base,stress = json.loads(app.trial_bytes)
        self.assertIsNone(base["research"])
        self.assertEqual(base["summary"],self.app.trials[0]["summary"])
        self.assertEqual(stress["summary"],self.app.trials[1]["summary"])

    def test_chart_indicators_have_a_fixed_causal_seed_and_match_the_csv(self):
        bars = history(220)
        study = market_view(bars)["studies"]
        points = study["points"]
        self.assertEqual(study["lookback"], 55)
        self.assertFalse(study["used_for_decisions"])
        self.assertEqual([p["open_ms"] for p in points], [r["timestamp_ms"] for r in bars[-144:]])
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_CHART_WINDOW"):
            chart_studies(bars[-197:])
        self.assertEqual(chart_studies(bars[-200:]), study)
        self.assertEqual(chart_studies(bars[:-1])["points"][1:], points[:-1])
        changed = [dict(row) for row in bars]
        changed[-1].update(close=900., high=900.)
        after = chart_studies(changed)["points"]
        self.assertEqual(points[:-1], after[:-1])
        self.assertNotEqual(points[-1]["rsi14"], after[-1]["rsi14"])
        self.assertNotEqual(points[-1]["atr14"], after[-1]["atr14"])
        self.assertEqual(self.app.archive["studies"], chart_studies(self.app.archive["bars"]))

    def test_chart_range_includes_price_gaps_and_wilder_smoothing(self):
        rows = history(200)
        for i, row in enumerate(rows):
            price = 1000. + i
            row.update(open=price, high=price, low=price, close=price)
        up = chart_studies(rows)["points"]
        self.assertTrue(all(p["rsi14"]==100 and p["atr14"]==1 for p in up))
        price -= 14
        rows[-1].update(open=price, high=price, low=price, close=price)
        last = chart_studies(rows)["points"][-1]
        self.assertAlmostEqual(last["rsi14"], 50)
        self.assertAlmostEqual(last["atr14"], (13 + 13)/14)
        for row in rows:
            row.update(open=100., high=100., low=100., close=100.)
        flat = chart_studies(rows)["points"]
        self.assertTrue(all(p["rsi14"]==50 and p["atr14"]==0 for p in flat))

    def test_corrupt_indicator_cannot_replace_a_valid_complete_view(self):
        self.update(market())
        valid = self.app.latest
        self.now += timedelta(minutes=5)
        for name, value in [("rsi", float("nan")), ("rsi", 101), ("atr", -1), ("atr", float("inf"))]:
            with self.subTest(name=name, value=value), self.assertLogs(level="WARNING"), \
                    patch("agents.analysis_app.calculate_"+name, return_value=value):
                self.update(market(1))
            self.assertIs(self.app.latest, valid)
            self.assertEqual(self.app.report()["status"], "DELAYED")

    def test_strict_completed_bars_and_independent_panel(self):
        self.update(market())
        view = self.app.report()["market"]
        self.assertEqual(len(view["bars"]),200)
        self.assertEqual(view["bars"][-1]["close"],99.9)
        self.assertEqual(view["technical"]["close"],99.9)
        self.assertEqual(len(view["meeting"]["analysis"]["agents"]),6)
        self.assertEqual(len(view["models"]["peer_reviews"]),3)
        self.assertFalse(view["models"]["orders_enabled"])
        self.assertEqual(self.app.report()["status"],"CURRENT")
        self.now += timedelta(minutes=5)
        self.assertEqual(self.app.report()["status"],"DELAYED")
        with self.assertLogs(level="WARNING"):
            self.update(market())
        self.assertIs(self.app.latest,view)
        changed = market(1)
        changed["result"]["list"][2][5] += 1
        with self.assertLogs(level="WARNING"):
            self.update(changed)
        self.assertIs(self.app.latest,view)
        self.assertIn("market",self.app.failed)
        corrected = market(1)
        corrected["result"]["list"][2][5] = 2000
        self.update(corrected)
        self.assertFalse(self.app.failed)
        self.assertEqual(self.app.report()["status"],"CURRENT")

    def test_isolated_review_matches_fixed_panel_and_rechecks_each_vote(self):
        with patch("agents.paper_room_workers.subprocess.run",wraps=subprocess.run) as run:
            self.update(market())
        view = self.app.latest
        self.assertEqual(run.call_count,3)
        for call in run.call_args_list:
            body = json.loads(call.kwargs["input"])
            self.assertEqual(len(body["models"]),1)
            self.assertEqual(len(body["bars"]),55)
            self.assertEqual(call.kwargs["env"],{})
        check = view["model_check"]
        self.assertEqual(check["status"],"VERIFIED")
        self.assertFalse(check["used_for_book"])
        self.assertEqual(check["overlap"],218)
        self.assertEqual(check["limits"]["excluded_consensus"],[])
        self.assertFalse(check["limits"]["used_for_book"])
        meeting = view["meeting"]
        expected = self.app.advisory.panel.discuss(view["bars"][-55:],meeting["verdict"],
                                                    meeting["analysis"]["commander"]["risk_veto"])
        self.assertEqual(view["models"],expected)
        expected["peer_reviews"][1]["support"] = ["ORBIT"]
        with patch.object(Panel,"discuss",return_value=expected):
            self.update(market())
        self.assertIsNone(self.app.latest["models"])
        self.assertEqual(self.app.latest["model_check"]["status"],"UNVERIFIED")
        self.assertEqual(self.app.latest["meeting"],meeting)

    def test_worker_timeout_cannot_create_a_smaller_quorum(self):
        original = subprocess.run
        def fail_one(command,**kwargs):
            if json.loads(kwargs["input"])["models"][0]["name"]=="ORBIT":
                raise subprocess.TimeoutExpired(command,5)
            return original(command,**kwargs)
        with patch("agents.paper_room_workers.subprocess.run",side_effect=fail_one):
            self.update(market())
        report = self.app.report()
        self.assertEqual(report["status"],"CURRENT")
        self.assertIsNone(report["market"]["models"])
        self.assertEqual(report["market"]["model_check"]["status"],"UNVERIFIED")
        self.assertFalse(report["orders_enabled"])

    def test_training_temporal_and_overlap_limits_before_worker_start(self):
        rows = completed_bars("BTCUSDT",lambda _:market(),now=NOW,strict=True)
        meeting = market_view(rows)["meeting"]
        fit = self.app.advisory
        training = self.app.training
        changed = dict(training)
        stamp = rows[0]["timestamp_ms"]
        changed[stamp] = dict(training[stamp],volume=0)
        expired = [dict(r,timestamp_ms=r["timestamp_ms"]+86400000) for r in rows]
        with patch("agents.analysis_app.isolated",side_effect=AssertionError("unexpected inference")):
            for bars,seed,status in [(rows[:-1],training,"AWAITING_BAR"),
                                     (expired,training,"EXPIRED"),
                                     (rows,{},"UNMATCHED_HISTORY"),
                                     (rows,changed,"UNMATCHED_HISTORY")]:
                with self.subTest(status=status):
                    panel,check = model_review(bars,meeting,fit,seed)
                    self.assertIsNone(panel)
                    self.assertEqual(check["status"],status)

    def test_changed_rule_evidence_is_rejected_before_rendering(self):
        rows = completed_bars("BTCUSDT",lambda _:market(),now=NOW,strict=True)
        meeting = market_view(rows)["meeting"]
        meeting["analysis"]["metrics"]["volume_ratio"] = 99.0
        with patch("agents.analysis_app.replay",return_value={"latest":{"meeting":meeting}}):
            with self.assertRaisesRegex(ValueError,"RULE_METRIC_MISMATCH"):
                market_view(rows)

    def test_metadata_quality_and_expired_response_fail_closed(self):
        for cause in ("wrong","gap","expired","future"):
            self.app.clock = lambda:self.now
            raw = market()
            if cause=="wrong":
                raw["result"]["symbol"]="ETHUSDT"
            elif cause=="gap":
                raw["result"]["list"].pop(5)
            elif cause=="future":
                raw["time"]+=1000000
            else:
                self.app.clock = iter([NOW,NOW,NOW+timedelta(minutes=5)]).__next__
            with self.subTest(cause=cause),self.assertLogs(level="WARNING"):
                self.update(raw)
                self.assertIsNone(self.app.latest)
                self.assertEqual(self.app.chart_incidents["bybit"]["reason"],{
                    "wrong":"IDENTITY","gap":"GAP","expired":"WINDOW_CHANGED","future":"CLOCK"}[cause])

    def test_rejected_chart_retains_the_last_window_until_verified_recovery(self):
        self.update(market())
        verified = self.app.latest
        self.now += timedelta(minutes=5)
        first = self.now.isoformat()
        revised = market(1)
        revised["result"]["list"][3][5] += 100
        with self.assertLogs(level="WARNING"):
            self.update(revised)
        before = self.app.report()
        issue = before["chart_incidents"]["bybit"]
        self.assertEqual(issue,dict(status="OPEN",reason="REVISED",attempts=1,
                                   first_attempt=first,last_attempt=first,
                                   retained_close_ms=verified["close_ms"]))
        self.now += timedelta(seconds=35)
        with self.assertLogs(level="WARNING"):
            self.update(market())
        second = self.app.report()
        self.assertEqual(second["status"],"DELAYED")
        self.assertIs(second["market"],verified)
        self.assertEqual(second["chart_incidents"]["bybit"],dict(issue,reason="STALE",
                         attempts=2,last_attempt=self.now.isoformat()))
        self.now += timedelta(seconds=31)
        self.update(market(1))
        restored = self.app.report()["chart_incidents"]["bybit"]
        self.assertEqual(restored,dict(second["chart_incidents"]["bybit"],status="RECOVERED",
                         recovered_at=self.now.isoformat(),recovered_close_ms=verified["close_ms"]+300000))
        self.assertEqual(issue["status"],"OPEN")
        self.assertEqual(issue["attempts"],1)
        self.now += timedelta(minutes=5)
        self.update(market(2))
        self.assertEqual(self.app.report()["chart_incidents"]["bybit"],restored)
        with self.assertLogs(level="WARNING"):
            self.update(dict(retCode=10000))
        latest = self.app.report()["chart_incidents"]["bybit"]
        self.assertEqual(latest["attempts"],1)
        self.assertEqual(latest["reason"],"TIMEOUT")
        self.assertNotIn("recovered_at",latest)

    def test_chart_incidents_are_redacted_and_isolated_by_venue(self):
        self.app.compare_okx=True
        for error,reason in [(URLError(socket.gaierror("private")),"DNS"),
                             (SSLError("private"),"TLS"),(TimeoutError("private"),"TIMEOUT"),
                             (HTTPError("private",403,"private",{},None),"ACCESS_DENIED"),
                             (ValueError("private"),"UNVERIFIED"),
                             (RuntimeError("STALE_MARKET"),"UNVERIFIED")]:
            with patch("agents.analysis_app.fetch_public",side_effect=error),self.assertLogs(level="WARNING"):
                self.app.update("reference")
            data=self.app.report()["chart_incidents"]
            self.assertEqual(set(data),{"okx"})
            self.assertIsNone(data["okx"]["retained_close_ms"])
            self.assertEqual(data["okx"]["reason"],reason)
            self.assertNotIn("private",json.dumps(data))
        self.update(market())
        self.assertEqual(self.app.report()["chart_incidents"],data)
        self.reference(okx(market()["result"]["list"][1:]))
        self.assertEqual(self.app.report()["chart_incidents"]["okx"]["status"],"RECOVERED")

    def test_chart_wait_expiry_alone_does_not_mark_recovery_or_count_an_attempt(self):
        with patch("agents.analysis_app.monotonic",return_value=0) as tick:
            with self.assertLogs(level="WARNING"):
                self.update(dict(retCode=10006))
            first=self.app.report()["chart_incidents"]
            self.assertEqual(first["bybit"]["reason"],"RATE_LIMIT")
            with patch("agents.analysis_app.fetch_public") as read:
                self.app.update("market")
                read.assert_not_called()
            tick.return_value=300
            self.assertFalse(self.app.report()["market_waits"])
            self.assertEqual(self.app.report()["chart_incidents"],first)
            self.update(market())
            self.assertEqual(self.app.report()["chart_incidents"]["bybit"]["status"],"RECOVERED")

    def reference(self, raw):
        self.app.compare_okx = True
        with patch("agents.analysis_app.fetch_public",return_value=raw) as read:
            self.app.update("reference")
            read.assert_called_once_with("BTCUSDT","okx")

    def test_reference_is_opt_in_and_fetches_once_independently(self):
        with self.assertRaisesRegex(ValueError,"PUBLIC_READS_REQUIRED"):
            Research([],compare_okx=True)
        self.assertEqual(self.app.report()["comparison"],{"status":"DISABLED"})
        self.app.public = self.app.compare_okx = True
        with patch("agents.analysis_app.Thread") as worker:
            for _ in range(4):
                self.app.report()
            self.assertEqual(worker.call_count,3)
            self.assertEqual(self.app.pending,{"reference","market","news"})
            self.update(market())
            self.assertEqual(self.app.report()["comparison"]["status"],"PENDING")
            self.reference(okx(market()["result"]["list"][1:]))
            self.app.next_attempt.update(reference=0,market=0)
            self.assertEqual(self.app.report()["comparison"]["status"],"PAIRED")
            self.assertEqual(worker.call_count,3)

    def test_reference_never_substitutes_or_changes_the_primary_analysis(self):
        rows = market()["result"]["list"][1:]
        for i,row in enumerate(rows):
            price = 100+i*.05
            row[1:5] = [price+.01,price+.02,price-.02,price]
        self.reference(okx(rows))
        report = self.app.report()
        self.assertEqual(report["status"],"HISTORY")
        self.assertEqual(report["comparison"],{"status":"PRIMARY_UNAVAILABLE"})
        self.assertIsNone(self.app.reference["models"])
        self.update(market())
        paired = self.app.report()["comparison"]
        self.assertEqual(paired["paired_bars"],200)
        self.assertEqual(paired["reference_close"],100)
        self.assertAlmostEqual(paired["difference_bps"],-10)
        self.assertAlmostEqual(paired["max_absolute_bps"],10000*(1-80/109.95))
        self.assertEqual([v["agent"] for v in paired["vote_differences"]],["ATLAS","ORBIT","ECHO","PULSE"])
        rules = paired["rules"]
        self.assertEqual(rules["bar_open_ms"],paired["close_ms"]-300000)
        self.assertEqual(rules["minimum_changes"],dict(to_reference=[["ATLAS","ORBIT","ECHO","PULSE"]],
                                                      to_primary=[["ATLAS","ORBIT","ECHO"]]))
        self.assertEqual(rules["primary"]["long_votes"],4)
        self.assertEqual(rules["reference"]["short_votes"],3)
        self.assertEqual(rules["indicators"]["primary"]["high20"],99.82)
        self.assertAlmostEqual(rules["indicators"]["reference"]["momentum_pct"],100*(100/100.25-1))
        self.assertNotIn("bars",rules)
        self.assertFalse(paired["used_for_decisions"])
        self.assertEqual(self.app.latest["bars"][-1]["close"],99.9)
        self.assertIs(self.app.report()["market"],self.app.latest)
        self.now += timedelta(minutes=5)
        self.assertEqual(self.app.report()["comparison"],{"status":"PRIMARY_UNAVAILABLE"})
        self.update(market(1))
        self.assertEqual(self.app.report()["comparison"],{"status":"UNAVAILABLE"})

    def test_volume_confirmation_can_change_verdict_with_three_long_votes(self):
        self.update(market())
        rows = market()["result"]["list"][1:]
        rows[0][5] = 1429.999
        self.reference(okx(rows))
        pair = self.app.report()["comparison"]
        self.assertEqual(pair["vote_differences"],[dict(agent="ORBIT",primary="LONG",reference="WAIT")])
        self.assertEqual(pair["reference_review"],"VOLUME_UNCONFIRMED")
        self.assertEqual(pair["reference_volume_ratio"],1.3)  # rounded, below threshold before display
        detail = pair["rules"]
        self.assertEqual(detail["reference"]["long_votes"],3)
        self.assertEqual(detail["indicators"]["reference"],{"open":99.89})
        self.assertEqual(detail["minimum_changes"],dict(to_reference=[["ORBIT"]],to_primary=[["ORBIT"]]))

    def test_identical_votes_can_disagree_on_the_volatility_veto(self):
        self.update(market())
        rows = market()["result"]["list"][1:]
        rows[13][1:5] = [80.,80.1,79.9,80.]
        self.reference(okx(rows))
        pair = self.app.report()["comparison"]
        self.assertEqual(pair["vote_differences"],[])
        self.assertEqual(pair["reference_review"],"VOLATILITY_VETO")
        rules = pair["rules"]
        self.assertTrue(rules["reference"]["risk_veto"])
        self.assertFalse(rules["primary"]["risk_veto"])
        self.assertGreater(rules["indicators"]["reference"]["volatility_pct"],2.)
        self.assertEqual(rules["minimum_changes"],dict(to_reference=[["APEX"]],to_primary=[["APEX"]]))

    def test_different_votes_can_agree_without_a_recount(self):
        self.update(market())
        rows = market()["result"]["list"][1:]
        rows[1][2] = 100.
        self.reference(okx(rows))
        pair = self.app.report()["comparison"]
        self.assertEqual(pair["primary_verdict"],pair["reference_verdict"])
        self.assertEqual(pair["vote_differences"],[dict(agent="ECHO",primary="LONG",reference="WAIT")])
        self.assertEqual(pair["rules"]["indicators"]["reference"]["high20"],100.)
        self.assertEqual(pair["rules"]["minimum_changes"],dict(to_reference=[],to_primary=[]))

    def test_invalid_reference_cannot_replace_prices_or_disclose_stale_comparison(self):
        self.update(market())
        good = okx(market()["result"]["list"][1:])
        for invalid in ("gap","stale","unconfirmed"):
            raw = okx(market()["result"]["list"][1:])
            if invalid=="gap":
                raw["data"].pop(3)
            elif invalid=="stale":
                raw["data"].pop(0)
            else:
                raw["data"][0][-1]="0"
            with self.subTest(invalid=invalid),self.assertLogs(level="WARNING"):
                self.reference(raw)
                self.assertIsNone(self.app.reference)
                report = self.app.report()
                self.assertEqual(report["comparison"],{"status":"UNAVAILABLE"})
                self.assertEqual(report["status"],"CURRENT")
                self.assertFalse(report["orders_enabled"])
        self.reference(good)
        self.assertFalse(self.app.failed)
        previous = self.app.reference
        self.assertEqual(self.app.report()["comparison"]["difference_bps"],0)
        self.assertEqual(self.app.report()["comparison"]["rules"]["indicators"],dict(primary={},reference={}))
        self.now += timedelta(minutes=5)
        self.update(market(1))
        raw = okx(market(1)["result"]["list"][1:])
        raw["data"][1][6] += 1
        with self.assertLogs(level="WARNING"):
            self.reference(raw)
        self.assertIs(self.app.reference,previous)
        self.assertEqual(self.app.report()["comparison"],{"status":"UNAVAILABLE"})
        self.reference(okx(market(1)["result"]["list"][1:]))
        self.assertEqual(self.app.report()["comparison"]["status"],"PAIRED")
        shuffled = dict(self.app.reference,bars=self.app.reference["bars"][::-1])
        with self.assertRaisesRegex(ValueError,"UNALIGNED_CANDLES"):
            compare_venues(self.app.latest,shuffled)
        with self.assertRaisesRegex(ValueError,"UNALIGNED_CANDLES"):
            compare_venues(dict(self.app.latest,close_ms=0),dict(self.app.reference,close_ms=0))

    def news_update(self, fetch):
        with patch("agents.analysis_news.fetch_rss", side_effect=fetch):
            self.app.update("news")
        return self.app.report()

    def test_news_failure_labels_do_not_echo_transport_details(self):
        for error,reason in (
                (HTTPError("secret",403,"private",{},None),"ACCESS_DENIED"),
                (HTTPError("secret",302,"private",{"Location":"sensitive"},None),"REDIRECT"),
                (HTTPError("secret",404,"private",{},None),"HTTP"),
                (HTTPError("secret",502,"private",{},None),"SERVER"),
                (URLError(TimeoutError("private")),"TIMEOUT"),
                (URLError(socket.gaierror("private")),"DNS"),
                (URLError(SSLError("private")),"TLS"),
                (ConnectionError("private"),"NETWORK")):
            with self.subTest(reason=reason):
                def fetch(source):
                    if source=="coindesk":
                        raise error
                    return partial_feed(source) if source=="theblock" else rss(source)
                report = self.news_update(fetch)
                check = report["news_health"]
                self.assertEqual(check["status"],"PARTIAL")
                self.assertEqual(check["failures"],{"coindesk":dict(reason=reason,attempted=True)})
                self.assertEqual(check["accepted"],dict(coindesk=0,cointelegraph=1,theblock=1))
                self.assertNotRegex(json.dumps(check),"secret|private|sensitive")
                self.assertEqual(report["news"]["sources"]["coindesk"],dict(status="UNAVAILABLE"))

    def test_rss_wait_skips_only_the_blocked_source_and_expires_once(self):
        calls = []
        def fetch(source):
            calls.append(source)
            if source=="coindesk" and calls.count(source)==1:
                raise HTTPError("private",429,"private",{"Retry-After":"720"},None)
            return partial_feed(source) if source=="theblock" else rss(source)
        with patch("agents.analysis_news.monotonic",return_value=10) as tick:
            first = self.news_update(fetch)["news_health"]
            self.assertEqual(first["failures"]["coindesk"],
                             dict(reason="RATE_LIMIT",attempted=True,remaining_seconds=720))
            for elapsed in (300,600,719.9):
                self.now = NOW+timedelta(seconds=elapsed)
                tick.return_value = 10+elapsed
                check = self.news_update(fetch)["news_health"]
                self.assertEqual(check["status"],"PARTIAL")
                self.assertEqual(check["failures"]["coindesk"],
                                 dict(reason="RATE_LIMIT",attempted=False,remaining_seconds=720-int(elapsed)))
                self.assertEqual(calls.count("coindesk"),1)
                self.assertEqual(calls[-2:],["cointelegraph","theblock"])
            tick.return_value = 730
            self.now = NOW+timedelta(seconds=720)
            check = self.news_update(fetch)["news_health"]
            self.assertEqual(check["failures"],{})
            self.assertEqual(check["status"],"OK")
            self.assertEqual(calls[-2:],["coindesk","cointelegraph"])
            self.assertEqual(first["failures"]["coindesk"]["remaining_seconds"],720)
            self.assertEqual(self.app.news_deadlines,{})

    def test_rss_backup_wait_keeps_original_check_separate_from_cached_news(self):
        cached = self.news_update(rss)["news"]
        def fail(source):
            if source=="theblock":
                header = format_datetime(NOW+timedelta(seconds=800))
                raise HTTPError("private",503,"private",{"Retry-After":header},None)
            raise TimeoutError()
        with patch("agents.analysis_news.monotonic",return_value=0) as tick:
            first = self.news_update(fail)
            tick.return_value = 300
            self.now += timedelta(minutes=5)
            report = self.news_update(fail)
            self.assertEqual(report["news"],cached)
            self.assertEqual(report["news_health"]["status"],"UNAVAILABLE")
            self.assertEqual(report["news_health"]["failures"]["theblock"],
                             dict(reason="SERVER",attempted=False,remaining_seconds=500))
            self.assertEqual(first["news_health"]["failures"]["theblock"]["remaining_seconds"],800)
            self.assertFalse(self.news_update(rss)["news_health"]["failures"])
            self.assertFalse(self.news_update(fail)["news_health"]["failures"]["theblock"]["attempted"])

    def test_accepted_news_counts_precede_display_slice_and_follow_deduplication(self):
        def many(source):
            items = [rss(source,count=2).split(b"<channel>")[1].split(b"</channel>")[0]
                     .replace(b"/article",f"/article-{i}".encode()) for i in range(9)]
            return b"<rss><channel>"+b"".join(items)+b"</channel></rss>"
        report = self.news_update(many)
        self.assertEqual(len(report["news"]["articles"]),12)
        self.assertEqual(report["news_health"]["accepted"],dict(coindesk=9,cointelegraph=9))
        self.assertFalse(report["news"]["topic_articles"])

    def test_news_risk_mentions_follow_title_without_changing_observer_labels(self):
        prior = "Crypto exchange Paribu halts withdrawals after hot wallet incident"
        later = "Crypto exchange Paribu to cover losses after hot wallet theft"
        def headline(title):
            feed = self.news_update(lambda source:rss(source,title=title))["news"]
            return feed["articles"][0]
        first = headline(prior)
        self.assertEqual(first["risk_mentions"],{"WITHDRAWAL_PAUSE":"halts withdrawals",
                                                  "WALLET_INCIDENT":"hot wallet incident"})
        self.now += timedelta(minutes=5)
        changed = headline(later)
        self.assertEqual(changed["change"],"REVISED")
        self.assertEqual(changed["risk_mentions"],{"WALLET_INCIDENT":"hot wallet theft"})
        self.assertEqual(changed["categories"],["OTHER_UNCLASSIFIED"])
        self.assertNotIn("risk_mentions",self.app.news_seen[changed["article_id"]])
        self.now += timedelta(minutes=5)
        self.assertNotIn("risk_mentions",headline("Paribu resumes withdrawals"))
        self.assertIn("WITHDRAWAL_PAUSE",first["risk_mentions"])

    def test_news_risk_mentions_bound_phrases_select_before_cap_and_preserve_input(self):
        def row(title):
            return dict(title=title,assets=[],categories=[])
        for title, phrase in (
            ("Broker may SUSPEND BTC withdrawals tomorrow","SUSPEND BTC withdrawals"),
            ("Withdrawals temporarily paused","Withdrawals temporarily paused"),
            ("Exchange freezes deposits and withdrawals","freezes deposits and withdrawals"),
            ("Cold-wallet breach reported","Cold-wallet breach"),
            ("Bridge suffers security breach","security breach"),
            ("Phishing warning after customer data breach","Phishing"),
        ):
            with self.subTest(title=title):
                inputs = [row("Latest"),row(title),row("Wallet theft")]
                general, extra = headline_lists(inputs,limit=1)
                self.assertEqual(general,inputs[:1])
                self.assertEqual([item["title"] for item in extra],[title])
                self.assertIn(phrase,extra[0]["risk_mentions"].values())
                self.assertNotIn("risk_mentions",inputs[1])
        benign = ["Trading freeze","Bitcoin wallet update","Theft of votes","Suspend security penalty",
                  "Withdrawal limits increase","Cold wallet deposits","Pause for comment on withdrawals",
                  "Withdrawals resume","Campaign halts withdrawalsXYZ","Company data center expanded"]
        general, extra = headline_lists([row(title) for title in benign])
        self.assertFalse(extra)
        self.assertFalse(any("risk_mentions" in item for item in general))

    def test_news_topics_select_before_limit_and_share_overlapping_titles(self):
        def many(source):
            if source=="coindesk":
                return rss(source,title="Market update")
            titles = ["Market update"]*11+["Bitcoin exchange hack"]+["BTC"]*14+["SEC"]*14
            items = []
            for i,title in enumerate(titles):
                raw = rss(source,title=f"{title} {i}",published=NOW-timedelta(minutes=i+1),count=2)
                item = raw.split(b"<channel>")[1].split(b"</channel>")[0]
                items.append(item.replace(b"/article",f"/article-{i}".encode()))
            return b"<rss><channel>"+b"".join(items)+b"</channel></rss>"
        first = self.news_update(many)
        self.assertEqual(first["news_health"]["accepted"],dict(coindesk=1,cointelegraph=40))
        feed = first["news"]
        self.assertEqual(len(feed["articles"]),12)
        self.assertFalse(any(article["assets"] for article in feed["articles"]))
        extra = feed["topic_articles"]
        self.assertEqual([row["title"] for row in extra],
                         ["Bitcoin exchange hack 11"]+[f"BTC {i}" for i in range(12,23)]+
                         [f"SEC {i}" for i in range(26,37)])
        self.assertEqual(len({row["article_id"] for row in feed["articles"]+extra}),35)
        self.now += timedelta(hours=24,minutes=-12)
        retained = self.news_update(lambda source:b"invalid")
        self.assertEqual(retained["news_health"]["status"],"UNAVAILABLE")
        self.assertEqual(retained["news"]["topic_articles"],extra[:1])
        self.now += timedelta(microseconds=1)
        self.assertEqual(self.app.report()["news"]["topic_articles"],[])
        self.assertEqual(len(extra),23)
        self.assertEqual(self.news_update(lambda source:rss(source,count=0))["news"]["topic_articles"],[])

    def test_news_receipts_distinguish_publication_repetition_and_revision(self):
        first = self.news_update(rss)["news"]
        original = first["articles"][0]
        self.assertEqual(original["change"],"NEW")
        self.now += timedelta(minutes=5)
        second = self.news_update(rss)["news"]
        self.assertEqual(second["articles"][0]["change"],"REPEATED")
        self.assertEqual(second["articles"][0]["title_since_utc"],NOW.isoformat())
        self.now += timedelta(minutes=5)
        def revised(source):
            if source=="coindesk":
                return rss(source,published=NOW+timedelta(minutes=8))
            return rss(source,title="BTC exchange hack")
        updated = self.news_update(revised)["news"]
        same, changed = updated["articles"]
        self.assertEqual(same["source"],"coindesk")
        self.assertEqual(same["change"],"REPEATED")
        self.assertEqual(same["title_since_utc"],NOW.isoformat())
        self.assertEqual(changed["change"],"REVISED")
        self.assertEqual(changed["first_seen_utc"],NOW.isoformat())
        self.assertEqual(changed["title_since_utc"],self.now.isoformat())
        self.assertEqual(changed["observed_at_utc"],self.now.isoformat())
        self.assertEqual(changed["published_claim_utc"],NOW.isoformat())
        self.assertEqual(changed["categories"],["EXCHANGE_SECURITY"])
        self.assertEqual(original["change"],"NEW")
        self.assertNotIn("Bitcoin ETF filing",json.dumps(changed))
        self.now += timedelta(minutes=5)
        repeat = self.news_update(revised)["news"]["articles"][1]
        self.assertEqual(repeat["title_since_utc"],changed["title_since_utc"])
        self.assertEqual(repeat["change"],"REPEATED")

    def test_news_sightings_reset_only_missing_titles_and_never_rewrite_retained_feed(self):
        self.news_update(rss)
        self.now += timedelta(minutes=5)
        partial = self.news_update(partial_feed)["news"]
        self.assertEqual([a["change"] for a in partial["articles"]],["REPEATED","NEW"])
        self.now += timedelta(minutes=5)
        current = self.news_update(rss)["news"]
        self.assertEqual([a["change"] for a in current["articles"]],["REPEATED","NEW"])
        self.now += timedelta(minutes=5)
        self.assertEqual(self.news_update(lambda source:b"broken")["news"],current)
        self.now += timedelta(minutes=5)
        restored = self.news_update(rss)["news"]
        self.assertTrue(all(a["first_seen_utc"]==self.now.isoformat() for a in restored["articles"]))
        self.now -= timedelta(minutes=1)
        with self.assertLogs(level="WARNING"):
            self.assertIsNone(self.news_update(rss)["news"])
        self.now += timedelta(minutes=6)
        self.assertEqual(self.news_update(rss)["news"]["articles"][0]["change"],"NEW")

    def test_news_outage_preserves_last_verified_headlines_until_expiry(self):
        self.assertEqual(self.app.report()["news_health"]["status"],"DISABLED")
        first = self.news_update(lambda source:rss(source,published=NOW-timedelta(hours=23)))
        self.assertEqual(first["news_health"]["status"],"OK")
        self.now += timedelta(minutes=5)
        self.assertEqual(self.app.report()["news_health"]["status"],"DELAYED")
        def unavailable(source):
            raise TimeoutError()
        failed = self.news_update(unavailable)
        self.assertEqual(failed["failed"],["news"])
        self.assertEqual(failed["news_health"]["status"],"UNAVAILABLE")
        self.assertEqual(list(failed["news_health"]["sources"].values()),["UNAVAILABLE"]*3)
        self.assertEqual(failed["news"],first["news"])
        self.now += timedelta(hours=1)
        self.assertEqual(self.app.report()["news"]["articles"],[])
        self.assertEqual(len(first["news"]["articles"]),2)
        resumed = self.news_update(rss)
        self.assertFalse(resumed["failed"])
        self.assertEqual(resumed["news_health"]["status"],"OK")
        self.assertEqual(len(resumed["news"]["articles"]),2)

    def test_empty_partial_and_invalid_feeds_are_distinct(self):
        bad = self.news_update(lambda source:b"broken")
        self.assertEqual(bad["news_health"]["status"],"UNAVAILABLE")
        self.assertIsNone(bad["news"])
        partial = self.news_update(partial_feed)
        self.assertEqual(partial["news_health"]["status"],"PARTIAL")
        self.assertEqual(partial["news_health"]["sources"]["theblock"],"OK")
        self.assertEqual(len(partial["news"]["articles"]),2)
        empty = self.news_update(lambda source:rss(source,count=0))
        self.assertEqual(empty["news_health"]["status"],"EMPTY")
        self.assertFalse(empty["failed"])
        self.assertFalse(empty["news"]["articles"])

    def test_clock_reversal_and_invalid_news_evidence_are_not_published(self):
        self.news_update(rss)
        self.now -= timedelta(seconds=1)
        self.assertIsNone(self.app.report()["news"])
        self.assertEqual(self.app.report()["news_health"]["status"],"UNAVAILABLE")
        self.now = NOW
        changed = collect_news(fetch=rss,clock=lambda:NOW)
        changed["articles"][0]["assets"] = ["ETH"]
        with patch("agents.analysis_app.collect_news",return_value=changed), self.assertLogs(level="WARNING"):
            self.app.update("news")
        self.assertEqual(self.app.report()["news"]["articles"][0]["assets"],["BTC"])
        self.assertIn("news",self.app.failed)

    def test_requests_coalesce_and_throttle_upstream_failures(self):
        self.app.public = True
        with patch("agents.analysis_app.Thread") as worker:
            for _ in range(5):
                self.app.report()
            self.assertEqual(worker.call_count,2)
            self.app.pending.clear()
            self.app.report()
            self.assertEqual(worker.call_count,2)

    def test_worker_start_failure_does_not_strand_charts_or_skip_other_jobs(self):
        self.app.public = self.app.compare_okx = True
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            worker.return_value.start.side_effect = [RuntimeError("private details"), None, None, None]
            with self.assertLogs("agents.analysis_app",level="WARNING") as messages:
                report = self.app.report()
            self.assertNotIn("private",str(messages.output)+json.dumps(report))
            self.assertEqual(report["refresh_deferred"],["market"])
            self.assertEqual(report["refresh_retry_ms"],15000)
            self.assertEqual(report["pending"],["news","reference"])
            self.assertFalse(report["failed"] or report["chart_incidents"] or report["market_waits"])
            self.assertEqual(self.app.next_attempt,dict(market=0,reference=130,news=400))
            tick.return_value = 114.999
            for _ in range(20):
                self.assertEqual(self.app.report()["pending"],["news","reference"])
            self.assertEqual(worker.call_count,3)
            tick.return_value = 115
            for _ in range(10):
                report = self.app.report()
                self.assertFalse(report["refresh_deferred"])
                self.assertIsNone(report["refresh_retry_ms"])
                self.assertEqual(report["pending"],["market","news","reference"])
            self.assertEqual(worker.call_count,4)
            self.assertEqual(self.app.next_attempt["market"],145)
            self.update(market())
            self.assertEqual(self.app.report()["status"],"CURRENT")

    def test_worker_start_repeated_failure_respects_venue_pause_and_prior_chart(self):
        self.update(market())
        self.now += timedelta(minutes=5)
        self.app.public = True
        self.app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),self.app.clock,100)
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread",side_effect=OSError("private")) as worker, \
                self.assertLogs("agents.analysis_app",level="WARNING") as messages:
            for when in (100,101,115,116):
                tick.return_value = when
                report = self.app.report()
                self.assertEqual(report["refresh_deferred"],["news"])
                self.assertEqual(report["news_health"]["status"],"DELAYED")
                self.assertEqual(report["refresh_retry_ms"],15000 if when in (100,115) else 14000)
                self.assertFalse(report["pending"])
                self.assertIs(report["market"],self.app.latest)
                self.assertEqual(report["status"],"DELAYED")
                self.assertEqual(report["market_waits"]["bybit"]["remaining_seconds"],400-when)
            self.assertEqual(worker.call_count,2)
            self.assertNotIn("private",str(messages.output))
            worker.side_effect = None
            tick.return_value = 130
            self.assertEqual(self.app.report()["pending"],["news"])
            tick.return_value = 400
            self.assertEqual(self.app.report()["pending"],["market","news"])
            self.assertEqual(worker.call_count,4)

    def test_worker_start_unavailable_audit_hides_old_receipt_until_verified(self):
        view = self.waiting_journal()
        self.app.observers["bybit"].read.return_value = view
        with patch("agents.analysis_app.monotonic",return_value=122) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            worker.return_value.start.side_effect = [RuntimeError(),None]
            with self.assertLogs("agents.analysis_app",level="WARNING"):
                report = self.app.report()
            self.assertEqual(report["refresh_deferred"],["bybit"])
            self.assertFalse(report["pending"])
            self.assertEqual(report["observations"]["bybit"],{"status":"UNVERIFIED"})
            self.assertIsNone(report["journal_refresh_ms"])
            self.assertNotIn("bybit",self.app.observations)
            tick.return_value = 137
            report = self.app.report()
            self.assertEqual(report["pending"],["bybit"])
            self.assertNotIn("forecasts",report["observations"]["bybit"])
            self.app.update("bybit")
            self.assertEqual(self.app.report()["observations"]["bybit"]["status"],"CURRENT")
            self.app.observers["bybit"].read.assert_called_once()

    def test_worker_start_failure_preserves_one_local_recovery_and_http_deadline(self):
        self.now += timedelta(seconds=20)
        self.app.public = True
        self.app.observers = {"bybit":Mock()}
        book = dict(checked=self.now.isoformat(),incident=None,close_ms=int(NOW.timestamp())//300*300000)
        self.app.observations = {"bybit":book}
        self.app.late_receipts["market"] = self.now
        self.app.next_attempt.update(bybit=200,market=130,news=400)
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch.object(self.app,"_observed_window_locked",return_value=True), \
                patch("agents.analysis_app.Thread") as worker:
            worker.return_value.start.side_effect = [RuntimeError(),None]
            with self.assertLogs("agents.analysis_app",level="WARNING"):
                self.assertEqual(self.app.report()["refresh_deferred"],["market"])
            self.assertIn("market",self.app.late_receipts)
            tick.return_value = 115
            self.assertEqual(self.app.report()["pending"],["market"])
            self.assertFalse(self.app.late_receipts)
            self.assertEqual(self.app.next_attempt["market"],130)
            options = worker.call_args.kwargs["kwargs"]
            self.assertTrue(options["local_only"])
            self.assertIs(options["expected_audit"],book)

    def test_venue_limits_throttle_only_that_chart_and_recover_once(self):
        self.app.public = self.app.compare_okx = True
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            with self.assertLogs(level="WARNING") as messages:
                self.update(dict(retCode=10006,retMsg="private"))
            self.assertNotIn("private",str(messages.output))
            for _ in range(8):
                report = self.app.report()
                self.assertEqual(report["pending"],["news","reference"])
            self.assertEqual(worker.call_count,2)
            self.assertEqual(report["market_waits"],{"bybit":dict(
                reason="MARKET_RATE_LIMITED",source="CHART",remaining_seconds=300)})
            self.assertNotIn("private",json.dumps(report))
            tick.return_value = 105
            with self.assertLogs(level="WARNING"):
                self.reference(dict(code="50011"))
            self.now += timedelta(days=1)
            tick.return_value = 399.99
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],1)
            with patch("agents.analysis_app.fetch_public") as read:
                self.app.update("market")
                self.app.update("reference")
                read.assert_not_called()
            self.now = NOW
            tick.return_value = 400
            for _ in range(20):
                self.assertIn("market",self.app.report()["pending"])
            self.assertEqual(worker.call_count,3)
            self.update(market())
            self.assertEqual(self.app.report()["status"],"CURRENT")
            self.assertEqual(set(self.app.report()["market_waits"]),{"okx"})
            tick.return_value = 405
            self.assertIn("reference",self.app.report()["pending"])
            self.reference(okx(market()["result"]["list"][1:]))
            self.assertEqual(self.app.report()["comparison"]["status"],"PAIRED")
            self.assertFalse(self.app.report()["market_waits"])
            self.assertFalse(self.app.failed)

    def test_retry_after_and_provider_errors_are_bounded_to_their_own_feed(self):
        for code,header,seconds in (
            (429,None,300),(429,"0",300),(429,"-7",300),(429,"nonsense",300),
            (429,"6.7",300),(429," 00600 ",600),(429,"9"*5000,None),
            (429,format_datetime(NOW+timedelta(seconds=461),usegmt=True),461),
            (429,format_datetime(NOW-timedelta(seconds=7),usegmt=True),300),
            (503,"140",140),(503,None,0),(403,"600",0)):
            waits = MarketWaits()
            exc = HTTPError("private",code,"private",{"Retry-After":header},None)
            waits.failed("bybit",exc,lambda:NOW,30)
            with self.subTest(code=code,seconds=seconds):
                if seconds==0:
                    self.assertEqual(waits.report(30),{})
                else:
                    self.assertEqual(waits.report(30)["bybit"]["remaining_seconds"],seconds)
                    if seconds:
                        self.assertEqual(waits.report(30+seconds),{})
            self.assertFalse(waits.active("okx",30))
        for raw in ({"retCode":"10006"},{"retCode":10000},{"retCode":False},
                    {"retCode":1,"retMsg":"MARKET_RATE_LIMITED"}):
            with self.assertLogs(level="WARNING"):
                self.update(raw)
            self.assertFalse(self.app.report()["market_waits"])

    def test_http_wait_preserves_last_complete_bar_and_blocks_repeated_attempts(self):
        self.update(market())
        previous = self.app.latest
        self.now += timedelta(minutes=5)
        exc = HTTPError("private",429,"private",{"Retry-After":"750"},None)
        with patch("agents.analysis_app.fetch_public",side_effect=exc) as fetch, \
                patch("agents.analysis_app.monotonic",return_value=20) as tick, \
                self.assertLogs(level="WARNING"):
            self.app.update("market")
            tick.return_value = 769
            self.app.update("market")
            fetch.assert_called_once()
            report = self.app.report()
            self.assertIs(report["market"],previous)
            self.assertEqual(report["status"],"DELAYED")
            self.assertEqual(report["market_waits"]["bybit"],dict(
                reason="HTTP_RATE_LIMITED",source="CHART",remaining_seconds=1))

    def test_first_audit_defers_chart_and_repeated_incident_never_extends_pause(self):
        self.now += timedelta(seconds=15)  # The scheduled receipt window has elapsed.
        self.app.public = self.app.compare_okx = True
        self.app.observers = {"bybit":Mock()}
        self.app.observations = {}
        self.app.next_attempt["bybit"] = 0
        self.app.observers["bybit"].read.return_value = dict(
            checked=NOW.isoformat(),last_poll=(NOW-timedelta(seconds=30)).isoformat(),
            incident=dict(last_code="MARKET_RATE_LIMITED",recovery="PENDING"))
        with patch("agents.analysis_app.monotonic",return_value=10) as tick, \
                patch("agents.analysis_app.Thread"):
            self.assertEqual(self.app.report()["pending"],["bybit","news","reference"])
            self.app.update("bybit")
            report = self.app.report()
            self.assertEqual(report["observations"]["bybit"]["status"],"FAILED")
            self.assertNotIn("coverage",report["observations"]["bybit"])
            self.assertEqual(report["market_waits"]["bybit"],
                             dict(source="OBSERVER",reason="MARKET_RATE_LIMITED",remaining_seconds=270))
            tick.return_value=279
            self.app.update("bybit")
            self.assertNotIn("market",self.app.report()["pending"])
            tick.return_value=280
            self.assertIn("market",self.app.report()["pending"])
            self.app.update("bybit")
            self.assertEqual(self.app.report()["market_waits"],{})

    def test_delayed_local_audit_cannot_stall_public_chart(self):
        self.now += timedelta(seconds=15)
        self.app.public = True
        self.app.observers = {"bybit":Mock()}
        self.app.next_attempt["bybit"] = 0
        with patch("agents.analysis_app.monotonic",return_value=10) as tick, \
                patch("agents.analysis_app.Thread"):
            self.assertNotIn("market",self.app.report()["pending"])
            tick.return_value=15
            self.assertIn("market",self.app.report()["pending"])

    def test_new_close_gives_the_local_audit_one_bounded_head_start(self):
        self.now += timedelta(seconds=15)
        self.app.public = True
        self.app.observers = {"bybit":Mock()}
        self.app.next_attempt["bybit"] = 0
        self.update(market())
        with patch("agents.analysis_app.monotonic",return_value=10) as tick, \
                patch("agents.analysis_app.Thread"):
            self.app.report()
            self.app.pending.clear()
            self.now += timedelta(minutes=5)
            tick.return_value=310
            self.assertNotIn("market",self.app.report()["pending"])
            tick.return_value=315
            self.assertIn("market",self.app.report()["pending"])

    def test_early_poll_waits_only_for_the_matching_public_observer(self):
        self.app.public = self.app.compare_okx = True
        self.app.observers = {"bybit":Mock()}
        self.app.next_attempt["bybit"] = 0
        self.now = NOW-timedelta(seconds=7.5)
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            for _ in range(12):
                report = self.app.report()
                self.assertEqual(report["pending"],["news","reference"])
                self.assertEqual(report["market_waits"],{"bybit":dict(
                    reason="POLL_SCHEDULE",source="SCHEDULE",remaining_seconds=20)})
            self.assertEqual(worker.call_count,2)
            self.assertFalse(report["failed"] or report["chart_incidents"])
            tick.return_value = 119.49
            self.now -= timedelta(seconds=1)
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],1)
            tick.return_value = 119.5
            report = self.app.report()
            self.assertEqual(report["pending"],["bybit","news","reference"])
            self.assertEqual(report["market_waits"],{})
            tick.return_value = 124.5
            self.assertIn("market",self.app.report()["pending"])
            self.assertEqual(worker.call_count,4)

    def test_fractional_first_visit_does_not_defer_the_exact_scheduled_poll(self):
        self.app.public = True
        self.app.observers = {"bybit":Mock()}
        self.app.next_attempt["bybit"] = 0
        self.now = NOW - timedelta(seconds=9.99)
        with patch("agents.analysis_app.monotonic",return_value=10000) as tick, \
                patch("agents.analysis_app.Thread"):
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],22)
            self.now += timedelta(seconds=21.989999)
            tick.return_value = 10021.989999
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],1)
            self.now += timedelta(microseconds=1)
            tick.return_value = 10021.99
            self.assertEqual(self.app.report()["pending"],["bybit","news"])

    def test_late_resume_starts_one_five_second_audit_budget_at_first_eligible_poll(self):
        self.app.public = True
        self.app.observers = {"bybit":Mock()}
        self.app.next_attempt["bybit"] = 0
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],12)
            self.now += timedelta(seconds=50)
            for elapsed in (50,50,51,54.999):
                tick.return_value = 100 + elapsed
                report = self.app.report()
                self.assertEqual(report["pending"],["bybit","news"])
                self.assertFalse(report["market_waits"])
            tick.return_value = 155
            self.assertIn("market", self.app.report()["pending"])
            self.assertEqual(worker.call_count,3)

    def test_last_second_audit_does_not_prevent_next_scheduled_read_or_cancel_quota(self):
        self.app.public = True
        self.app.observers = {"bybit":Mock(),"okx":Mock()}
        self.app.next_attempt.update(bybit=0,okx=0)
        self.now = NOW-timedelta(seconds=11)
        with patch("agents.analysis_app.monotonic",return_value=50) as tick, \
                patch("agents.analysis_app.Thread"):
            self.app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),self.app.clock,50)
            self.assertEqual(self.app.report()["pending"],["bybit","news","okx"])
            self.app.pending.clear()
            self.now += timedelta(seconds=1)
            tick.return_value = 51
            self.assertEqual(self.app.report()["market_waits"],{"bybit":dict(
                reason="MARKET_RATE_LIMITED",source="CHART",remaining_seconds=299)})
            self.now += timedelta(seconds=22)
            tick.return_value = 73
            self.assertEqual(self.app.report()["pending"],["bybit"])
            self.assertEqual(self.app.report()["market_waits"]["bybit"]["remaining_seconds"],277)

    def waiting_journal(self):
        self.app.public = True
        self.update(market())
        self.now = NOW+timedelta(seconds=20)
        close = self.app.latest["close_ms"]
        self.app.observers = {"bybit":Mock()}
        self.app.observations = {"bybit":dict(
            checked=self.now.isoformat(),close_ms=close,incident=None,
            forecasts=dict(status="VERIFIED",awaiting_record=0),
            delayed=dict(status="VERIFIED",awaiting_record=1))}
        self.app.next_attempt.update(bybit=122,news=400)
        return self.app.observations["bybit"]

    def test_journal_refresh_advances_only_the_browser_wakeup_for_the_waiting_bar(self):
        self.waiting_journal()
        original = self.app.next_attempt.copy()
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            report = self.app.report()
            self.assertEqual(report["journal_refresh_ms"],38000)
            self.assertEqual(self.app.next_attempt,original)
            self.assertFalse(report["pending"] or report["market_waits"])
            worker.assert_not_called()
            self.now += timedelta(seconds=38)
            tick.return_value = 138
            for _ in range(5):
                result = self.app.report()
                self.assertEqual(result["pending"],["bybit"])
                self.assertIsNone(result["journal_refresh_ms"])
            self.assertEqual(worker.call_count,1)
            self.assertEqual(self.app.next_attempt,dict(original,bybit=168))
            self.app.pending.clear()
            self.assertIsNone(self.app.report()["journal_refresh_ms"])

    def test_journal_refresh_respects_both_ledger_intervals_and_existing_limits(self):
        view = self.waiting_journal()
        self.app.observers["okx"] = Mock()
        self.app.observations["okx"] = dict(view)
        self.now += timedelta(seconds=29)
        self.app.next_attempt["okx"] = 129.125
        with patch("agents.analysis_app.monotonic",return_value=100), \
                patch("agents.analysis_app.Thread") as worker:
            self.app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),self.app.clock,100)
            report = self.app.report()
            self.assertEqual(report["journal_refresh_ms"],29125)
            self.assertEqual(report["market_waits"]["bybit"]["remaining_seconds"],300)
            self.app.observations["okx"]["delayed"] = dict(status="VERIFIED",awaiting_record=0)
            self.assertEqual(self.app.report()["journal_refresh_ms"],22000)
            worker.assert_not_called()

    def test_journal_check_after_manual_poll_keeps_the_recording_window(self):
        view = self.waiting_journal()
        self.app.observers["bybit"].read.return_value = view
        self.app.next_attempt.update(bybit=0,market=300,reference=310)
        self.now += timedelta(seconds=24)  # Reload 54 seconds after the close.
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker, \
                patch("agents.analysis_app.fetch_public") as fetch:
            self.app.market_waits.failed("bybit",ValueError("MARKET_RATE_LIMITED"),self.app.clock,100)
            self.assertEqual(self.app.report()["pending"],["bybit"])
            view["checked"] = self.now.isoformat()
            self.app.update("bybit")
            self.assertEqual(self.app.report()["journal_refresh_ms"],14000)
            self.assertEqual(self.app.next_attempt,dict(bybit=114,market=300,reference=310,news=400))
            self.now += timedelta(seconds=13,microseconds=999999)
            tick.return_value = 113.999999
            self.assertFalse(self.app.report()["pending"])
            self.now += timedelta(microseconds=1)
            tick.return_value = 114
            for _ in range(10):
                report = self.app.report()
                self.assertEqual(report["pending"],["bybit"])
                self.assertIsNone(report["journal_refresh_ms"])
                self.assertEqual(report["market_waits"]["bybit"]["remaining_seconds"],286)
            self.assertEqual(worker.call_count,2)
            self.assertEqual(self.app.next_attempt["bybit"],144)
            view["delayed"]["awaiting_record"] = 0
            view["checked"] = self.now.isoformat()
            self.app.update("bybit")
            self.assertIsNone(self.app.report()["journal_refresh_ms"])
            fetch.assert_not_called()

    def test_journal_late_vote_uses_one_normal_retry_then_stops_waking_browser(self):
        view = self.waiting_journal()
        self.app.next_attempt["bybit"] = 0
        self.app.observers["bybit"].read.return_value = view
        self.now += timedelta(seconds=37)
        with patch("agents.analysis_app.monotonic",return_value=100) as tick, \
                patch("agents.analysis_app.Thread") as worker:
            for elapsed,delay in ((0,8000),(8,30000),(38,None)):
                self.now = NOW+timedelta(seconds=57+elapsed)
                tick.return_value = 100+elapsed
                self.assertEqual(self.app.report()["pending"],["bybit"])
                view["checked"] = self.now.isoformat()
                self.app.update("bybit")
                for _ in range(3):
                    self.assertEqual(self.app.report()["journal_refresh_ms"],delay)
            self.assertEqual(worker.call_count,3)
            self.assertEqual(self.app.next_attempt["bybit"],168)

    def test_journal_alignment_requires_a_current_verified_waiting_audit(self):
        view = self.waiting_journal()
        self.now += timedelta(seconds=24)
        self.app.observers["bybit"].read.return_value = view
        with patch("agents.analysis_app.monotonic",return_value=100), patch("agents.analysis_app.Thread"):
            self.app.report()
            for changes in (dict(delayed=None),dict(forecasts=dict(status="UNVERIFIED")),
                            dict(delayed=dict(status="VERIFIED",awaiting_record=0)),
                            dict(close_ms=view["close_ms"]-300000),
                            dict(incident=dict(recovery="PENDING",last_code="NETWORK_TIMEOUT"))):
                with patch.dict(view,changes):
                    self.app.next_attempt["bybit"] = 130
                    self.app.update("bybit")
                    self.assertEqual(self.app.next_attempt["bybit"],130)
            self.app.next_attempt["bybit"] = float("inf")
            self.app.update("bybit")
            self.assertEqual(self.app.next_attempt["bybit"],float("inf"))

    def test_journal_refresh_skips_unverified_settled_stale_and_busy_views(self):
        view = self.waiting_journal()
        with patch("agents.analysis_app.monotonic",return_value=100), \
                patch("agents.analysis_app.Thread") as worker:
            for changes in (dict(delayed=None),dict(delayed=dict(status="UNVERIFIED")),
                            dict(delayed=dict(status="VERIFIED",awaiting_record=0)),
                            dict(forecasts=dict(status="UNVERIFIED")),
                            dict(close_ms=view["close_ms"]-300000),
                            dict(incident=dict(recovery="PENDING"))):
                with patch.dict(view,changes):
                    self.assertIsNone(self.app.report()["journal_refresh_ms"])
            self.app.pending.add("news")
            self.assertIsNone(self.app.report()["journal_refresh_ms"])
            self.app.pending.clear()
            self.app.next_attempt["bybit"] = float("inf")
            self.assertIsNone(self.app.report()["journal_refresh_ms"])
            self.app.next_attempt.update(bybit=122,reference=150)
            self.app.compare_okx = True
            self.assertIsNone(self.app.report()["journal_refresh_ms"])
            self.app.public = False
            self.assertIsNone(self.app.report()["journal_refresh_ms"])
            worker.assert_not_called()

    def test_optional_renderer_is_local_and_integrity_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with self.assertRaises(FileNotFoundError):
                handler(self.app,three_dir=root)
            payloads={name:name.encode() for name in THREE_FILES}
            for path,raw in payloads.items():
                (root/path).parent.mkdir(exist_ok=True)
                (root/path).write_bytes(raw)
            with self.assertRaisesRegex(ValueError,"UNVERIFIED_THREE_ASSET"):
                handler(self.app,three_dir=root)
            with patch.dict(THREE_FILES,{k:sha256(v).hexdigest() for k,v in payloads.items()}):
                files=three_assets(root)
                self.assertEqual(set(files),{"/three/three.core.min.js","/three/three.module.min.js",
                                             "/three/LICENSE"})
                (root/"LICENSE").write_bytes(b"changed")
                self.assertEqual(files["/three/LICENSE"],(b"LICENSE","text/plain"))
                with self.assertRaisesRegex(ValueError,"UNVERIFIED_THREE_ASSET"):
                    three_assets(root)

    def test_receive_budget_is_shared_and_restores_response_timeout(self):
        connection = Mock()
        connection.gettimeout.return_value = 5
        connection.recv_into.side_effect = [5,1,TimeoutError()]
        with patch("agents.analysis_app.monotonic",side_effect=[90,90,94,97.75,98]):
            reader = _RequestInput(connection,8)
            buffer = bytearray(8)
            self.assertEqual(reader.readinto(buffer),5)
            self.assertEqual(reader.readinto(buffer),1)
            with self.assertRaises(TimeoutError):
                reader.readinto(buffer)
            with self.assertRaises(TimeoutError):
                reader.readinto(buffer)
        self.assertEqual(connection.recv_into.call_count,3)
        self.assertEqual([call.args[0] for call in connection.settimeout.call_args_list],
                         [5,5,4,5,.25,5])

    def test_idle_reader_releases_capacity_for_queued_request(self):
        self.check_queued_request(idle_timeout=.7, budget=8)

    def test_request_deadline_releases_capacity_before_idle_timeout(self):
        self.check_queued_request(idle_timeout=8, budget=.7)

    def check_queued_request(self, *, idle_timeout, budget):
        admitted = threading.Event()
        queued = threading.Event()

        class SingleReader(WorkspaceServer):
            worker_limit = 1

            def get_request(self):
                try:
                    return super().get_request()
                except BlockingIOError:
                    queued.set()
                    raise

        class Reader(handler(self.app)):
            timeout = idle_timeout
            read_budget = budget

            def setup(self):
                super().setup()
                admitted.set()

        with SingleReader(("127.0.0.1",0),Reader) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with socket.create_connection(server.server_address,timeout=4) as idle:
                    self.assertTrue(admitted.wait(2))
                    client=HTTPConnection(*server.server_address,timeout=4)
                    try:
                        client.request("GET","/api/analysis")
                        self.assertTrue(queued.wait(2))
                        response=client.getresponse()
                        self.assertEqual(response.status,200)
                        self.assertFalse(json.loads(response.read())["orders_enabled"])
                        self.assertEqual(idle.recv(1),b"")
                    finally:
                        client.close()
            finally:
                server.shutdown()
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_failed_accept_returns_the_reserved_worker(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            with patch("socket.socket.accept",side_effect=ConnectionAbortedError()):
                for _ in range(server.worker_limit+1):
                    with self.assertRaises(ConnectionAbortedError):
                        server.get_request()

    def test_private_access_log_and_empty_http_errors(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server, \
                patch("sys.stderr",new_callable=StringIO) as logs:
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for line, status in [
                        (b"GET /api/analysis?key=private-marker HTTP/1.1",404),
                        (b"POST /private-marker HTTP/1.1",405),
                        (b"private-marker / HTTP/1.1",501),
                        (b"GET / private-marker",400),
                        (b"GET /api/analysis",400),
                        (b"GET /api/analysis HTTP/0.9",400),
                        (b"GET /private-marker HTTP/2.0",505),
                        (b"GET /"+b"x"*65536+b" HTTP/1.1",414)]:
                    with self.subTest(line=line[:50]), closing(HTTPConnection(
                            *server.server_address,timeout=5)) as client:
                        client.connect()
                        client.sock.sendall(line+b"\r\nCookie: private-marker\r\n\r\n")
                        with closing(HTTPResponse(client.sock)) as response:
                            response.begin()
                            self.assertEqual(response.status,status)
                            self.assertEqual(response.read(),b"")
                            self.assertEqual(response.getheader("Cache-Control"),"no-store")
                            self.assertEqual(response.getheader("X-Content-Type-Options"),"nosniff")
                            self.assertIn("frame-ancestors 'none'",response.getheader("Content-Security-Policy"))
                            self.assertNotIn("private-marker",response.reason+str(response.headers))
                with closing(HTTPConnection(*server.server_address,timeout=5)) as client:
                    client.request("GET",self.app.trial_path)
                    self.assertEqual(client.getresponse().read(),self.app.trial_bytes)
            finally:
                server.shutdown()
                thread.join(3)
            logged=logs.getvalue()
            for value in ("private-marker","127.0.0.1",self.app.trial_path):
                self.assertNotIn(value,logged)
            self.assertIn("GET unknown 404",logged)
            self.assertIn("OTHER asset 501",logged)
            self.assertIn("GET trials 200",logged)
            self.assertLess(len(logged),1500)

    def test_interrupted_client_releases_slot_and_preserves_safe_diagnostics(self):
        class SingleReader(WorkspaceServer):
            worker_limit = 1

        faults = [BrokenPipeError,ConnectionResetError,ConnectionAbortedError,ValueError]

        class Reader(handler(self.app)):
            def do_GET(self):
                if faults:
                    raise faults.pop(0)("private-marker")
                super().do_GET()

        with SingleReader(("127.0.0.1",0),Reader) as server, self.assertLogs(
                "agents.analysis_app",level="DEBUG") as captured:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for _ in range(4):
                    with closing(HTTPConnection(*server.server_address,timeout=3)) as client:
                        client.request("GET","/api/analysis")
                        with self.assertRaises(RemoteDisconnected):
                            client.getresponse()
                with closing(HTTPConnection(*server.server_address,timeout=3)) as client:
                    client.request("GET","/api/analysis")
                    response=client.getresponse()
                    self.assertEqual(response.status,200)
                    self.assertFalse(json.loads(response.read())["orders_enabled"])
            finally:
                server.shutdown()
                thread.join(3)
            self.assertEqual([r.levelname for r in captured.records],["DEBUG"]*3+["ERROR"])
            self.assertIn("ValueError",captured.output[-1])
            self.assertIn("test_paper_room_workspace.py",captured.output[-1])
            for value in ("private-marker","127.0.0.1","Traceback"):
                self.assertNotIn(value," ".join(captured.output))

    def test_encoding_negotiation_respects_explicit_preferences_and_refusals(self):
        for values, expected in [
                ([], "identity"), ([""], "identity"), (["br"], "identity"),
                (["br, GZip; Q=0.7"], "gzip"), (["gzip;q=0.50, identity;q=0.8"], "identity"),
                (["identity;q=0", "gzip;q=0.001"], "gzip"), (["*"], "gzip"),
                (["gzip;q=0, *;q=1"], "identity"), (["gzip;q=0","gzip"], "identity"),
                (["*;q=0, gzip"], "gzip"), (["*;q=0"], None),
                (["gzip;q=0, identity;q=0"], None), (["br, identity;q=0"], None),
                (["gzip;q=1.001, *"], "identity"), (["gzip;q=0.0001"], "identity"),
                (["gzip;q=nan"], "identity"), (["gzip2"], "identity")]:
            with self.subTest(values=values):
                self.assertEqual(_response_encoding(values),expected)

    def test_private_ballot_metadata_cannot_set_arbitrary_response_headers(self):
        invalid = "0"*64 + "\r\nUnexpected: header"
        book = dict(close_ms=300000,chart_ballot_version=invalid)
        report = dict(observations=dict(bybit=book))
        body,version = _analysis_response(report,[invalid])
        self.assertIsNone(version)
        self.assertEqual(json.loads(body)["observations"]["bybit"],dict(close_ms=300000))
        book["chart_ballots"] = [dict(close_ms=300000)]
        body,version = _analysis_response(report,[invalid])
        self.assertRegex(version,r"^[a-f0-9]{64}$")
        self.assertNotIn(b"chart_ballot_version",body)
        self.assertNotIn(b"Unexpected",body)
        self.assertEqual(json.loads(body)["observations"]["bybit"]["chart_ballots"],book["chart_ballots"])

    def test_ballot_reuse_requires_one_exact_version_and_leaves_report_intact(self):
        report = self.app.report()
        scores = dict(LONG=.2, SHORT=.1, WAIT=.7)
        rows = [dict(close_ms=300000, votes=dict(ATLAS=dict(probabilities=scores)))]
        book = dict(close_ms=300000, chart_ballots=rows)
        report["observations"] = dict(bybit=book)
        header = "X-Chart-Ballots"
        with patch.object(self.app,"report",return_value=report), \
                WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            def get(*versions):
                with closing(HTTPConnection(*server.server_address,timeout=5)) as client:
                    client.putrequest("GET","/api/analysis")
                    for version in versions:
                        client.putheader(header,version)
                    client.endheaders()
                    response = client.getresponse()
                    self.assertEqual(response.status,200)
                    self.assertEqual(response.getheader("Cache-Control"),"no-store")
                    self.assertIn(header,response.getheader("Vary"))
                    return response.getheader(header),json.loads(response.read())["observations"]["bybit"]
            try:
                version, full = get()
                self.assertRegex(version,r"^[a-f0-9]{64}$")
                self.assertEqual(full,book)
                self.assertEqual(get(version),(version,dict(close_ms=300000,chart_ballots_unchanged=True)))
                self.assertEqual(book["chart_ballots"],rows)
                self.assertEqual(get(version,version),(version,full))
                scores.update(LONG=.200001,SHORT=.099999)
                changed, fresh = get(version)
                self.assertNotEqual(version,changed)
                self.assertEqual(fresh,book)
                book["close_ms"] += 300000
                self.assertEqual(get(changed)[1],book)
            finally:
                server.shutdown()

    def test_compressed_get_head_and_live_refresh_preserve_decoded_bytes(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()

            def request(path, encodings, method="GET", expected=200):
                with closing(HTTPConnection(*server.server_address,timeout=5)) as client:
                    client.putrequest(method,path,skip_accept_encoding=True)
                    for line in encodings:
                        client.putheader("Accept-Encoding",line)
                    client.endheaders()
                    response = client.getresponse()
                    data = response.read()
                    self.assertEqual(response.status,expected)
                    self.assertEqual(response.getheader("Cache-Control"),"no-store")
                    self.assertEqual(response.getheader("Cross-Origin-Resource-Policy"),"same-origin")
                    self.assertEqual(response.getheader("Vary"),"Accept-Encoding" if expected!=404 else None)
                    length = int(response.getheader("Content-Length"))
                    self.assertEqual(len(data),0 if method=="HEAD" else length)
                    return data,response.getheader("Content-Encoding"),length

            try:
                for path in [*ASSETS,"/reader",self.app.trial_path,"/api/analysis"]:
                    with self.subTest(path=path):
                        raw,encoding,size = request(path,[])
                        self.assertIsNone(encoding)
                        body,coding,n = request(path,["br, gzip"])
                        if path.endswith(".png"):
                            self.assertEqual((body,coding),(raw,None))
                            continue
                        self.assertEqual(coding,"gzip")
                        self.assertEqual(decompress(body),raw)
                        if size>1024:
                            self.assertLess(n,size)
                        self.assertEqual(request(path,["gzip"],"HEAD"),(b"","gzip",n))
                self.assertEqual(request("/app.js",["gzip","gzip;q=0"])[1],None)
                self.assertEqual(request("/api/analysis",["*;q=0"],expected=406),(b"",None,0))
                self.assertEqual(request("/unknown",["gzip"],expected=404),(b"",None,0))
                self.now += timedelta(seconds=2)
                latest = json.loads(decompress(request("/api/analysis",["gzip"])[0]))
                self.assertEqual(latest["asof"],self.now.isoformat())
                self.assertFalse(latest["orders_enabled"])
                self.assertEqual(latest["trials_path"],self.app.trial_path)
            finally:
                server.shutdown()
                thread.join(3)

    def test_cloud_preview_holds_requests_until_workspace_is_ready(self):
        self.check_preview_startup(fail=False)

    def test_cloud_preview_initialization_failure_closes_listener_without_details(self):
        self.check_preview_startup(fail=True)

    def check_preview_startup(self, *, fail):
        from agents import analysis_app

        reading, release = threading.Event(), threading.Event()
        servers, errors = [], []

        def bind(address, workspace):
            self.assertEqual(address, ("0.0.0.0", 0))
            server = WorkspaceServer(("127.0.0.1", 0), workspace)
            servers.append(server)
            return server

        def load(path):
            reading.set()
            if not release.wait(15):
                raise AssertionError("history never released")
            if fail:
                raise ValueError(str(path))
            return []

        def run():
            try:
                analysis_app.main()
            except BaseException as exc:
                errors.append(exc)

        def request(method, path):
            with closing(HTTPConnection(*servers[0].server_address, timeout=3)) as client:
                body = b'{"action":"private-marker"}' if method == "POST" else None
                client.request(method, path, body, {"Cookie":"session=private-marker",
                               "Content-Type":"application/json", "Origin":"https://preview.invalid"})
                response = client.getresponse()
                return response.status, response.headers, response.read()

        argv = ["app", "--cloud-preview", "--port", "0", "--history", "private-marker.csv",
                "--sandbox-dir", "private-marker-accounts"]
        with patch("sys.argv", argv), patch.dict("os.environ", CODEX_PREVIEW_HOST="preview.invalid"), \
                patch("sys.stderr", new_callable=StringIO) as logs, \
                patch.object(analysis_app, "WorkspaceServer", side_effect=bind), \
                patch.object(analysis_app, "read_history", side_effect=load), \
                patch.object(analysis_app, "Research", return_value=self.app), \
                patch.object(analysis_app, "Accounts") as accounts, \
                patch.object(analysis_app, "DeskStore") as desk, \
                patch.object(analysis_app, "Scheduler") as scheduler, \
                patch.object(self.app, "report", wraps=self.app.report) as report:
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            try:
                self.assertTrue(reading.wait(5))
                self.assertEqual(len(servers), 1)
                for method, path in [("HEAD","/"), ("GET","/dashboard"), ("GET","/api/analysis"),
                                     ("GET","/?private-marker"), ("POST","/api/desk"), ("POST","/api/sandbox")]:
                    status, headers, data = request(method, path)
                    self.assertEqual(status, 503)
                    self.assertEqual(headers.get("Cache-Control"), "no-store")
                    self.assertEqual(headers.get("Retry-After"), "3")
                    for name in ("X-Space-Bar-Workspace", "Set-Cookie", "Location"):
                        self.assertNotIn(name, headers)
                    self.assertNotIn("private-marker", str(headers) + data.decode())
                    self.assertEqual(bool(data), method != "HEAD")
                nonces = set()
                for path in ("/", "/dashboard", "/office3d"):
                    status, headers, data = request("GET", path)
                    self.assertEqual(status, 503)
                    self.assertIn("text/html", headers["Content-Type"])
                    self.assertNotIn(b"__NONCE__", data)
                    nonce = data.split(b'<script nonce="')[1].split(b'"')[0].decode()
                    nonces.add(nonce)
                    self.assertIn(f"script-src 'nonce-{nonce}'", headers["Content-Security-Policy"])
                    self.assertIn(f"style-src 'nonce-{nonce}'", headers["Content-Security-Policy"])
                    self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
                self.assertEqual(len(nonces), 3)
                report.assert_not_called()
                accounts.assert_not_called()
                desk.assert_not_called()
                scheduler.assert_not_called()
                release.set()
                if fail:
                    thread.join(5)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(len(errors), 1)
                    self.assertIsInstance(errors[0], SystemExit)
                    self.assertEqual(str(errors[0]), "Workspace initialization failed")
                    accounts.assert_not_called()
                else:
                    for _ in range(100):
                        status, headers, _ = request("HEAD", "/")
                        if status != 503:
                            break
                        thread.join(.05)
                    self.assertEqual(status, 200)
                    self.assertEqual(headers.get("X-Space-Bar-Workspace"), "1")
                    self.assertNotIn("Retry-After", headers)
                    status, _, data = request("GET", "/api/analysis")
                    self.assertEqual(status, 200)
                    self.assertFalse(json.loads(data)["orders_enabled"])
                    report.assert_called_once_with()
                    accounts.return_value.handle.assert_not_called()
                    scheduler.return_value.handle.assert_not_called()
            finally:
                release.set()
                if servers and thread.is_alive():
                    servers[0].shutdown()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(servers), 1)
            self.assertEqual(servers[0].fileno(), -1)
            self.assertNotIn("private-marker", logs.getvalue())
            if not fail:
                self.assertEqual(errors, [])

    def test_preview_reconnect_checks_static_root_without_starting_analysis(self):
        research = Mock(trial_path=None)
        with WorkspaceServer(("127.0.0.1",0),handler(research)) as server:
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for path,status in (("/",200),("/?token=ignored",404),("/worker.js",200)):
                    with closing(HTTPConnection(*server.server_address,timeout=3)) as client:
                        client.request("HEAD",path)
                        response = client.getresponse()
                        self.assertEqual(response.status,status)
                        self.assertEqual(response.read(),b"")
                        self.assertEqual(response.getheader("Cache-Control"),"no-store")
                        self.assertEqual(response.getheader("X-Space-Bar-Workspace"),"1" if path=="/" else None)
                        self.assertIsNone(response.getheader("Set-Cookie"))
                research.report.assert_not_called()
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def test_http_allowlist_and_security_headers(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for path in [*ASSETS,"/reader","/reader.js","/reader.html","/reader?file=x","/reader.css",
                             "/api/analysis",self.app.trial_path,"/.git/config","/../README.md",
                             "/three/three.module.min.js","/three/../account.js","/api/v1/orders","/api/analysis?symbol=ETH","/api/trials/bad"]:
                    with self.subTest(path=path):
                        client=HTTPConnection(*server.server_address,timeout=3)
                        client.request("GET",path)
                        res=client.getresponse()
                        expected=path in ASSETS or path in ("/api/analysis","/reader",self.app.trial_path)
                        self.assertEqual(res.status,200 if expected else 404)
                        self.assertEqual(res.getheader("Cache-Control"),"no-store")
                        self.assertIn("frame-ancestors 'none'",res.getheader("Content-Security-Policy"))
                        self.assertFalse(res.getheader("Access-Control-Allow-Origin"))
                        data=res.read()
                        self.assertEqual(bool(data),expected)
                        if path=="/reader":
                            self.assertIsNone(res.getheader("Set-Cookie"))
                            policy=res.getheader("Content-Security-Policy")
                            self.assertIn("default-src 'none'",policy)
                            self.assertIn("connect-src 'none'",policy)
                            self.assertNotIn("unsafe-inline",policy)
                            self.assertIn(policy.split("; frame-ancestors")[0].encode(),data)
                            for tag in (b'<script type="module">', b"<style>"):
                                raw=data.split(tag)[1].split(b"</")[0]
                                self.assertIn("sha256-"+b64encode(sha256(raw).digest()).decode(),policy)
                        client.close()
                client=HTTPConnection(*server.server_address,timeout=3)
                client.request("POST","/api/analysis")
                self.assertEqual(client.getresponse().status,405)
                client.close()
            finally:
                server.shutdown()
                thread.join(timeout=3)
