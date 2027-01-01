"""Offline checks using selected fields of the Treasury's monthly Atom feed."""
from datetime import datetime
from unittest import TestCase

from agents import analysis_treasury as treasury
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


def _ms(stamp):
    return int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()*1000)


RECEIVED = _ms("2026-12-30T13:42:02.963Z")
CLOSE = RECEIVED - RECEIVED % I
BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
ITEM = BASE + "-item?data=daily_treasury_yield_curve"
ADO = "http://schemas.microsoft.com/ado/2007/08/dataservices"


def _row(day, updated, number=387):
    return f"""<entry>
<id>{ITEM}&amp;id={number}</id>
<title type="text"></title>
<updated>{updated}</updated><author><name /></author>
<link rel="edit" title="DailyTreasuryYieldCurveRateDatum" href="/resource-center/data-chart-center/interest-rates/pages/xml-item?data=daily_treasury_yield_curve&amp;id={number}" />
<category term="TreasuryDataWarehouseModel.DailyTreasuryYieldCurveRateDatum" scheme="{ADO}/scheme" />
<content type="application/xml"><m:properties>
<d:Id m:type="Edm.Int32">{number}</d:Id>
<d:NEW_DATE m:type="Edm.DateTime">{day}T00:00:00</d:NEW_DATE>
<d:BC_1MONTH m:type="Edm.Double">4.34</d:BC_1MONTH>
<d:BC_2YEAR m:type="Edm.Double">4.85</d:BC_2YEAR>
<d:BC_10YEAR m:type="Edm.Double">5.07</d:BC_10YEAR>
</m:properties></content></entry>"""


def _feed(updated, *rows):
    return f"""<?xml version="1.0" encoding="utf-8" standalone="yes" ?>
<feed xml:base="{BASE}" xmlns:d="{ADO}" xmlns:m="{ADO}/metadata" xmlns="http://www.w3.org/2005/Atom">
<title type="text">DailyTreasuryYieldCurveRateData</title>
<id>{ITEM}</id>
<updated>{updated}</updated>
<link rel="self" title="DailyTreasuryYieldCurveRateData" href="DailyTreasuryYieldCurveRateData"/>
{''.join(rows)}
</feed>""".encode()


def sample(day="2026-12-29", updated="2026-12-29T20:46:01Z"):
    return _feed(updated, _row(day, updated))


