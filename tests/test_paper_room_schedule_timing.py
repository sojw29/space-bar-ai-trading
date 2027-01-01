"""Deterministic tests for calendar eligibility, not scheduler execution or market signals."""
from datetime import datetime
from unittest import TestCase

from agents.analysis_schedule_timing import DEFAULTS, LAG_MS, due, latest_ms, next_ms, validate


OFF = dict(interval=0, morning="", evening="", weekly="", monthly="", movement_bps=0, positions=False)


def kst(local):
    return int(datetime.fromisoformat(local + "+09:00").timestamp()) * 1000


class ScheduleTimingTests(TestCase):
    def test_grading_is_opt_in_and_aligned_to_closed_bars(self):
        only = dict(OFF, audit=True)
        close = kst("2026-03-01T00:00")
        self.assertEqual(validate(dict(DEFAULTS, audit=False)), DEFAULTS)
        self.assertEqual(next_ms(only, close+29_999), close+30_000)
        self.assertEqual(next_ms(only, close+30_000), close+330_000)
        self.assertEqual(due(only, close), ["audit"])
        self.assertEqual(due(dict(DEFAULTS, audit=True), close), [*due(DEFAULTS, close), "audit"])
        for value in (0, 1, "true", [], None, False):
            with self.assertRaisesRegex(ValueError, "SCHEDULE_INVALID"):
                validate(dict(OFF, audit=value))
        for key in DEFAULTS:
            with self.assertRaisesRegex(ValueError, "SCHEDULE_INVALID"):
                validate({k: v for k, v in only.items() if k != key})

    def test_defaults_copy_exact_keys_and_allowed_boundaries(self):
        self.assertEqual(DEFAULTS, dict(interval=60, morning="08:00", evening="22:00", weekly="18:00",
                                        monthly="09:00", movement_bps=150, positions=True))
        original = dict(reversed(list(DEFAULTS.items())))
        saved = validate(original)
        self.assertEqual(list(saved), list(DEFAULTS))
        saved["interval"] = 0
        self.assertEqual(original["interval"], 60)
        for key, values in (("interval", [15, 30, 60, 120, 240]), ("movement_bps", [25, 3000]),
                            ("morning", ["00:00", "23:55"]), ("positions", [True])):
            for value in values:
                config = dict(OFF, **{key: value})
                self.assertEqual(validate(config), config)

    def test_reject_unknown_missing_all_disabled_and_coerced_fields(self):
        invalid = [None, 1, [], {}, OFF, dict(DEFAULTS, enabled=True)]
        invalid.extend({k: v for k, v in DEFAULTS.items() if k != missing} for missing in DEFAULTS)
        for key, values in (("interval", [False, True, 15., -15, 5, 90, 241, "60", None]),
                            ("positions", [0, 1, [], "true", None]),
                            ("movement_bps", [False, True, -1, 1, 24, 3001, 25., "25", None])):
            invalid.extend(dict(DEFAULTS, **{key: v}) for v in values)
        for key in ("morning", "evening", "weekly", "monthly"):
            invalid.extend(dict(DEFAULTS, **{key: v}) for v in (
                None, False, 0, [], "8:00", "24:00", "23:60", "09:04", "08:30:00",
                "１２:００", " 12:00", "12:00\n", "13:05Z"))
        for config in invalid:
            with self.subTest(config=config), self.assertRaisesRegex(ValueError, "^SCHEDULE_INVALID$"):
                validate(config)
        for function in (next_ms, due):
            with self.assertRaisesRegex(ValueError, "^SCHEDULE_INVALID$"):
                function(OFF, kst("2026-03-01T00:00"))

    def test_five_minute_close_admitted_exactly_30_seconds_later(self):
        close = kst("2026-03-01T00:00")
        self.assertEqual(LAG_MS, 30_000)
        for offset, expected in ((0, -300_000), (29_999, -300_000), (30_000, 0),
                                 (300_000, 0), (329_999, 0), (330_000, 300_000)):
            self.assertEqual(latest_ms(close + offset), close + expected)
            self.assertEqual(next_ms(DEFAULTS, close + offset), close + expected + 330_000)

    def test_conditional_candidates_do_not_infer_an_event(self):
        close = kst("2026-01-09T11:05")
        self.assertEqual(due(DEFAULTS, close), ["movement", "positions"])
        self.assertEqual(due(dict(OFF, positions=True), close), ["positions"])
        self.assertEqual(due(dict(OFF, movement_bps=3000), close), ["movement"])
        self.assertEqual(due(dict(OFF, interval=60), close), [])
        self.assertEqual(due(DEFAULTS, kst("2026-01-09T08:00")),
                         ["interval", "morning", "movement", "positions"])
        self.assertEqual(due(DEFAULTS, kst("2026-01-09T22:00")),
                         ["interval", "evening", "movement", "positions"])

    def test_sunday_first_day_and_same_clock_are_preserved_in_priority_order(self):
        midnight = kst("2026-03-01T00:00")  # Saturday afternoon in UTC
        config = dict(DEFAULTS, interval=240, morning="00:00", evening="00:00",
                      weekly="00:00", monthly="00:00")
        self.assertEqual(due(config, midnight), [
            "interval", "morning", "evening", "weekly", "monthly", "movement", "positions"])
        self.assertEqual(due(config, midnight - 300_000), ["movement", "positions"])
        self.assertEqual(due(config, midnight + 300_000), ["movement", "positions"])
        self.assertEqual(next_ms(config, midnight - 1), midnight + 30_000)

    def test_interval_aligned_to_kst_midnight_instead_of_utc_or_launch_time(self):
        start = kst("2026-01-01T00:00")
        for interval in (15, 30, 60, 120, 240):
            config = dict(OFF, interval=interval)
            for minutes in range(0, 1440, 5):
                close = start + minutes*60_000
                self.assertEqual(due(config, close), [] if minutes % interval else ["interval"])
                expected = start + (minutes//interval+1)*interval*60_000 + 30_000
                self.assertEqual(next_ms(config, close+30_000), expected)

    def test_month_lengths_leap_day_and_year_rollover(self):
        config = dict(OFF, monthly="09:00")
        for start, end in (("2024-02-01", "2024-03-01"), ("2025-02-01", "2025-03-01"),
                           ("2025-04-01", "2025-05-01"), ("2025-12-01", "2026-01-01")):
            close = kst(start+"T09:00")
            wake = kst(end+"T09:00")+30_000
            self.assertEqual(next_ms(config, close+29_999), close+30_000)
            self.assertEqual(next_ms(config, close+30_000), wake)
            self.assertEqual(next_ms(config, close+86_400_000), wake)
            self.assertEqual(next_ms(config, wake-1), wake)
            self.assertEqual(due(config, close), ["monthly"])
            self.assertEqual(due(config, close+86_400_000), [])

    def test_weekly_sunday_and_no_catchup_after_an_outage(self):
        sunday = kst("2026-03-01T18:00")
        config = dict(OFF, weekly="18:00")
        self.assertEqual(next_ms(config, sunday+29_999), sunday+30_000)
        self.assertEqual(next_ms(config, sunday+30_000), sunday+7*86_400_000+30_000)
        self.assertEqual(due(config, sunday), ["weekly"])
        self.assertEqual(due(config, sunday+86_400_000), [])
        mixed = dict(config, monthly="09:00", morning="08:05", evening="22:00")
        for now, target in (("2026-02-28T23:55", "2026-03-01T08:05"),
                            ("2026-03-01T08:07", "2026-03-01T09:00"),
                            ("2026-03-01T17:59", "2026-03-01T18:00"),
                            ("2026-03-01T18:01", "2026-03-01T22:00"),
                            ("2026-06-05T23:58", "2026-06-06T08:05")):
            self.assertEqual(next_ms(mixed, kst(now)), kst(target)+30_000)

    def test_invalid_timestamp_and_unaligned_close_cannot_trigger(self):
        for value in (True, 300000., "300000", None, 10**100):
            for function, args in ((latest_ms, (value,)), (due, (DEFAULTS, value)), (next_ms, (DEFAULTS, value))):
                with self.assertRaisesRegex(ValueError, "^SCHEDULE_INVALID$"):
                    function(*args)
        with self.assertRaisesRegex(ValueError, "^SCHEDULE_INVALID$"):
            due(DEFAULTS, kst("2026-01-01T08:00")+30_000)
