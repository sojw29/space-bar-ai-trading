"""No network. BLS public documents use one serialized venue and separate release cutoffs."""
from datetime import datetime, timezone
from email.message import Message
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_bls as bls, analysis_sources as sources
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_bls import CPI, JOBS, ms
else:
    from test_paper_room_bls import CPI, JOBS, ms


def response(url, body, content="text/html; charset=UTF-8", status=200):
    stream = BytesIO(body)
    stream.url, stream.status, stream.headers = url, status, Message()
    if content is not None:
        stream.headers["Content-Type"] = content
    return stream


class PublicReleaseHTTP(TestCase):
    def test_fixed_bls_endpoints_html_only_and_bounded(self):
        opener = self.enterContext(patch.object(sources, "build_opener"))
        read = opener.return_value.open
        for key, doc in [("cpi", CPI), ("empsit", JOBS)]:
            url = f"https://www.bls.gov/news.release/{key}.htm"
            read.return_value = response(url, doc)
            self.assertEqual(sources._fetch(key), doc)
            self.assertTrue(read.return_value.closed)
            req, = read.call_args.args
            self.assertEqual((req.full_url, req.data, req.get_method()), (url, None, "GET"))
            self.assertEqual(req.header_items(), [("Accept", "text/html")])
            self.assertEqual(read.call_args.kwargs["timeout"], 6)
            redirect, = opener.call_args.args
            self.assertIsNone(redirect.redirect_request(req, None, 302, "", {}, "https://invalid.test"))
            duplicate = response(url, doc)
            duplicate.headers["Content-Type"] = "text/html"
            for bad in (response(url, doc, None), duplicate, response(url, doc, "application/json"),
                        response(url, doc, "text/html;charset=utf-16"), response(url, doc, status=206),
                        response("https://invalid.test", doc), response(url, b"x"*(bls.SIZE_LIMIT+1))):
                read.return_value = bad
                with self.assertRaises(ValueError):
                    sources._fetch(key)
                self.assertTrue(bad.closed)


class PublicReleasePoll(TestCase):
    def setUp(self):
        self.stamp = ms("2027-01-01T11:05:20")
        self.thread = self.enterContext(patch.object(sources, "Thread"))
        self.fetch = self.enterContext(patch.object(sources, "_fetch"))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.stamp/1000))
        self.reader = sources.Sources(self.clock, bls=True)

    def clock(self):
        return datetime.fromtimestamp(self.stamp/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def collect(self, key, data):
        task, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == key]
        self.thread.reset_mock()
        self.fetch.reset_mock()
        self.fetch.side_effect = data if isinstance(data, Exception) else None
        self.fetch.return_value = data
        task["target"](*task["args"])
        self.fetch.assert_called_once_with(key)
        return self.poll()

    def test_opt_in_serialization_cache_and_expiry(self):
        default = sources.Sources(self.clock).poll(self.clock(), {}, blocked=True)
        self.assertTrue(bls.URLS.keys().isdisjoint(default["source_coverage"]))
        self.thread.reset_mock()
        for _ in range(4):
            status = self.poll()["source_coverage"]
            self.assertEqual((status["cpi"], status["empsit"]), ("COLLECTING", "WAITING"))
        first = self.collect("cpi", CPI)
        self.assertEqual(first["source_coverage"]["empsit"], "COLLECTING")
        both = self.collect("empsit", JOBS)
        for key in bls.URLS:
            self.assertEqual(both["source_coverage"][key], "READY")
            item = both["sources"][key]
            self.assertTrue(sources.accepted(key, item, self.stamp//I*I, self.stamp, None))
            self.assertFalse(sources.accepted(key, dict(item, issue="wrong"), self.stamp//I*I, self.stamp, None))
        both["sources"]["cpi"]["issue"] = "tampered"
        self.stamp += bls.MAX_AGE_MS
        self.assertEqual(self.poll()["sources"]["cpi"]["issue"], "USDL-26-1764")
        self.assertEqual(self.poll()["sources"]["empsit"]["nonfarm_change"], -6000)
        self.assertFalse(self.thread.call_count)
        self.stamp += 1
        expired = self.poll()
        self.assertNotIn("cpi", expired["sources"])
        self.assertNotIn("empsit", expired["sources"])
        self.assertEqual(expired["source_coverage"]["cpi"], "COLLECTING")
        bad = self.collect("cpi", b"<html>error</html>")
        self.assertEqual(bad["source_coverage"]["cpi"], "INVALID")
        self.assertNotIn("cpi", bad["sources"])

    def test_scheduled_job_release_before_cache_expiry_is_a_hard_boundary(self):
        boundary = ms("2027-01-08T13:30")
        self.stamp = boundary - 30_000
        self.poll()
        self.collect("cpi", CPI)
        self.assertEqual(self.collect("empsit", JOBS)["source_coverage"]["empsit"], "READY")
        self.stamp = boundary
        expired = self.poll()
        self.assertIn("cpi", expired["sources"])
        self.assertNotIn("empsit", expired["sources"])
        self.assertEqual(expired["source_coverage"]["empsit"], "EXPIRED")
        self.stamp += 20_000
        self.assertEqual(self.poll()["source_coverage"]["empsit"], "COLLECTING")
        invalid = self.collect("empsit", JOBS)
        self.assertEqual(invalid["source_coverage"]["empsit"], "INVALID")
        self.assertNotIn("empsit", invalid["sources"])
        self.assertEqual(invalid["source_coverage"]["cpi"], "READY")

    def test_bls_retry_after_stays_at_bls_and_cannot_revive_old_data(self):
        self.poll()
        failure = HTTPError(bls.URLS["cpi"], 429, "private", {"Retry-After": "600"}, BytesIO(b"private"))
        for status in (self.collect("cpi", failure)["source_coverage"], self.poll()["source_coverage"]):
            self.assertEqual((status["cpi"], status["empsit"]), ("RATE_LIMIT", "RATE_LIMIT"))
            self.assertNotIn("private", str(status))
        self.assertEqual(self.reader.wait, (0, None))
        self.stamp += I
        self.assertEqual(self.poll()["source_coverage"]["empsit"], "RATE_LIMIT")
        self.thread.assert_not_called()
        self.stamp += I
        self.assertEqual(self.poll()["source_coverage"]["cpi"], "COLLECTING")
        self.assertEqual(self.collect("cpi", CPI)["source_coverage"]["cpi"], "READY")
        cached = self.collect("empsit", HTTPError(bls.URLS["empsit"], 503, "private",
                                                   {"Retry-After": "700"}, BytesIO()))
        self.assertEqual(cached["source_coverage"]["empsit"], "FAILED")
        self.stamp += I
        self.assertEqual(self.poll()["source_coverage"]["cpi"], "READY")
        self.assertEqual(self.poll()["source_coverage"]["empsit"], "FAILED")
        self.assertEqual(self.reader.wait, (0, None))
        self.thread.assert_not_called()

    def test_worker_crossing_close_drops_document(self):
        self.poll()
        def delayed(key):
            self.stamp += I
            return CPI
        self.fetch.side_effect = delayed
        task, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == "cpi"]
        task["target"](*task["args"])
        moved = self.poll()
        self.assertNotIn("cpi", moved["sources"])
        self.assertEqual(moved["source_coverage"]["cpi"], "COLLECTING")
