"""Offline checks using headline and scheduling clauses from the BLS releases."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from agents import analysis_bls as bls


# November 2026 BLS CPI and employment situation. Only the clauses read by the
# parser are retained here. No HTML navigation, contact details or scripts.
CPI = b"""<PRE>Transmission of material in this release is embargoed until
8:30 a.m. (ET) Thursday, December 10, 2026          USDL-26-1764
CONSUMER PRICE INDEX - NOVEMBER 2026
The Consumer Price Index for All Urban Consumers (CPI-U) decreased 0.1 percent on a seasonally adjusted basis in November
after rising 0.4 percent in October and 0.6 percent in September, the U.S. Bureau of Labor Statistics reported today.
Over the last 12 months, the all items index increased 3.7 percent before seasonal adjustment.</PRE>
<PRE>The Consumer Price Index news release for December 2026 is scheduled to be published on Wednesday, January 13, 2027, at
8:30 a.m. (ET).</PRE>"""

PRIOR = b"after rising 0.4 percent in October and 0.6 percent in September"

JOBS = b"""<pre>
Transmission of material in this news release is embargoed until                     USDL-26-1747
8:30 a.m. (ET) Friday, December 4, 2026
THE EMPLOYMENT SITUATION - NOVEMBER 2026
Total nonfarm payroll employment was essentially unchanged in November (-6,000), and the
unemployment rate changed little at 4.0 percent, the U.S. Bureau of Labor Statistics reported
today.
The Employment Situation for December 2026 is scheduled to be published on Friday, January 8,
2027, at 8:30 a.m. (ET).</pre>"""


def ms(stamp):
    return int(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()*1000)


def read(body=CPI, name="cpi", *, at=ms("2027-01-01T10:52:21"), received=None):
    return bls.parse(name, body, asof_ms=at, close_ms=at//300000*300000,
                     received_ms=at if received is None else received)


class NewsRelease(unittest.TestCase):
    def test_missing_timezone_data_blocks_only_the_release(self):
        item = read()
        now = item["received_ms"]
        with patch.object(bls, "ZoneInfo", side_effect=KeyError("missing zone")):
            self.assertFalse(bls.valid("cpi", item, now//300000*300000, now))
            with self.assertRaisesRegex(ValueError, "INVALID_BLS_RELEASE"):
                read()

    def test_seasonal_and_unadjusted_periods(self):
        item = read()
        self.assertEqual(item["period"], "2026-11")
        self.assertEqual(item["issue"], "USDL-26-1764")
        self.assertEqual(item["monthly_sa_pct"], -0.1)
        self.assertEqual(item["yearly_nsa_pct"], 3.7)
        self.assertEqual(item["previous_period"], "2026-10")
        self.assertEqual(item["previous_monthly_sa_pct"], 0.4)
        self.assertEqual(item["embargo_ms"], ms("2026-12-10T13:30"))
        self.assertEqual(item["scheduled_ms"], ms("2027-01-13T13:30"))

    def test_one_prior_month_and_exact_direction(self):
        for word, expected in ((b"rising", 0.7), (b"increasing", 0.7), (b"falling", -0.7), (b"decreasing", -0.7)):
            with self.subTest(word=word):
                item = read(CPI.replace(PRIOR, b"after "+word+b" 0.7 percent in October"))
                self.assertEqual(item["previous_period"], "2026-10")
                self.assertEqual(item["previous_monthly_sa_pct"], expected)
                self.assertEqual(item["monthly_sa_pct"], -0.1)

    def test_prior_month_crosses_the_year_boundary(self):
        # Synthetic January release. Both named months belong to the previous year.
        body = CPI.replace(b"NOVEMBER", b"JANUARY").replace(b"in November", b"in January")
        body = body.replace(b"Thursday, December 10, 2026", b"Thursday, February 12, 2026")
        body = body.replace(b"December 2026 is", b"February 2026 is")
        body = body.replace(b"Wednesday, January 13, 2027", b"Wednesday, March 11, 2026")
        body = body.replace(b"October", b"December").replace(b"September", b"November")
        now = ms("2026-02-15T15:00")
        item = read(body, at=now)
        self.assertEqual(item["period"], "2026-01")
        self.assertEqual(item["previous_period"], "2025-12")
        self.assertEqual(item["previous_monthly_sa_pct"], 0.4)
        self.assertFalse(bls.valid("cpi", dict(item, previous_period="2026-12"), now, now))

    def test_unverified_comparison_keeps_only_the_legacy_headline(self):
        legacy = read(CPI.replace(b"\n"+PRIOR, b""))
        self.assertEqual(legacy, {k: v for k, v in read().items() if not k.startswith("previous_")})
        for clause in (PRIOR.replace(b"October", b"September"), PRIOR.replace(b"October", b"November"),
                       PRIOR.replace(b"September", b"October"), PRIOR.replace(b"September", b"August"),
                       PRIOR.replace(b"October", b"Oct"), PRIOR.replace(b"October", b"october"),
                       PRIOR.replace(b"0.4", b"04.1"), b"after rising 0.4 percent in July"):
            with self.subTest(clause=clause):
                self.assertEqual(read(CPI.replace(PRIOR, clause)), legacy)

    def test_malformed_comparison_does_not_relax_headline_validation(self):
        for clause in (PRIOR.replace(b"rising", b"changing"), PRIOR.replace(b"rising", b"Rising"),
                       PRIOR.replace(b"0.6", b"0.66"),
                       *(PRIOR.replace(b"0.4", t) for t in (b"+0.4", b"0.44", b"1e2", b"100.0", b"nan"))):
            with self.subTest(clause=clause), self.assertRaises(ValueError):
                read(CPI.replace(PRIOR, clause))

    def test_optional_pair_only_on_cpi_and_only_for_the_prior_month(self):
        now = ms("2027-01-01T10:50")
        item = read(at=now)
        pair = {k: v for k, v in item.items() if k.startswith("previous_")}
        legacy = {k: v for k, v in item.items() if k not in pair}
        self.assertTrue(bls.valid("cpi", legacy, now, now))
        for field, value in pair.items():
            self.assertFalse(bls.valid("cpi", dict(legacy, **{field: value}), now, now))
        for period in ("2026-11", "2026-09", "2025-10", "2026-10\n", None, True, 202610):
            self.assertFalse(bls.valid("cpi", dict(item, previous_period=period), now, now))
        for value in (-99.9, 0., 99.9):
            self.assertTrue(bls.valid("cpi", dict(item, previous_monthly_sa_pct=value), now, now))
        jobs = read(JOBS, "empsit", at=now)
        self.assertFalse(bls.valid("empsit", dict(jobs, **pair), now, now))

    def test_employment_and_rate_are_distinct(self):
        item = read(JOBS, "empsit")
        self.assertEqual(item["nonfarm_change"], -6000)
        self.assertEqual(item["unemployment_pct"], 4.0)
        self.assertEqual(item["embargo_ms"], ms("2026-12-04T13:30"))
        self.assertEqual(item["scheduled_ms"], ms("2027-01-08T13:30"))
        for word, n in [(b"rose", 206000), (b"fell", -206000)]:
            text = JOBS.replace(b"was essentially unchanged in November (-6,000)", word+b" by 206,000 in November")
            self.assertEqual(read(text, "empsit")["nonfarm_change"], n)

    def test_embargo_and_next_release_boundary(self):
        for body, key in [(CPI, "cpi"), (JOBS, "empsit")]:
            item = read(body, key)
            start, end = item["embargo_ms"], item["scheduled_ms"]
            for t in (start, end-1):
                self.assertEqual(read(body, key, at=t)["period"], "2026-11")
            for t in (start-1, end, end+1):
                with self.assertRaises(ValueError):
                    read(body, key, at=t)
            with self.assertRaises(ValueError):
                read(body, key, at=start, received=start-1)

    def test_new_york_summer_time(self):
        release = CPI.replace(b"NOVEMBER 2026", b"JUNE 2026").replace(b"in November", b"in June")
        release = release.replace(b"Thursday, December 10, 2026", b"Tuesday, July 14, 2026")
        release = release.replace(b"December 2026 is", b"July 2026 is")
        release = release.replace(b"Wednesday, January 13, 2027", b"Wednesday, August 12, 2026")
        release = release.replace(b"\n"+PRIOR, b"")
        self.assertEqual(read(release, at=ms("2026-07-14T12:30"))["embargo_ms"], ms("2026-07-14T12:30"))

    def test_conflicting_or_untrusted_content(self):
        for raw in (CPI*2, CPI+JOBS, JOBS, CPI[:-7], CPI.replace(b"Thursday", b"Monday"),
                    CPI.replace(b"10, 2026", b"45, 2026"), CPI.replace(b"USDL-26", b"USDL-25"),
                    CPI.replace(b"NOVEMBER 2026", b"OCTOBER 2026"), CPI.replace(b"3.7", b"nan"),
                    CPI.replace(b"8:30", b"9:30"), CPI.replace(b"ET)", b"UTC)"),
                    CPI.replace(b"0.1", b"<script>0.1</script>"), b"\xff", b"x"*(bls.SIZE_LIMIT+1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                read(raw)
        self.assertEqual(read(b"<script>trade now</script>"+CPI), read())
        for token in (b"6,00", b"600000", b"6e3", b"-2,000", b"N/A"):
            with self.assertRaises(ValueError):
                read(JOBS.replace(b"6,000", token), "empsit")

    def test_inconsistent_or_stale_receipt(self):
        t = ms("2027-01-01T10:50")
        for r in (True, t+1, t-bls.MAX_AGE_MS-1):
            with self.assertRaises(ValueError):
                read(received=r, at=t)
        for close in (t-300000, t+300000, t-1):
            with self.assertRaises(ValueError):
                bls.parse("cpi", CPI, received_ms=t, close_ms=close, asof_ms=t)

    def test_recheck_exact_schema_and_dates_from_a_saved_meeting(self):
        now = ms("2027-01-01T10:50")
        for key, body in [("cpi", CPI), ("empsit", JOBS)]:
            item = read(body, key, at=now)
            limit = now + bls.MAX_AGE_MS
            self.assertTrue(bls.valid(key, item, now, now))
            self.assertTrue(bls.valid(key, item, limit, limit))
            for close, at in ((limit, limit+1), (now, now+300000), (now, True), (False, now),
                              (now-300000, now-1), (now+1, now+1), (now, float(now))):
                self.assertFalse(bls.valid(key, item, close, at))
            for field in item:
                wrong = dict(item)
                del wrong[field]
                self.assertFalse(bls.valid(key, wrong, now, now))
            for changes in (dict(extra="query"), dict(provider="OTHER"), dict(release="other"),
                            dict(period="2026-1"), dict(period="2026-12"), dict(period="2026-13"),
                            dict(received_ms=True), dict(received_ms=now+1), dict(received_ms=now-bls.MAX_AGE_MS-1),
                            dict(issue="USDL-27-1764"), dict(issue="USDL-26-0000\n"), dict(issue=123),
                            dict(embargo_ms=10**80), dict(scheduled_ms=10**80),
                            dict(embargo_ms=item["embargo_ms"]+1), dict(scheduled_ms=item["scheduled_ms"]-1),
                            dict(embargo_ms=ms("2026-12-12T13:30")), dict(scheduled_ms=ms("2027-01-03T13:30")),
                            dict(scheduled_ms=ms("2027-02-08T13:30")), dict(embargo_ms=ms("2026-11-20T13:30"))):
                with self.subTest(key=key, field=changes):
                    self.assertFalse(bls.valid(key, dict(item, **changes), now, now))

    def test_recheck_numeric_precision_and_meaning(self):
        at = ms("2027-01-01T10:50")
        for key, body, field in (("cpi", CPI, "monthly_sa_pct"), ("cpi", CPI, "yearly_nsa_pct"),
                                 ("cpi", CPI, "previous_monthly_sa_pct"),
                                 ("empsit", JOBS, "unemployment_pct")):
            item = read(body, key, at=at)
            for bad in (True, None, "4.0", 4, 0.01, float("nan"), float("inf"), -100., 100.):
                self.assertFalse(bls.valid(key, dict(item, **{field: bad}), at, at))
        jobs = read(JOBS, "empsit", at=at)
        self.assertFalse(bls.valid("empsit", dict(jobs, unemployment_pct=-0.1), at, at))
        for bad in (-6000., True, 50, 0, 10**12):
            self.assertFalse(bls.valid("empsit", dict(jobs, nonfarm_change=bad), at, at))

    def test_no_splicing_or_search_for_a_more_convenient_headline(self):
        for content in (b"<!--remarks-->", b"</PRE><PRE>", b"<span/>", b"<?pi?>", b"&#48;"):
            with self.assertRaises(ValueError):
                read(CPI.replace(b"0.1", content+b"0.1"))
        with self.assertRaises(ValueError):
            read(CPI.replace(b"The Consumer Price Index for", b"Unsupported lead. The Consumer Price Index for"))
        with self.assertRaises(ValueError):
            read(CPI+b"<PRE>the U.S. Bureau of Labor Statistics reported today.</PRE>")
