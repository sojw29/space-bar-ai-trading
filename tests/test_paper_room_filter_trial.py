"""Offline registration, evidence binding and repeatability of paper comparisons."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents import paper_room_filter_trial as filters
from agents import paper_room_trial as trial
from agents.analysis_app import filter_comparison
if __package__:
    from .test_paper_room_trial import page, stamp
else:
    from test_paper_room_trial import page, stamp


class FilterTrialTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plan, self.protocol, self.capture = [self.root / (k+".json") for k in ("plan", "protocol", "archive")]
        self.digest = trial.register(self.plan, "2024-09-08")
        self.prep = self.plan, self.digest, self.protocol
        self.pinned = filters.register(*self.prep)
        self.archive = trial.capture(self.plan, self.digest, self.capture, fetch=page)
        self.args = *self.prep, self.pinned, self.capture, self.archive

    def test_future_requires_early_freeze_and_closed_end_before_price_access(self):
        plan, other = self.root/"next", self.root/"new"
        with patch.object(trial, "_now_ms", return_value=stamp("2024-08-31")):
            digest = trial.register(plan, "2024-09-08")
            pinned = filters.register(plan, digest, other)
        with patch.object(trial, "_now_ms", return_value=stamp("2024-09-01")):
            with self.assertRaisesRegex(ValueError, "LATE_FILTER_REGISTRATION"):
                filters.register(plan, digest, self.root/"late")
        with patch.object(trial, "_now_ms", return_value=stamp("2024-09-29")-1), \
                patch.object(filters, "study", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "TRIAL_NOT_FINISHED"):
                filters.score(plan, digest, other, pinned, self.root/"absent", self.archive)

    def test_pinned_sources_and_pairing_cannot_be_replaced(self):
        with self.assertRaises(FileExistsError):
            filters.register(*self.prep)
        with patch.object(filters, "EXTRA", filters.EXTRA[:-1]):
            with self.assertRaisesRegex(ValueError, "FILTER_PROTOCOL_CHANGED"):
                filters.score(*self.args)
        with patch.object(trial, "score", return_value=dict(walk_forward={"input_sha256": "0"*64})):
            with self.assertRaisesRegex(ValueError, "UNPAIRED_FILTER_CAPTURE"):
                filters.score(*self.args)
        with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
            filter_comparison(self.root, self.pinned, "1"*64)
        self.capture.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
            filters.score(*self.args)

    def test_projection_and_restore_require_reproducible_result(self):
        # Keep the real page parser and both digest comparisons. Substitute only
        # the expensive parent model fit and the study's opportunity generator.
        def parent(rows):
            key = sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()
            return dict(input_sha256=key)

        with patch.object(trial, "study", side_effect=parent), \
                patch.object(trial, "_screens", return_value={"reviewed":["LOW_SAMPLE"]}), \
                patch("agents.paper_room_filter_study._period", return_value=[]):
            baseline = filters.score(*self.args)
            self.assertEqual((baseline["timing"], baseline["screen"]), ("HISTORICAL", "BLOCKED"))
            self.assertFalse(baseline["orders_enabled"] or baseline["strategy_approved"] or baseline["validated_edge"])
            self.assertFalse(baseline["used_for_book"] or baseline["weights_changed"] or baseline["independent_oos_verified"])
            projection = filter_comparison(self.root, self.pinned, self.archive)
            self.assertEqual(projection["comparison"]["totals"], baseline["comparison"]["totals"])
            for text in (str(self.root), '"pages"', '"cases"', '"limitations"'):
                self.assertNotIn(text, json.dumps(projection))
            original, restored = self.root/"report", self.root/"restored"
            digest = trial._write_new(original, baseline)
            self.assertEqual(filters.restore(original, digest, restored, *self.args), digest)
            self.assertEqual(restored.read_bytes(), original.read_bytes())
            with self.assertRaises(FileExistsError):
                filters.restore(original, digest, restored, *self.args)
            tampered = self.root/"changed"
            other = trial._write_new(tampered, dict(baseline, strategy_approved=True))
            with self.assertRaisesRegex(ValueError, "FILTER_REPLAY_MISMATCH"):
                filters.restore(tampered, other, self.root/"unauthorized", *self.args)
            self.assertFalse((self.root/"unauthorized").exists())

    def test_saved_experiments_do_not_share_a_single_candle(self):
        root = Path(__file__).resolve().parents[1]/"docs"/"paper_room_trials"
        december = json.loads((root/"forward-2026-12.json").read_bytes())
        historical, forward = plans = [
            json.loads((root/"filters"/name/"plan.json").read_bytes())
            for name in ("historical-2026-11", "forward-2027-01")]
        self.assertLessEqual(historical["end_exclusive_ms"], december["training_start_ms"])
        self.assertLessEqual(december["end_exclusive_ms"], forward["training_start_ms"])
        for name, plan in zip(("historical-2026-11", "forward-2027-01"), plans):
            path = root/"filters"/name
            protocol = json.loads((path/"protocol.json").read_bytes())
            self.assertEqual(sha256((path/"plan.json").read_bytes()).hexdigest(), protocol["plan_sha256"])
            self.assertEqual(protocol["timing"], plan["timing"])
            if name.startswith("forward"):
                self.assertLess(protocol["registered_ms"], plan["training_start_ms"])
            else:
                self.assertGreaterEqual(plan["registered_ms"], plan["end_exclusive_ms"])
            self.assertFalse(plan["orders_enabled"] or protocol["weights_changed"])
