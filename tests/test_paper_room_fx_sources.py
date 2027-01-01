"""No network. Exercise the opt-in collector and its independent clock."""
from datetime import datetime, timezone
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_bls_sources import response
    from .test_paper_room_fx import AT, fx, receipt, sample, ms
else:
    from test_paper_room_bls_sources import response
    from test_paper_room_fx import AT, fx, receipt, sample, ms


class PublicFXHTTP(TestCase):
    def test_historical_xml_only_with_bounded_fixed_get(self):
        opener = self.enterContext(patch.object(sources, "build_opener"))
        read = opener.return_value.open
        url = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
        raw = sample()
        for mime in ("application/xml; charset=UTF-8", "text/xml"):
            read.return_value = response(url, raw, mime)
            self.assertEqual(sources._fetch("fx"), raw)
            self.assertTrue(read.return_value.closed)
        req, = read.call_args.args
        self.assertEqual((req.full_url, req.get_method(), req.data), (url, "GET", None))
        self.assertEqual(req.header_items(), [("Accept", "application/xml,text/xml")])
        self.assertEqual(read.call_args.kwargs["timeout"], 6)
        handler, = opener.call_args.args
        self.assertIsNone(handler.redirect_request(req, None, 302, "", {}, "https://invalid.test"))
        duplicate = response(url, raw, mime)
        duplicate.headers["Content-Type"] = mime
        for bad in (response(url, raw, None), duplicate, response(url, raw, "text/html"),
                    response(url, raw, "text/xml; charset=UTF-16"), response(url, raw, mime, 206),
                    response("https://invalid.test", raw, mime), response(url, raw.ljust(fx.SIZE_LIMIT+1), mime)):
            read.return_value = bad
            with self.assertRaises(ValueError):
                sources._fetch("fx")
            self.assertTrue(bad.closed)


class PublicFXPoll(TestCase):
    def setUp(self):
        self.ms = AT
        self.thread = self.enterContext(patch.object(sources, "Thread"))
        self.fetch = self.enterContext(patch.object(sources, "_fetch"))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.ms/1000))
        self.reader = sources.Sources(self.clock, fx=True)

    def clock(self):
        return datetime.fromtimestamp(self.ms/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def run_worker(self, body):
        task, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == "fx"]
        self.thread.reset_mock()
        self.fetch.reset_mock()
        self.fetch.side_effect = body if isinstance(body, Exception) or callable(body) else None
        self.fetch.return_value = body
        task["target"](*task["args"])
        self.fetch.assert_called_once_with("fx")
        return self.poll()

    def test_opt_in_only_consumes_a_single_worker_and_preserves_receipt_date(self):
        disabled = sources.Sources(self.clock).poll(self.clock(), {}, blocked=True)
        self.assertNotIn("fx", disabled["source_coverage"])
        self.thread.reset_mock()
        for _ in range(3):
            now = self.poll()
            status = now["source_coverage"]
            self.assertEqual((status["fx"], status["trades"]), ("COLLECTING", "RATE_LIMIT"))
            self.assertNotIn("fx", now["sources"])
        first = self.run_worker(sample())
        self.assertEqual(first["sources"]["fx"], receipt(AT))
        self.assertEqual(first["source_coverage"]["fx"], "READY")
        first["sources"]["fx"]["current"]["krw"] = "-1"
        for age in (0, I, fx.MAX_AGE_MS):
            self.ms = AT + age
            self.assertEqual(self.poll()["sources"]["fx"], receipt(AT))
        self.thread.assert_not_called()
        self.ms += 1
        data = self.poll()
        self.assertEqual(data["source_coverage"]["fx"], "COLLECTING")
        self.assertNotIn("fx", data["sources"])
        failed = self.run_worker(b'malformed')
        self.assertEqual(failed["source_coverage"]["fx"], "INVALID")
        self.assertNotIn("fx", failed["sources"])
        self.thread.assert_not_called()

    def test_fx_cooldown_separate_from_bybit_and_bls(self):
        self.reader = sources.Sources(self.clock, fx=True, bls=True)
        state = self.poll()["source_coverage"]
        self.assertEqual(state["cpi"], "COLLECTING")
        self.assertEqual(state["fx"], "COLLECTING")
        limited = self.run_worker(HTTPError(fx.URL, 429, "private", {"Retry-After": "600"}, BytesIO(b"private")))
        self.assertEqual(limited["source_coverage"]["fx"], "RATE_LIMIT")
        self.assertNotIn("private", str(limited))
        self.assertEqual(self.reader.wait, (0, None))
        self.assertNotIn("bls", self.reader._wait)
        self.ms += I
        self.assertEqual(self.poll()["source_coverage"]["fx"], "RATE_LIMIT")
        self.thread.assert_not_called()
        self.ms += I
        self.assertEqual(self.poll()["source_coverage"]["fx"], "COLLECTING")
        self.assertEqual(self.run_worker(sample())["sources"]["fx"], receipt(self.ms))

    def test_stale_calendar_suppresses_cached_receipt_before_two_hours(self):
        self.ms = ms("2027-01-05T22:55:20")
        self.poll()
        self.assertEqual(self.run_worker(sample())["source_coverage"]["fx"], "READY")
        self.ms = ms("2027-01-05T23:00:00")
        self.assertEqual(self.poll()["source_coverage"]["fx"], "EXPIRED")
        self.assertNotIn("fx", self.poll()["sources"])
        self.ms += 20_000
        self.assertEqual(self.poll()["source_coverage"]["fx"], "COLLECTING")
        self.assertEqual(self.run_worker(sample())["source_coverage"]["fx"], "EXPIRED")
        self.assertNotIn("fx", self.poll()["sources"])

    def test_mid_request_clock_jump_and_server_failure_do_not_publish_data(self):
        self.poll()

        def delayed(key):
            self.ms = AT//I*I + I
            return sample()

        expired = self.run_worker(delayed)
        self.assertNotIn("fx", expired["sources"])
        # The worker expired in the old slot. This is already the next
        # slot, where admission has not started yet.
        self.assertEqual(self.reader._status["fx"], "EXPIRED")
        self.assertEqual(expired["source_coverage"]["fx"], "WAITING")
        self.ms += 20_000
        self.assertEqual(self.poll()["source_coverage"]["fx"], "COLLECTING")
        unavailable = self.run_worker(TimeoutError())
        self.assertEqual(unavailable["source_coverage"]["fx"], "FAILED")
        self.assertNotIn("fx", unavailable["sources"])
