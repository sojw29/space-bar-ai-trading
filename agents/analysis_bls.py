"""Conservative BLS headline reader. No requests, HTML output or trading permissions."""
from datetime import datetime, timedelta
from html.parser import HTMLParser
import re
from zoneinfo import ZoneInfo

from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

URLS = {"cpi": "https://www.bls.gov/news.release/cpi.htm",
        "empsit": "https://www.bls.gov/news.release/empsit.htm"}
SIZE_LIMIT = 1_500_000
_MONTHS = "January February March April May June July August September October November December".split()
_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
_DATE = r"([A-Za-z]{6,9}), ([A-Za-z]{3,9}) ([0-9]{1,2}), (20[0-9]{2})"
_ISSUE = r"(USDL-[0-9]{2}-[0-9]{4})"
_HOUR = r"8:30 a\.m\. \(ET\)"
_PREFIX = {"cpi": "Consumer Price Index news release", "empsit": "Employment Situation"}
_FIELDS = {"provider", "release", "issue", "period", "embargo_ms", "scheduled_ms", "received_ms"}
_VALUES = {"cpi": {"monthly_sa_pct", "yearly_nsa_pct"}, "empsit": {"nonfarm_change", "unemployment_pct"}}
_PRIOR = {"previous_period", "previous_monthly_sa_pct"}
_ERROR = "INVALID_BLS_RELEASE"


def _new_york():
    # Keep this optional feed isolated on systems without the IANA timezone database.
    try:
        return ZoneInfo("America/New_York")
    except (KeyError, OSError):
        raise ValueError(_ERROR) from None


def _require(ok):
    if not ok:
        raise ValueError(_ERROR)


class _Release(HTMLParser):
    """Only unmarked official preformatted release blocks can supply facts."""
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.pieces = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        _require(self.current is None)
        if tag == "pre":
            _require(not attrs)
            self.current = []

    def handle_endtag(self, tag):
        if self.current is not None or tag == "pre":
            _require(self.current is not None and tag == "pre")
            self.pieces.append(" ".join("".join(self.current).split()))
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_comment(self, data):
        _require(self.current is None)

    handle_entityref = handle_charref = handle_decl = handle_pi = unknown_decl = handle_comment


def _one(pattern, text):
    matches = re.findall(pattern, text)
    _require(len(matches) == 1)
    return matches[0]


def _time(day, month, date, year):
    stamp = datetime(int(year), _MONTHS.index(month)+1, int(date), 8, 30, tzinfo=_new_york())
    _require(_DAYS[stamp.weekday()] == day)
    return stamp


def _following(month):
    return (month.replace(day=1)+timedelta(days=32)).replace(day=1)


