"""Synthetic excerpts from the start of the DTWEXBGS calendar. No network calls."""
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_broad_dollar as index
from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


def ms(iso):
    return int(datetime.fromisoformat(iso + "+00:00").timestamp()*1000)


AT = ms("2006-01-09T21:27:00")
HEADER = b"observation_date,DTWEXBGS\n"
WEEK = (HEADER + b"2006-01-02,100.0000\n2006-01-03,102.1234\n2006-01-04,\n"
        b"2006-01-05,101.2300\n2006-01-06,\n")


def valid(receipt, at=AT):
    return index.valid(receipt, at//I*I, at)


class BroadDollarTests(TestCase):
    def test_preserve_only_printed_observations_across_explicit_blanks(self):
        item = dict(provider="FRED", series="DTWEXBGS", received_ms=AT,
                    current=dict(date="2006-01-05", value="101.2300"),
                    previous=dict(date="2006-01-03", value="102.1234"))
        self.assertEqual(index.parse(WEEK, AT), item)
        self.assertEqual(index.parse(WEEK.replace(b"\n", b"\r\n"), AT), item)
        self.assertTrue(valid(item))
        # The upstream feed may extend its history backward.
        earlier = WEEK.replace(HEADER, HEADER + b"2005-12-30,100.0023\n")
        self.assertEqual(index.parse(earlier, AT), item)
        monday = index.parse(WEEK + b"2006-01-09,100.0100\n", ms("2006-01-16T22:00:00"))
        self.assertEqual(monday["previous"], item["current"])
        self.assertEqual(monday["current"], dict(date="2006-01-09", value="100.0100"))

    def test_reject_wrong_series_cropped_data_and_noncanonical_rows(self):
        invalid = [
            b"", None, WEEK.decode(), bytearray(WEEK), HEADER, WEEK[:45],
            HEADER + b"2006-01-02,100.0000\n2006-01-03,\n",
            WEEK + b"x"*index.SIZE_LIMIT, WEEK[:-1], WEEK[:-2]+b"\n", WEEK+b"\n",
            WEEK.replace(b"DTWEXBGS", b"DTWEXAFEGS"), WEEK.replace(b"\n", b"\r\n", 1),
            WEEK.replace(b"2006-01-02,100.0000\n", b""), WEEK.replace(b"2006-01-04,\n", b""),
            WEEK.replace(b"2006-01-03", b"2006-01-02"), WEEK.replace(b"2006-01-05", b"20060105"),
            WEEK.replace(b"2006-01-06", b"2006-01-07"), WEEK.replace(b"2006-01-06", b"2006-13-06"),
            WEEK + b"2006-01-09,\n", WEEK + b"2006-01-10,\n",
            WEEK.replace(b"100.0000", b"bad"), WEEK + b"\xff\n", WEEK + b"note,run()\n",
        ]
        for raw in invalid:
            with self.subTest(raw=str(raw)[:45]), self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
                index.parse(raw, AT)

    def test_invalid_decimal_never_falls_back_to_an_older_quote(self):
        item = index.parse(WEEK, AT)
        for value in ("01.0000", "0.0000", "10000.0000", "-1.0000", "+1.0000", "0", ".1250",
                      "1.23", "1.12345", "1.0000 ", "NaN", "1e3", "１.0000", "1,234.0000",
                      "1.0000\r", '"1.0000"', "1.0000,extra", "=1+1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
                index.parse(WEEK.replace(b"101.2300", value.encode()), AT)
            self.assertFalse(valid(dict(item, previous=dict(item["previous"], value=value))))
        for value in (None, True, 1, 1.023, {}, []):
            self.assertFalse(valid(dict(item, current=dict(item["current"], value=value))))

    def test_reject_untrusted_receipt_shape_calendar_and_clock(self):
        item = index.parse(WEEK, AT)
        for bad in (dict(item, series="DXY"), dict(item, provider="ECB"), dict(item, extra="anything"),
                    dict(item, previous=dict(item["previous"], other=2)), dict(item, current={}),
                    dict(item, current=dict(item["current"], date="2006-01-09")),
                    dict(item, current=dict(item["current"], date="2006-01-08")),
                    dict(item, previous=dict(item["previous"], date="2006-01-05")),
                    dict(item, previous=dict(item["previous"], date="2005-12-30")), None, [], {}):
            self.assertFalse(valid(bad))
        for t in (True, 0, -1, None, float(AT), 10**13):
            self.assertFalse(valid(dict(item, received_ms=t)))
            with self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
                index.parse(WEEK, t)
        close = AT//I*I
        self.assertFalse(index.valid(item, AT, AT))
        self.assertFalse(index.valid(item, close, AT-1))
        self.assertFalse(index.valid(item, close, close+I))
        self.assertFalse(index.valid(item, float(close), AT))
        self.assertFalse(index.valid(item, close, float(AT)))
        with patch.object(index, "ZoneInfo", side_effect=KeyError):
            self.assertFalse(valid(item))
            with self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
                index.parse(WEEK, AT)

    def test_prior_observation_gap_limit(self):
        week = WEEK.replace(b"2006-01-05,101.2300", b"2006-01-05,")
        at = ms("2006-01-16T22:00:00")
        for day in (7, 8):
            body = week + b"2006-01-09,\n" + (b"2006-01-10,\n" if day == 8 else b"")
            body += f"2006-01-{3+day},100.0001\n".encode()
            if day == 7:
                self.assertTrue(valid(index.parse(body, at), at))
            else:
                with self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
                    index.parse(body, at)

    def test_ny_date_of_receipt_and_cutoff_are_checked_separately(self):
        item = index.parse(WEEK, AT)
        self.assertTrue(valid(item, AT+MAX_AGE_MS))
        self.assertFalse(valid(item, AT+MAX_AGE_MS+1))
        expiry = ms("2006-01-18T05:00:00")  # Jan 5 is now 13 days old in New York.
        fresh = index.parse(WEEK, expiry-1)
        self.assertTrue(valid(fresh, expiry-1))
        self.assertFalse(valid(fresh, expiry))
        with self.assertRaises(index.ExpiredIndex):
            index.parse(WEEK, expiry)
        # A blank dated today cannot establish a completed weekday either.
        midnight = ms("2006-01-07T05:00:00")
        with self.assertRaisesRegex(ValueError, "^INVALID_BROAD_DOLLAR$"):
            index.parse(WEEK, midnight-1)
        self.assertTrue(valid(index.parse(WEEK, midnight), midnight))
        summer = ms("2026-07-02T04:00:00")
        july = dict(item, received_ms=summer-1, current=dict(date="2026-07-01", value="120.1234"),
                    previous=dict(date="2026-06-30", value="120.1300"))
        self.assertFalse(valid(july, summer))
        self.assertTrue(valid(dict(july, received_ms=summer), summer))
