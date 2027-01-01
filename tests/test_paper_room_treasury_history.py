"""A previous-month Treasury receipt is a dashboard note, never a live yield."""
from datetime import datetime, timezone
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_sources as sources, analysis_treasury as ust
from agents.analysis_team_session import frame
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_sources import response
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import _feed, _ms, _row, sample
else:
    from test_paper_room import candles
    from test_paper_room_sources import response
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import _feed, _ms, _row, sample


JAN = _ms("2027-01-01T05:00:00Z")
CURRENT = ust.url(JAN)
PREVIOUS = ust.url(JAN-1)
DEC = sample("2026-12-31", "2026-12-31T20:46:01Z")


def failure(code=404, url=CURRENT, **headers):
    return HTTPError(url, code, "untrusted", headers, BytesIO(b"private error body"))


class PreviousCurve(TestCase):
    def test_only_new_receipts_after_the_new_york_month_changes(self):
        for midnight, doc in ((JAN, DEC), (_ms("2026-07-01T04:00:00Z"),
                                           sample("2026-06-30", "2026-06-30T19:45:00Z"))):
            self.assertEqual(ust.previous_url(midnight), ust.url(midnight-1))
            old = ust.parse(doc, midnight-1)
            self.assertFalse(ust.valid_previous(old, midnight, midnight))
            with self.assertRaises(ValueError):
                ust.parse(doc, midnight)
            item = ust.parse_previous(doc, midnight+1)
            self.assertEqual(item, dict(old, received_ms=midnight+1))
            self.assertFalse(ust.valid(item, midnight, midnight+1))
            self.assertTrue(ust.valid_previous(item, midnight, midnight+1))
            self.assertFalse(ust.valid_previous(item, midnight, midnight))
            self.assertFalse(ust.valid_previous(item, midnight+I, midnight+I))
            self.assertFalse(ust.valid_previous(item, midnight, midnight+I))

    def test_strict_calendar_age_and_complete_atom_validation(self):
        fifth = JAN+4*86400000
        self.assertEqual(ust.previous_url(fifth), PREVIOUS)
        self.assertEqual(ust.parse_previous(DEC, fifth)["date"], "2026-12-31")
        with self.assertRaises(ValueError):
            ust.previous_url(fifth+86400000)
        with self.assertRaises(ValueError):
            ust.parse_previous(DEC, fifth+86400000)
        current = sample("2027-01-01", "2027-01-01T05:00:01Z")
        updated = "2026-12-31T20:46:01Z"
        older = _row("2026-12-30", updated, 386)
        last = _row("2026-12-31", updated)
        row = ust.parse_previous(_feed(updated, last, older), JAN)
        self.assertEqual(row["date"], "2026-12-31")
        for doc, now in ((current, JAN+1000), (sample(), fifth), (sample(updated="2027-01-01T05:00:01Z"), JAN),
                         (_feed(updated, older, last, last), JAN), (_feed(updated, last, older.replace("4.85", "N/A")), JAN),
                         (_feed(updated, last, older.replace("2026-12-30", "2026-11-30")), JAN)):
            with self.assertRaises(ValueError):
                ust.parse_previous(doc, now)
        for change in (dict(received_ms=True), dict(updated_ms=JAN+1), dict(source="OTHER"),
                       dict(date="2027-01-01"), dict(two_pct=True), dict(ten_pct=2.1234567), dict(extra="url")):
            self.assertFalse(ust.valid_previous(dict(row, **change), JAN, JAN))


