"""Offline source-shaped fixtures. Dates and rates are synthetic, not historical claims."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_policy_rates as policy
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


def ms(iso):
    return int(datetime.fromisoformat(iso+"+00:00").timestamp()*1000)


AT = ms("2027-01-01T12:10:20")


def receipt(at_ms):
    year = datetime.fromtimestamp(at_ms/1000, timezone.utc).year
    current, previous = (("2026-12-23", "2026-09-16") if year >= 2026 else ("2024-12-18", "2024-09-18"))
    return dict(provider="ECB", received_ms=at_ms,
                current=dict(date=current, deposit="2.75", refinancing="2.90", lending="3.15"),
                previous=dict(date=previous, deposit="2.50", refinancing="2.65", lending="2.90"))


def sample():
    def row(day, *rates):
        cells = ("<strong>2026</strong>", day, *rates)
        return "<tr>" + "".join(f'<td class="number">{cell}</td>' for cell in cells) + "</tr>"

    return (f"""<!doctype html><html><head><link rel="canonical" href="{policy.URL}">
        <meta name="author" content="European Central Bank">
        <meta property="article:published_time" content="2026-12-17"></head>
        <body><main><table><thead><tr class="notitle">
        <th colspan="2">Date (with effect from)</th>
        <th>Deposit facility</th><th colspan="2">Main refinancing operations</th>
        <th>Marginal lending facility</th></tr>
        <tr><th colspan="2">&nbsp;</th><th>&nbsp;</th>
        <th class="subrow">Fixed rate tenders<br>Fixed rate</th>
        <th class="subrow">Variable rate tenders<br>Minimum bid rate</th><th>&nbsp;</th>
        </tr></thead><tbody>"""
        + row("23 Dec.", "2.75", "2.90", "-", "3.15")
        + row("16 Sep.", "2.50", "2.65", "-", "2.90")
        + row("17 Jun.", "2.25", "2.40", "-", "2.65")
        + """</tbody><tfoot><tr><td colspan="6">(interest rate levels in percentages per annum)</td></tr>
        </tfoot></table></main></body></html>""").encode()


def parse(body, at=AT, cutoff=None):
    stamp = at if cutoff is None else cutoff
    return policy.parse(body, received_ms=at, close_ms=stamp//I*I, asof_ms=stamp)


def valid(item, at=AT):
    return policy.valid(item, at//I*I, at)


class PolicyRates(TestCase):
    def test_latest_two_effective_fixed_rates_only(self):
        self.assertEqual(parse(sample()), receipt(AT))
        before = ms("2026-12-22T22:59:59")
        first = parse(sample(), before)
        self.assertEqual(first["current"], receipt(AT)["previous"])
        self.assertEqual(first["previous"]["date"], "2026-06-17")
        self.assertNotIn("2.75", str(first))
        after = before + 1000
        self.assertEqual(parse(sample(), after), receipt(after))
        self.assertFalse(valid(first, after))
        with self.assertRaises(policy.ExpiredRates):
            parse(sample(), before, after)
        with self.assertRaises(ValueError):
            parse(sample(), ms("2026-12-16T20:00:00"))

    def test_negative_rates_footnotes_and_no_age_cap_on_policy_effective_dates(self):
        body = sample().replace(b"23 Dec.", b"23 Dec.<sup>5</sup>")
        body = body.replace(b"2.75", "−0.50".encode()).replace(b"2.90", b"0.00", 1)
        rates = parse(body, ms("2030-01-01T12:00:00"))
        self.assertEqual(rates["current"], dict(date="2026-12-23", deposit="-0.50",
                                               refinancing="0.00", lending="3.15"))
        self.assertEqual(parse(body.replace("−".encode(), b"-"))["current"], rates["current"])
        body = sample().replace(b"<strong>2026</strong>", b"&nbsp;")
        with self.assertRaises(ValueError):
            parse(body)
        self.assertEqual(parse(body.replace(b"&nbsp;</td>", b"<strong>2026</strong></td>", 1)), receipt(AT))

    def test_provenance_columns_units_and_order_fail_closed(self):
        changes = [(policy.URL.encode(), b"https://invalid.test"), (b"European Central Bank", b"Other"),
                   (b"published_time", b"edited_time"), (b"with effect from", b"announced"),
                   (b"Deposit facility", b"Other"), (b"Fixed rate tenders", b"Variable rate tenders"),
                   (b"Minimum bid rate", b"Fixed rate"), (b"colspan=\"2\"", b"colspan=\"1\""),
                   (b"per annum", b"per month"), (b"23 Dec.", b"16 Sep."), (b"23 Dec.", b"31 Feb."),
                   (b"17 Jun.", b"19 Sep."), (b"2.75", b"3.11"), (b"2.75", b"2.750"),
                   (b"2.75", b"02.75"), (b"2.75", b"2.7"), (b"2.75", b"+2.75"),
                   (b"2.75", b"2<!--hidden-->.75"), (b"2.75", b"2<script>secret()</script>.75"),
                   (b"2.75", b"2.7&#53;"), (b">-</td>", b">3.00</td>"), (b"2.90", b"-"),
                   (b"</tfoot>", b"</tfoot><tbody></tbody><tfoot></tfoot>"),
                   (b"<table>", b"<div hidden><table>"), (b"</table>", b""), (b"1", b"\xff")]
        for old, new in changes:
            with self.subTest(old=old, new=new), self.assertRaisesRegex(ValueError, "^INVALID_ECB_POLICY$"):
                parse(sample().replace(old, new, 1))
        for bad in (sample()*2, b"", None, sample().decode(), sample().ljust(policy.SIZE_LIMIT+1),
                    sample().replace(b"<table>", b"<script><table>").replace(b"</table>", b"</table></script>")):
            with self.assertRaises(ValueError):
                parse(bad)

    def test_require_an_actual_change_in_at_least_one_facility(self):
        item = receipt(AT)
        prior = item["previous"]
        body = sample().replace(b"2.75", b"2.50", 1)
        item["current"]["deposit"] = prior["deposit"]
        self.assertTrue(valid(item))
        self.assertEqual(parse(body), item)
        body = body.replace(b"2.90", b"2.65", 1)
        item["current"]["refinancing"] = prior["refinancing"]
        self.assertTrue(valid(item))
        self.assertEqual(parse(body), item)
        item["current"]["lending"] = prior["lending"]
        self.assertFalse(valid(item))
        with self.assertRaises(ValueError):
            parse(body.replace(b"3.15", b"2.90", 1))

    def test_hidden_or_styled_ancestors_are_not_rate_sources(self):
        def wrap(tag, attrs):
            return sample().replace(b"<"+tag+b">", b"<div "+attrs+b"><"+tag+b">").replace(
                b"</"+tag+b">", b"</"+tag+b"></div>")

        for bad in (sample().replace(b"<body>", b"<body hidden>"),
                    sample().replace(b"<html>", b'<html aria-hidden="true">'),
                    wrap(b"main", b'style="visibility:hidden"'),
                    wrap(b"table", b'style="display:none"'),
                    wrap(b"table", b'inert')):
            with self.subTest(fragment=bad[:400]), self.assertRaises(ValueError):
                parse(bad)
        self.assertEqual(parse(wrap(b"table", b'class="wrapper"')), receipt(AT))
        before = sample().replace(b"<main>", b"<div hidden></div><main>")
        self.assertEqual(parse(before), receipt(AT))

    def test_receipt_schema_timezones_and_cutoff(self):
        good = receipt(AT)
        self.assertTrue(valid(good, AT + policy.MAX_AGE_MS))
        self.assertFalse(valid(good, AT + policy.MAX_AGE_MS + 1))
        self.assertFalse(valid(good, AT - 1))
        self.assertFalse(policy.valid(good, AT, AT))
        for changed in (dict(provider="other"), dict(extra=1), dict(received_ms=True),
                        dict(received_ms=float(AT)), dict(previous=good["current"])):
            self.assertFalse(valid(dict(good, **changed)))
        for changed in (dict(date="2027-01-02"), dict(date="20261223"), dict(unknown="1.20"),
                        dict(deposit="-0.00"), dict(deposit="100.00"), dict(deposit=1.0),
                        dict(refinancing="3.15"), dict(lending="NaN"), dict(deposit="０.５５")):
            self.assertFalse(valid(dict(good, current=dict(good["current"], **changed))))
        with patch.object(policy, "ZoneInfo", side_effect=KeyError):
            self.assertFalse(valid(good))
            with self.assertRaises(ValueError):
                parse(sample())
