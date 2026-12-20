from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents import paper_room_trial as trial


def page(start, end):
    rows = [[str(ts), "100", "102", "99", "101", "20", "2020"]
            for ts in range(start, end, trial.INTERVAL_MS)]
    return json.dumps({"retCode": 0, "time": trial._now_ms(),
                       "result": {"symbol": "BTCUSDT", "category": "linear",
                                  "list": rows[::-1]}}).encode()


def stamp(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()*1000)


def fake_case(trades=35):
    summary = dict(closed_trades=trades, realized_pnl=1., return_pct=1., halted=False,
                   open_quantity=0., rejections=0)
    return {"rules": summary, "reviewed": summary,
            "rules_diagnostics": {"passive": {"excess_pct_points": 1.}},
            "reviewed_diagnostics": {"passive": {"excess_pct_points": 1.}}}


class TrialTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.plan = Path(root.name)/"plan.json"
        self.archive = Path(root.name)/"archive.json"
        self.digest = trial.register(self.plan, "2024-09-08")

    def test_pinned_plan_dates_and_exclusive_files(self):
        p = json.loads(self.plan.read_bytes())
        self.assertEqual(p["timing"], "HISTORICAL")
        self.assertEqual(p["training_start_ms"], stamp("2024-09-01"))
        self.assertEqual(p["end_exclusive_ms"], stamp("2024-09-29"))
        self.assertEqual(sha256(self.plan.read_bytes()).hexdigest(), self.digest)
        with self.assertRaises(FileExistsError):
            trial.register(self.plan, "2024-09-09")
        fetch = Mock(side_effect=page)
        trial.capture(self.plan, self.digest, self.archive, fetch=fetch)
        with self.assertRaises(FileExistsError):
            trial.capture(self.plan, self.digest, self.archive, fetch=fetch)
        self.assertEqual(fetch.call_count, 9)

    def test_future_or_partially_seen_test_does_not_fetch(self):
        later = self.plan.with_name("later.json")
        with patch.object(trial, "_now_ms", return_value=stamp("2024-09-07")):
            digest = trial.register(later, "2024-09-08")
        self.assertEqual(json.loads(later.read_bytes())["timing"], "FUTURE_TEST_WINDOW")
        for now in (stamp("2024-09-07"), stamp("2024-09-29")-1):
            with patch.object(trial, "_now_ms", return_value=now), self.assertRaisesRegex(
                    ValueError, "TRIAL_NOT_FINISHED"):
                trial.capture(later, digest, self.archive, fetch=Mock(side_effect=AssertionError))
        with self.assertRaisesRegex(ValueError, "PARTIAL_TEST_WINDOW"):
            trial._plan("2024-09-08", stamp("2024-09-08"))

    def test_file_changes_policy_drift_and_code_drift_block_before_capture(self):
        with patch.dict(trial.POLICY, stop=.03), self.assertRaisesRegex(ValueError, "PROTOCOL_CHANGED"):
            trial._verified(self.plan, self.digest)
        p = json.loads(self.plan.read_bytes())
        p["source_sha256"]["paper_room"] = "0"*64
        self.plan.write_bytes(trial._json(p))
        with self.assertRaisesRegex(ValueError, "DIGEST_MISMATCH"):
            trial._verified(self.plan, self.digest)
        new = sha256(self.plan.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "PROTOCOL_CHANGED"):
            trial._verified(self.plan, new)

    def test_incomplete_or_swapped_candles_are_never_published(self):
        def broken(start, end):
            raw = json.loads(page(start, end))
            raw["result"]["list"].pop()
            return json.dumps(raw).encode()
        for fetch in (broken, lambda start, end:page(start-300000, end-300000),
                      lambda *_:b"x"*(trial.PAGE_BYTES+1)):
            with self.assertRaises(ValueError):
                trial.capture(self.plan, self.digest, self.archive, fetch=fetch)
            self.assertFalse(self.archive.exists())
        later = Mock(side_effect=[page(stamp("2024-09-01"), stamp("2024-09-01")+trial.PAGE*300000),
                                  OSError("interruption")])
        with self.assertRaises(OSError):
            trial.capture(self.plan, self.digest, self.archive, fetch=later)
        self.assertFalse(self.archive.exists())

    def test_wrong_venue_product_and_unfinished_or_future_market_clock(self):
        start = stamp("2024-09-01")
        end = start+trial.PAGE*300000
        for field, value in (("symbol","ETHUSDT"), ("category","spot"),
                             ("time",stamp("2024-09-29")-1), ("time",trial._now_ms()+120000)):
            raw = json.loads(page(start,end))
            (raw if field=="time" else raw["result"])[field] = value
            with self.assertRaises(ValueError):
                trial._decode(json.dumps(raw).encode(), start, end, stamp("2024-09-29"), trial._now_ms())

    def test_reject_replaced_archive_reordering_and_cross_plan_reuse(self):
        pinned = trial.capture(self.plan, self.digest, self.archive, fetch=page)
        new_plan = self.plan.with_name("other.json")
        other = trial.register(new_plan, "2024-09-09")
        with patch.object(trial, "study", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "INVALID_TRIAL_CAPTURE"):
                trial.score(new_plan, other, self.archive, pinned)
            archive = json.loads(self.archive.read_bytes())
            archive["pages"].reverse()
            self.archive.write_bytes(trial._json(archive))
            with self.assertRaisesRegex(ValueError, "DIGEST_MISMATCH"):
                trial.score(self.plan, self.digest, self.archive, pinned)
            # The last page placed first contains no candle completed by the
            # first page cutoff. V225 rejects it before the exact range check.
            with self.assertRaisesRegex(ValueError, "STALE_OR_INSUFFICIENT_CANDLES"):
                trial.score(self.plan, self.digest, self.archive, sha256(self.archive.read_bytes()).hexdigest())

    def test_comparator_cannot_replace_candidate_and_stress_cannot_be_skipped(self):
        folds = [{"index": i, "base": fake_case(), "double_cost": fake_case(31)} for i in range(1,4)]
        folds[0]["base"]["reviewed_diagnostics"]["passive"]["excess_pct_points"] = None
        original = [{"fold": 3, "reasons": ["UNPROVEN_FORECAST"]}]
        failures = trial._screens({"folds": folds, "failures": original})
        self.assertEqual(len(original), 1)
        self.assertEqual([f["reasons"][0] for f in failures["reviewed"]],
                         ["UNPROVEN_FORECAST", "PASSIVE_NOT_BEATEN", "LOW_TOTAL_SAMPLE"])
        self.assertEqual(len(failures["rules"]), 1)
        self.assertEqual(failures["rules"][0]["scenario"], "double_cost")

    def test_full_offline_study_matches_registered_segments_and_cannot_approve(self):
        with patch("socket.socket", side_effect=AssertionError("network")):
            pinned = trial.capture(self.plan, self.digest, self.archive, fetch=page)
            report = trial.score(self.plan, self.digest, self.archive, pinned)
        self.assertEqual(report["screen"], "BLOCKED")
        self.assertFalse(report["independent_oos_verified"])
        self.assertFalse(report["orders_enabled"])
        self.assertFalse(report["strategy_approved"])
        self.assertFalse(report["live_trading_approved"])
        self.assertEqual(len(report["walk_forward"]["folds"]), 3)
        for i, fold in enumerate(report["walk_forward"]["folds"]):
            self.assertEqual(fold["test_first_ms"], stamp("2024-09-08")+i*7*86400000)
            self.assertEqual(fold["training_last_ms"]+300000, fold["test_first_ms"])
            self.assertEqual(fold["base"]["reviewed"]["closed_trades"], 0)