class TreasuryTests(TestCase):
    def reject(self, raw, received=RECEIVED):
        with self.assertRaisesRegex(ValueError, "^INVALID_TREASURY_YIELDS$"):
            treasury.parse(raw, received)

    def test_public_pair_and_exact_metric_without_mutating_receipt(self):
        row = treasury.parse(sample(), RECEIVED)
        expected = dict(source="UST", date="2026-12-29", updated_ms=1798577161000,
                        received_ms=RECEIVED, two_pct=4.85, ten_pct=5.07)
        self.assertEqual(treasury.metrics(row), dict(expected, slope_bps=22.))
        self.assertEqual(row, expected)
        self.assertTrue(treasury.valid(row, CLOSE, RECEIVED))
        self.assertEqual(treasury.url(RECEIVED),
                         BASE+"?data=daily_treasury_yield_curve&field_tdr_date_value_month=202612")
        negative = sample().replace(b"4.85", b"-0.04").replace(b"5.07", b"-0.12")
        self.assertEqual(treasury.metrics(treasury.parse(negative, RECEIVED))["slope_bps"], -8.)

    def test_latest_day_is_not_last_row_or_last_update_and_no_fallback(self):
        updated = "2026-12-30T10:00:00Z"
        first = _row("2026-12-28", updated, 386).replace("4.85", "4.70")
        last = _row("2026-12-29", "2026-12-29T20:46:01Z")
        self.assertIsNone(treasury.parse(_feed(updated), RECEIVED))
        for order in ((first, last), (last, first)):
            row = treasury.parse(_feed(updated, *order), RECEIVED)
            self.assertEqual((row["date"], row["two_pct"], row["updated_ms"]),
                             ("2026-12-29", 4.85, _ms(updated)))
        for invalid in (last.replace("4.85", ""), last.replace("BC_10YEAR", "BC_20YEAR"),
                        last.replace("4.85", "N/A"), last.replace("387", "386"),
                        last.replace("2026-12-29T00", "2026-12-28T00")):
            self.reject(_feed(updated, first, invalid))
        self.reject(_feed(updated, first.replace("2026-12-28T00", "2026-11-28T00"), last))
        self.reject(_feed(updated, last, last))

    def test_invalid_documents_and_unsafe_markup(self):
        raw = sample()
        prefix, _, body = raw.partition(b"?>")
        for bad in (b"", None, raw.decode(), b"x"*262145, raw[:-4], raw+b"\xff",
                    raw.replace(b"utf-8", b"iso-8859-1"), raw.decode().encode("utf-16"),
                    b"<!DOCTYPE feed>"+body, prefix+b'?> <!DOCTYPE feed [<!ENTITY x "4.85">]>'+body,
                    raw.replace(b"4.85", b"&#52;.85"), raw.replace(b"4.85", b"<![CDATA[4.85]]>"),
                    raw.replace(b"<entry>", b"<?xml-stylesheet href='x'?><entry>")):
            self.reject(bad)

    def test_wrong_provider_namespaces_types_and_duplicates(self):
        raw = sample()
        field = b'<d:BC_2YEAR m:type="Edm.Double">4.85</d:BC_2YEAR>'
        for token, change in (
                (b"daily_treasury_yield_curve", b"daily_treasury_real_yield_curve"),
                (b"DailyTreasuryYieldCurveRateData", b"OtherData"), (b'rel="self"', b'rel="next"'),
                (b"2005/Atom", b"2005/Other"), (b'dataservices"', b'false"'),
                (b"/metadata", b"/other"), (b"application/xml", b"text/html"),
                (b"Edm.Double", b"Edm.String"), (b"id=387", b"id=385"),
                (b"BC_10YEAR", b"BC_2YEAR"), (field, field+field),
                (b"<name />", b"<name><entry/></name>"), (b"4.85", b"<extra/>4.85"),
                (b"00:00:00", b"01:00:00"), (b"2026-12-29T00", b"2026-12-31T00")):
            self.assertIn(token, raw)
            self.reject(raw.replace(token, change))
        for token in (b"nan", b"inf", b"-100", b"100.1", b"1e1", b"4.85%", b"4.85\n"):
            self.reject(raw.replace(b"4.85", token))

    def test_update_cannot_precede_observation_or_exceed_receipt(self):
        for updated in ("2026-12-30T14:00:00Z", "2026-12-29T04:59:59Z", "2026-12-29",
                        "2026-12-29T24:00:00Z", "2026-12-29T20:46:01"):
            self.reject(sample(updated=updated))
        self.reject(sample().replace(b"20:46:01Z", b"20:46:00Z", 1))
        self.reject(sample("2026-12-24", "2026-12-24T19:47:51Z"))

    def test_replay_scope_and_two_hour_inclusive_limit(self):
        row = treasury.parse(sample(), RECEIVED)
        for extra in (dict(source="OTHER"), dict(date="20261229"), dict(date="2026-12-30"),
                      dict(two_pct=True), dict(ten_pct=float("nan")), dict(slope_bps=22.),
                      dict(two_pct=3.1234567), dict(ten_pct=0.0000001),
                      dict(received_ms=True), dict(received_ms=RECEIVED+1), dict(updated_ms=RECEIVED+1)):
            self.assertFalse(treasury.valid(dict(row, **extra), CLOSE, RECEIVED))
        self.assertTrue(treasury.valid(row, CLOSE+24*I, RECEIVED+7200000))
        for close, asof in ((CLOSE+24*I, RECEIVED+7200001), (CLOSE+1, RECEIVED),
                            (CLOSE, CLOSE+I), (CLOSE, RECEIVED-1), (CLOSE, True), (True, RECEIVED)):
            self.assertFalse(treasury.valid(row, close, asof))
        for invalid in (False, 0, -1, float(RECEIVED), 10**50):
            self.reject(sample(), invalid)
            with self.assertRaises(ValueError):
                treasury.url(invalid)

    def test_new_york_midnight_during_daylight_and_standard_time(self):
        for day, updated, midnight in (("2026-06-30", "2026-06-30T19:45:00Z", "2026-07-01T04:00:00Z"),
                                       ("2026-12-31", "2026-12-31T20:45:00Z", "2027-01-01T05:00:00Z")):
            change = _ms(midnight)
            self.assertTrue(treasury.url(change-1).endswith(day[:7].replace("-", "")))
            self.assertNotEqual(treasury.url(change-1), treasury.url(change))
            doc = sample(day, updated)
            row = treasury.parse(doc, change-1)
            self.assertFalse(treasury.valid(row, change, change))
            self.reject(doc, change)

    def test_age_is_checked_again_at_asof_after_five_new_york_days(self):
        raw = sample("2026-12-24", "2026-12-24T19:47:51Z")
        change = _ms("2026-12-30T05:00:00Z")
        row = treasury.parse(raw, change-1)
        self.assertTrue(treasury.valid(row, change-I, change-1))
        self.assertFalse(treasury.valid(row, change, change))
        self.reject(raw, change)