class HistoryWorker(TestCase):
    def setUp(self):
        self.now = JAN+20000
        self.threads = self.enterContext(patch.object(sources, "Thread"))
        self.open = self.enterContext(patch.object(sources, "build_opener")).return_value.open
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.now/1000))
        self.reader = sources.Sources(self.clock, treasury=True)

    def clock(self):
        return datetime.fromtimestamp(self.now/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def collect(self, *responses, times=()):
        first = self.poll()["source_coverage"]
        self.assertEqual(first["treasury"], "COLLECTING")
        self.assertNotIn("treasury_history", first)
        task, = [c.kwargs for c in self.threads.call_args_list if c.kwargs["args"][0] == "treasury"]
        self.threads.reset_mock()
        self.open.reset_mock()

        def request(req, *, timeout):
            i = self.open.call_count-1
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(timeout, 6)
            if i < len(times):
                self.now = times[i]
            result = responses[i]
            if isinstance(result, HTTPError):
                raise result
            return result

        self.open.side_effect = request
        task["target"](*task["args"])
        self.assertEqual(self.open.call_count, len(responses))
        self.assertTrue(all(r.closed for r in responses))
        return self.poll()

    def test_new_history_never_substitutes_for_a_current_observation(self):
        view = self.collect(failure(), response(PREVIOUS, DEC))
        self.assertEqual([call.args[0].full_url for call in self.open.call_args_list], [CURRENT, PREVIOUS])
        coverage = view["source_coverage"]
        self.assertEqual((coverage["treasury"], coverage["treasury_error"]), ("FAILED", "HTTP_404"))
        expected = ust.parse_previous(DEC, self.now)
        self.assertEqual(coverage["treasury_history"], expected)
        self.assertFalse({"treasury", "treasury_history"} & view["sources"].keys())
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = JAN-(len(bars)-i)*I
        inputs = frame(dict(report(bars), **view))["inputs"]
        self.assertFalse({"treasury", "treasury_history", "treasury_error"} & inputs.keys())
        coverage["treasury_history"]["ten_pct"] = 42.
        self.assertEqual(self.poll()["source_coverage"]["treasury_history"], expected)
        self.assertEqual(self.open.call_count, 2)
        self.now = JAN+I
        self.assertNotIn("treasury_history", self.poll()["source_coverage"])
        self.now = _ms("2027-01-04T22:00:20Z")
        recovered = self.collect(response(CURRENT, sample("2027-01-04", "2027-01-04T21:45:00Z")))
        self.assertEqual(recovered["sources"]["treasury"]["date"], "2027-01-04")
        self.assertNotIn("treasury_error", recovered["source_coverage"])
        self.assertNotIn("treasury_history", recovered["source_coverage"])

    def test_only_exact_current_url_404_can_trigger_one_read(self):
        for result in (failure(url=CURRENT+"#other"), failure(url=PREVIOUS), failure(url="https://invalid.test/"),
                       response(CURRENT, _feed("2027-01-01T05:00:00Z")), response(CURRENT, b"bad"),
                       failure(503), failure(429)):
            self.assertNotIn("treasury_history", self.collect(result)["source_coverage"])
            self.now += I
        self.now = JAN+5*86400000+20000
        self.assertNotIn("treasury_history", self.collect(failure())["source_coverage"])

    def test_bad_or_absent_history_keeps_the_original_failure(self):
        for result in (failure(url=PREVIOUS), response(CURRENT, DEC), response(PREVIOUS, b"bad"),
                       response(PREVIOUS, _feed("2026-12-31T20:46:01Z")),
                       response(PREVIOUS, b"x"*(ust.SIZE_LIMIT+1))):
            view = self.collect(failure(), result)
            coverage = view["source_coverage"]
            self.assertEqual((coverage["treasury"], coverage["treasury_error"]), ("FAILED", "HTTP_404"))
            self.assertNotIn("treasury_history", coverage)
            self.assertNotIn("treasury", view["sources"])
            self.now += I

    def test_history_retry_after_applies_to_treasury_without_relabeling_the_404(self):
        for code, expected in ((429, "RATE_LIMIT"), (503, "FAILED")):
            problem = failure(code, PREVIOUS, **{"Retry-After": "610"})
            coverage = self.collect(failure(), problem)["source_coverage"]
            self.assertEqual((coverage["treasury"], coverage["treasury_error"]), ("FAILED", "HTTP_404"))
            self.assertNotIn("treasury_history", coverage)
            self.now += 2*I
            blocked = self.poll()["source_coverage"]
            self.assertEqual(blocked["treasury"], expected)
            self.assertNotIn("treasury_error", blocked)
            self.assertNotIn("treasury_history", blocked)
            self.assertEqual(self.open.call_count, 2)
            self.assertEqual(self.reader.wait, (0, None))
            self.now += I
        self.assertIn("treasury_history", self.collect(failure(), response(PREVIOUS, DEC))["source_coverage"])

    def test_rollback_near_deadline_and_worker_crossing_the_close(self):
        for step, times in ((0, (19000,)), (1, (I-6000,)), (2, (21000, 20000)), (3, (21000, I))):
            start = JAN+step*I
            self.now = start+20000
            results = (failure(), response(PREVIOUS, DEC)) if len(times) > 1 else (failure(),)
            view = self.collect(*results, times=[start+t for t in times])
            self.assertNotIn("treasury_history", view["source_coverage"])
            self.assertNotIn("treasury", view["sources"])
