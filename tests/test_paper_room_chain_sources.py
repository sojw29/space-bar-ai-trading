"""BTC aggregate fetches are public, read-only, isolated and bound to one close."""
from datetime import datetime, timezone
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_chain as chain, analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_bls_sources import response
    from .test_paper_room_chain import AT, CLOSE, receipt, sample
else:
    from test_paper_room_bls_sources import response
    from test_paper_room_chain import AT, CLOSE, receipt, sample


class BlockHTTP(TestCase):
    def test_only_the_fixed_bounded_json_get_is_allowed(self):
        opener = self.enterContext(patch.object(sources, "build_opener"))
        read = opener.return_value.open
        url = "https://mempool.space/api/v1/blocks"
        mime = "application/json; charset=utf-8"
        raw = json.dumps(sample(AT)).encode()
        read.return_value = response(url, raw, mime)
        self.assertEqual(sources._fetch("onchain"), sample(AT))
        req, = read.call_args.args
        self.assertEqual((req.full_url, req.get_method(), req.data), (url, "GET", None))
        self.assertEqual(req.header_items(), [("Accept", "application/json")])
        self.assertEqual(read.call_args.kwargs["timeout"], 6)
        handler, = opener.call_args.args
        self.assertIsNone(handler.redirect_request(req, None, 302, "", {}, "https://invalid.test"))
        duplicate = response(url, raw, mime)
        duplicate.headers["Content-Type"] = mime
        for bad in (response(url, raw, None), duplicate, response(url, raw, "text/html"),
                    response(url, raw, "application/json; charset=UTF-16"), response(url, raw, mime, 206),
                    response("https://invalid.test", raw, mime),
                    response(url, raw.ljust(chain.SIZE_LIMIT+1), mime),
                    response(url, b'[{"tx_count":0,"tx_count":1}]', mime), response(url, b'[NaN]', mime)):
            read.return_value = bad
            with self.assertRaises(ValueError):
                sources._fetch("onchain")
            self.assertTrue(bad.closed)


class BlockPoll(TestCase):
    def setUp(self):
        self.ms = AT
        self.thread = self.enterContext(patch.object(sources, "Thread"))
        self.fetch = self.enterContext(patch.object(sources, "_fetch"))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.ms/1000))
        self.reader = sources.Sources(self.clock, onchain=True)

    def clock(self):
        return datetime.fromtimestamp(self.ms/1000, timezone.utc)

    def poll(self):
        # Bybit blocked. The separate blocks venue may still run.
        return self.reader.poll(self.clock(), {}, blocked=True)

    def run_worker(self, body):
        task, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == "onchain"]
        self.thread.reset_mock()
        self.fetch.reset_mock()
        self.fetch.side_effect = body if isinstance(body, Exception) or callable(body) else None
        self.fetch.return_value = body
        task["target"](*task["args"])
        self.fetch.assert_called_once_with("onchain")
        return self.poll()

    def test_disabled_by_default_single_read_per_close_and_no_old_receipt_on_failure(self):
        old = sources.Sources(self.clock).poll(self.clock(), {}, blocked=True)
        self.assertNotIn("onchain", old["source_coverage"])
        for _ in range(3):
            state = self.poll()["source_coverage"]
            self.assertEqual((state["onchain"], state["trades"]), ("COLLECTING", "RATE_LIMIT"))
        current = self.run_worker(sample(self.ms))
        self.assertEqual(current["sources"]["onchain"], receipt(AT))
        self.assertEqual(current["source_coverage"]["onchain"], "READY")
        current["sources"]["onchain"]["blocks"].clear()
        self.assertEqual(self.poll()["sources"]["onchain"], receipt(AT))
        self.thread.assert_not_called()
        self.ms = CLOSE + I
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "EXPIRED")
        self.ms = AT + I
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "COLLECTING")
        bad = self.run_worker([])
        self.assertNotIn("onchain", bad["sources"])
        self.assertEqual(bad["source_coverage"]["onchain"], "INVALID")
        self.thread.assert_not_called()

    def test_cooldown_not_shared_with_bybit_and_recovery_on_fresh_page(self):
        self.poll()
        error = HTTPError(chain.URL, 429, "private", {"Retry-After": "600"}, BytesIO(b"private"))
        limited = self.run_worker(error)
        self.assertEqual(limited["source_coverage"]["onchain"], "RATE_LIMIT")
        self.assertNotIn("private", str(limited))
        self.assertEqual(self.reader.wait, (0, None))
        self.ms += I
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "RATE_LIMIT")
        self.thread.assert_not_called()
        self.ms += I
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "COLLECTING")
        self.assertEqual(self.run_worker(sample(self.ms))["sources"]["onchain"], receipt(self.ms))

    def test_stale_tip_expires_on_read_or_later_in_same_slot(self):
        self.poll()
        raw = sample(self.ms)
        raw[0]["timestamp"] = self.ms//1000 - 7200
        self.assertEqual(self.run_worker(raw)["source_coverage"]["onchain"], "READY")
        self.ms += 1
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "EXPIRED")
        self.assertNotIn("onchain", self.poll()["sources"])
        self.thread.assert_not_called()
        self.ms += I
        self.poll()
        result = self.run_worker(raw)
        self.assertEqual(result["source_coverage"]["onchain"], "EXPIRED")
        self.assertNotIn("onchain", result["sources"])

    def test_late_worker_cannot_supply_the_following_close(self):
        self.poll()

        def delayed(key):
            self.ms = CLOSE + I
            return sample(self.ms)

        expired = self.run_worker(delayed)
        self.assertNotIn("onchain", expired["sources"])
        self.ms += 20_000
        self.assertEqual(self.poll()["source_coverage"]["onchain"], "COLLECTING")
        self.assertEqual(self.run_worker(TimeoutError())["source_coverage"]["onchain"], "FAILED")
