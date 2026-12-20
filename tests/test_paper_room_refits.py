from collections import OrderedDict
from dataclasses import asdict
import json
import subprocess
import unittest
from unittest.mock import patch
import zlib

from agents import paper_room_refits as refits
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_daily import DailyModels, DAY_BARS, _fit_window

if __package__:
    from .test_paper_room_advisors import history
else:
    from test_paper_room_advisors import history


class MonitorRefitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows = history(TRAIN_BARS+DAY_BARS*3+1)
        cls.base = DailyModels.from_history(rows[:TRAIN_BARS])
        cls.session = rows[TRAIN_BARS-54:]
        cls.expected = cls.base.bind(cls.session)
        cls.windows = [json.dumps(rows[i:i+TRAIN_BARS],sort_keys=True)
                       for i in range(0,DAY_BARS*4,DAY_BARS)]

    def setUp(self):
        self.model = refits.MonitorDaily(self.base.seed)
        fresh = patch.object(refits,"_CACHE",OrderedDict())
        self.cache = fresh.start()
        self.addCleanup(fresh.stop)

    def test_single_clean_helper_and_identical_fits_in_signal_order(self):
        with patch.object(subprocess,"run",wraps=subprocess.run) as run, \
             patch.object(refits,"_fit_window",wraps=_fit_window) as local:
            self.assertEqual(self.model.bind(self.session),self.expected)
            self.assertEqual(self.model.bind(self.session),self.expected)
            self.assertEqual(run.call_count,1)
            self.assertEqual([c.args[0] for c in local.call_args_list],self.windows[::2])
            options = run.call_args.kwargs
            self.assertEqual(options["env"],{})
            self.assertTrue(options["close_fds"] and options["check"])
            self.assertEqual(zlib.decompress(options["input"]).decode().splitlines(),self.windows[1::2])
            self.assertEqual(list(self.cache),self.windows)

    def test_full_window_key_and_no_helper_for_one_changed_fit(self):
        self.model.bind(self.session)
        altered = [dict(row) for row in self.session]
        with patch.object(refits,"_batch",side_effect=AssertionError):
            altered[-1]["volume"] += 4
            self.assertEqual(self.model.bind(altered),self.expected)
            altered[-2]["volume"] += 1
            result = self.model.bind(altered)
            self.assertEqual(result.panels[:-1],self.expected.panels[:-1])
            self.assertNotEqual(result.active.training_sha256,self.expected.active.training_sha256)
            self.assertEqual(self.model.bind(self.session),self.expected)

    def test_alternating_full_books_keep_both_fits_and_evict_the_oldest_window(self):
        n = len(range(0,refits.MAX_BARS,DAY_BARS))
        left = [f"primary-{i}" for i in range(n)]
        right = [f"reference-{i}" for i in range(n)]
        new = "revised"
        values = {key:object() for key in left+right+[new]}
        trained = []
        def train(windows):
            trained.extend(windows)
            return {key:values[key] for key in windows}

        with patch.object(refits,"_train_missing",side_effect=train):
            for windows in (left,right,left,right,left):
                self.assertEqual(self.model._fits(windows),[values[key] for key in windows])
            self.assertEqual(trained,left+right)
            self.assertEqual(self.model._fits([new]),[values[new]])
            self.assertEqual(list(self.cache),right[1:]+left+[new])
            self.assertEqual(self.model._fits(right),[values[key] for key in right])
            self.assertEqual(trained,left+right+[new,right[0]])
            self.assertEqual(len(self.cache),2*n)

    def test_truncated_reordered_and_failed_batches_use_complete_serial_results(self):
        records = [json.dumps(asdict(panel)).encode() for panel in self.expected.panels[1::2]]
        duplicate = records[0].replace(b'"observations":',b'"observations":42,"observations":',1)
        for fault in (OSError(),subprocess.TimeoutExpired("helper",25),b"{}",records[0],
                      duplicate+b"\n"+records[1],
                      b"\n".join(reversed(records)),b"\n".join(records+[records[0]])):
            self.cache.clear()
            with self.subTest(fault=type(fault)),patch.object(subprocess,"run") as run:
                if isinstance(fault,bytes):
                    run.return_value.stdout = fault
                else:
                    run.side_effect = fault
                with patch.object(refits,"_fit_window",wraps=_fit_window) as local:
                    self.assertEqual(self.model.bind(self.session),self.expected)
                    self.assertCountEqual([c.args[0] for c in local.call_args_list],self.windows)

    def test_reject_inconsistent_trader_metadata_and_lost_coefficients(self):
        response = json.dumps(asdict(self.expected.panels[1]))
        for change in ({"weights":[]},{"weights":[[0.]*4]*2},{"weights":[[float("nan")]*4]*3},
                       {"name":"ECHO"},{"observations":500},{"trained_through_ms":0},
                       {"trained_through_ms":float(self.expected.panels[1].models[0].trained_through_ms)},
                       {"extra":True}):
            row = json.loads(response)
            row["models"][0].update(change)
            with self.assertRaisesRegex(ValueError,"INVALID_FITTED_MODEL"):
                refits._unpack(self.windows[1],row)

    def test_local_failure_cannot_cache_a_partial_batch(self):
        with patch.object(refits,"_batch",return_value={}), \
             patch.object(refits,"_fit_window",side_effect=ValueError("MODEL_FAILED")) as local:
            with self.assertRaisesRegex(ValueError,"MODEL_FAILED"):
                self.model.bind(self.session)
            local.assert_called_once()
            self.assertFalse(self.cache)
