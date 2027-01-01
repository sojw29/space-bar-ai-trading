"""Minimal source-shaped XML. Test dates are synthetic."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from agents import analysis_fx as fx
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


AT = int(datetime(2027, 1, 1, 11, 50, 20, tzinfo=timezone.utc).timestamp()*1000)


def receipt(at_ms):
    def previous(day):
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day

    current = previous(datetime.fromtimestamp(at_ms/1000, ZoneInfo("Europe/Berlin")).date())
    return dict(provider="ECB", received_ms=at_ms,
                current=dict(date=current.isoformat(), usd="1.0585", krw="1406.06"),
                previous=dict(date=previous(current).isoformat(), usd="1.0597", krw="1413"))


def sample(at_ms=AT):
    pair = receipt(at_ms)
    rows = "".join(f'<Cube time="{d["date"]}"><Cube currency="USD" rate="{d["usd"]}"/>'
                   f'<Cube currency="JPY" rate="174.15"/><Cube currency="KRW" rate="{d["krw"]}"/></Cube>'
                   for d in (pair["current"], pair["previous"]))
    return ('''<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <gesmes:Sender><gesmes:name>European Central Bank</gesmes:name></gesmes:Sender>
  <Cube>''' + rows + '</Cube></gesmes:Envelope>').encode()


def parse(body, received=AT, cutoff=AT):
    return fx.parse(body, received_ms=received, close_ms=cutoff//I*I, asof_ms=cutoff)


def valid(row, at_ms=AT):
    return fx.valid(row, at_ms//I*I, at_ms)


def ms(iso):
    return int(datetime.fromisoformat(iso+"+00:00").timestamp()*1000)


class ReferenceReader(TestCase):
    def test_preserves_the_latest_two_observations_and_discards_other_fields(self):
        raw = sample().replace(b"</Cube></gesmes:Envelope>", b'''<Cube time="2026-12-29">
            <Cube currency="KRW" rate="1419.4"/><Cube currency="USD" rate="1.0662"/></Cube>
            </Cube></gesmes:Envelope>''')
        self.assertEqual(parse(raw), receipt(AT))
        self.assertEqual(parse(raw)["current"]["date"], "2026-12-31")
        self.assertEqual(parse(raw)["previous"]["krw"], "1413")
        self.assertNotIn("JPY", str(parse(raw)))

    def test_unsupported_xml_duplicate_or_missing_rate_never_supply_a_pair(self):
        raw = sample()
        usd = b'<Cube currency="USD" rate="1.0585"/>'
        for old, new in ((b"Reference rates", b"Reference estimates"),
                         (b"http://www.ecb.int", b"http://elsewhere.test"),
                         (b"European Central Bank", b"unknown"), (usd, b""), (usd, usd+usd),
                         (b"JPY", b"USD"), (b"JPY", b"EUR"), (b"KRW", b"JPY"),
                         (b'currency="KRW"', b'currency="KRW" order="buy"'),
                         (b"1.0585", b"&#49;.0585"), (b'UTF-8', b'UTF-16'),
                         (b'<Cube>', b'<?request open="file"?><Cube>'),
                         (b"<Cube>", b"<Cube><!-- external command -->"),
                         (b"<gesmes:Envelope", b"<!DOCTYPE x [<!ENTITY test '0'>]><gesmes:Envelope"),
                         (b"<Cube>", b"<Cube>subscribe now"),
                         (b"2026-12-31", b"2026-12-30"), (b"2026-12-30", b"2027-01-01"),
                         (b"2026-12-30", b"2026-12-19"), (b"2026-12-30", b"2026-12-23")):
            with self.subTest(new=new), self.assertRaisesRegex(ValueError, "INVALID_ECB_FX"):
                parse(raw.replace(old, new, 1))
        for bad in (b"", raw.decode(), raw[:-1], raw + b" " * fx.SIZE_LIMIT, raw + b"\xd0"):
            with self.assertRaisesRegex(ValueError, "INVALID_ECB_FX"):
                parse(bad)

    def test_untrusted_receipt_dates_types_and_rates(self):
        pair = receipt(AT)
        old = pair["previous"]
        for value in ("0", "0.000000", "-1", "+1", "01.2", "NaN", "1E2", ".1", "0.0000001",
                      "1.", "１.0", "1.0 ", "1000000", True, 1.05, 1, None, []):
            for field in ("usd", "krw"):
                self.assertFalse(valid(dict(pair, previous=dict(old, **{field:value}))))
        for day in ("2026-12-31", "2026-12-23", "2026-12-27", "2026-02-29", "20261230", "2027-01-01"):
            self.assertFalse(valid(dict(pair, previous=dict(old, date=day))))
        for bad in (dict(pair, current=dict(pair["current"], date="2027-01-04")),
                    dict(pair, previous=dict(old, extra=0)), dict(pair, provider="not ECB"),
                    dict(pair, received_ms=True), dict(pair, received_ms=AT+1),
                    dict(pair, url="https://example.invalid"), {}, []):
            self.assertFalse(valid(bad))
        self.assertFalse(fx.valid(pair, AT, AT))
        self.assertFalse(fx.valid(pair, AT//I*I, AT//I*I+I))
        self.assertFalse(fx.valid(pair, AT//I*I, AT-1))

    def test_receipt_cutoff_and_holiday_age_in_european_time(self):
        raw = sample()
        end = AT + 7_200_000
        self.assertTrue(valid(parse(raw), end))
        self.assertFalse(valid(parse(raw), end+1))
        with self.assertRaises(fx.ExpiredRates):
            parse(raw, cutoff=end+1)
        # In winter, Jan 6 starts at 23:00 UTC on Jan 5 in Frankfurt.
        winter = ms("2027-01-05T23:00:00")
        pair = parse(raw, winter-1, winter-1)
        self.assertFalse(valid(pair, winter))
        with self.assertRaises(fx.ExpiredRates):
            parse(raw, winter, winter)
        # In summer, the same switch occurs at 22:00 UTC.
        summer = ms("2027-07-06T22:00:00")
        summer_raw = raw.replace(b'2026-12-31', b'2027-07-01').replace(b'2026-12-30', b'2027-06-30')
        pair = parse(summer_raw, summer-1, summer-1)
        self.assertFalse(valid(pair, summer))

    def test_future_at_receipt_never_becomes_valid_later(self):
        midnight = ms("2026-12-30T23:00:00")
        self.assertEqual(parse(sample(), midnight, midnight)["current"]["date"], "2026-12-31")
        with self.assertRaisesRegex(ValueError, "INVALID_ECB_FX"):
            parse(sample(), midnight-1, midnight+1)
        pair = receipt(AT)
        with patch.object(fx, "ZoneInfo", side_effect=KeyError):
            self.assertFalse(valid(pair))
            with self.assertRaisesRegex(ValueError, "INVALID_ECB_FX"):
                parse(sample())