def _release_time(ms):
    stamp = datetime.fromtimestamp(ms//1000, _new_york())
    _require(ms % 1000 == 0 and stamp.weekday() < 5 and
             (stamp.hour, stamp.minute, stamp.second) == (8, 30, 0))
    return stamp


def valid(key, receipt, close_ms, asof_ms):
    """Recheck the typed receipt at the meeting's cutoff, never the viewer's clock."""
    try:
        if type(key) is not str or key not in URLS or type(receipt) is not dict:
            return False
        prior = key == "cpi" and "previous_period" in receipt
        fields = _FIELDS | _VALUES[key]
        if prior:
            fields.update(_PRIOR)
        if receipt.keys() != fields or receipt["provider"] != "BLS" or receipt["release"] != key:
            return False
        received, embargo, schedule = (receipt[k] for k in ("received_ms", "embargo_ms", "scheduled_ms"))
        if (not all(type(t) is int and t > 0 for t in (close_ms, asof_ms, received, embargo, schedule))
                or close_ms % INTERVAL_MS or not close_ms <= asof_ms < close_ms + INTERVAL_MS
                or not embargo <= received <= asof_ms < schedule or asof_ms-received > MAX_AGE_MS):
            return False
        pub, next_pub = _release_time(embargo), _release_time(schedule)
        if (not re.fullmatch(_ISSUE, receipt["issue"]) or receipt["issue"][5:7] != str(pub.year)[-2:]
                or not re.fullmatch(r"20[0-9]{2}-[0-9]{2}", receipt["period"])):
            return False
        ref = datetime.fromisoformat(receipt["period"]+"-01").replace(tzinfo=_new_york())
        if prior and (type(receipt["previous_period"]) is not str or
                      receipt["previous_period"] != (ref-timedelta(days=1)).strftime("%Y-%m")):
            return False
        release_month = _following(ref)
        if (not release_month <= pub < _following(release_month)
                or not _following(release_month) <= next_pub < _following(_following(release_month))):
            return False
        if key == "empsit":
            jobs = receipt["nonfarm_change"]
            if type(jobs) is not int or not 1000 <= abs(jobs) <= 999_999_999:
                return False
        minimum = -99.9 if key == "cpi" else 0.
        values = _VALUES[key] | {"previous_monthly_sa_pct"} if prior else _VALUES[key]
        return all(type(receipt[k]) is float and minimum <= receipt[k] < 100.
                   and round(receipt[k], 1) == receipt[k] for k in values if k != "nonfarm_change")
    except (ValueError, TypeError, ArithmeticError, OSError):
        return False


def _metadata(key, first, text):
    if key == "cpi":
        *date, issue = _one(r"^Transmission of material in this release is embargoed until "
                            + _HOUR + " " + _DATE + " " + _ISSUE + " ", first)
        heading = "CONSUMER PRICE INDEX"
    else:
        issue, *date = _one(r"^Transmission of material in this news release is embargoed until "
                            + _ISSUE + " " + _HOUR + " " + _DATE + " ", first)
        heading = "THE EMPLOYMENT SITUATION"
    pub = _time(*date)
    label, year = _one(heading+r" - ([A-Z]{3,9}) (20[0-9]{2}) ", first)
    name = label.title()
    ref = datetime(int(year), _MONTHS.index(name)+1, 1, tzinfo=_new_york())
    period = _following(ref)
    month, year, *date = _one(
        "The "+_PREFIX[key]+r" for ([A-Za-z]{3,9}) (20[0-9]{2}) is scheduled to be published on "
        + _DATE + ", at " + _HOUR + r"\.", text)
    next_pub = _time(*date)
    _require(month == _MONTHS[period.month-1] and int(year) == period.year)
    lead = first.split(f"{heading} - {label} {ref.year} ", 1)[1]
    return dict(provider="BLS", release=key, issue=issue, period=ref.strftime("%Y-%m"),
                embargo_ms=int(pub.timestamp()*1000), scheduled_ms=int(next_pub.timestamp()*1000)), ref, lead


def _metrics(key, text, ref):
    month = _MONTHS[ref.month-1]
    if key == "cpi":
        # Monthly change is seasonally adjusted. The 12-month comparison is not.
        first = r"^The Consumer Price Index for All Urban Consumers \(CPI-U\) "
        verb = r"(increased|decreased|rose|fell) ([0-9]{1,2}\.[0-9]) percent "
        year = r"Over the last 12 months, the all items index "
        headline = first+verb+"on a seasonally adjusted basis in "+month
        end = r"the U\.S\. Bureau of Labor Statistics reported today\. "
        # Keep the original release grammar, even for a comparison we skip.
        part = r"([0-9]{1,2}\.[0-9]) percent in ([A-Za-z]{3,9})"
        prior = r"(?: after (rising|falling|increasing|decreasing) "+part+r"(?: and "+part+r")?)?, "
        a, b, change, value, name, older, second, c, d = _one(
            headline+prior+end+year+verb+r"before seasonal adjustment\.", text)

        def signed(word, value):
            return float(value) * (-1 if word in ("fell", "decreased", "falling", "decreasing") else 1)
        result = dict(monthly_sa_pct=signed(a, b), yearly_nsa_pct=signed(c, d))
        # Only the immediately preceding month in this release is comparable.
        # A repeated, skipped or out-of-order month disqualifies the whole pair.
        previous = ref-timedelta(days=1)
        amount = r"(?:0|[1-9][0-9]?)\.[0-9]"
        if (change and re.fullmatch(amount, value) and name == _MONTHS[previous.month-1]
                and (not second or (re.fullmatch(amount, older) and second == _MONTHS[previous.month-2]))):
            result.update(previous_period=previous.strftime("%Y-%m"), previous_monthly_sa_pct=signed(change, value))
        return result
    jobs = r"[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2}"
    lead = _one(r"^Total nonfarm payroll employment ([^.]{1,120}), and the unemployment rate "
                r"([^,]{1,70}), the U\.S\. Bureau of Labor Statistics reported today\.", text)
    count, rate = lead
    unchanged = re.fullmatch("was essentially unchanged in "+month+r" \(([+-]"+jobs+r")\)", count)
    if unchanged:
        change = int(unchanged[1].replace(",", ""))
    else:
        match = re.fullmatch("(increased|rose|decreased|declined|fell) by ("+jobs+") in "+month, count)
        _require(match)
        change = int(match[2].replace(",", "")) * (1 if match[1] in ("rose", "increased") else -1)
    rate = re.fullmatch(r"(?:(?:was unchanged|changed little|held steady) at|"
                        r"(?:increased|rose|decreased|declined|fell) to) ([0-9]{1,2}\.[0-9]) percent", rate)
    _require(rate)
    return dict(nonfarm_change=change, unemployment_pct=float(rate[1]))


def parse(key, body, *, received_ms, close_ms, asof_ms):
    """Return named scalars from an already received release, or withhold all of it."""
    try:
        _require(key in URLS and type(body) is bytes and 0 < len(body) <= SIZE_LIMIT)
        reader = _Release()
        reader.feed(body.decode("utf-8"))
        reader.close()
        _require(reader.current is None and reader.pieces)
        text = " ".join(reader.pieces)
        _require(len(text) <= 80_000 and text.count("embargoed until") == 1)
        _require(text.count("the U.S. Bureau of Labor Statistics reported today.") == 1)
        _require(text.count(_PREFIX[key]+" for ") == 1 and text.count("USDL-") == 1)
        meta, ref, lead = _metadata(key, reader.pieces[0], text)
        receipt = dict(meta, received_ms=received_ms, **_metrics(key, lead, ref))
        _require(valid(key, receipt, close_ms, asof_ms))
        return receipt
    except (ValueError, TypeError, ArithmeticError, AssertionError, IndexError):
        raise ValueError(_ERROR) from None
