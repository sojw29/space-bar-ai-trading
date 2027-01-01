"""ECB fixed-rate policy corridor. Only verified effective dates and annual rates leave this reader."""
from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser
import re
from zoneinfo import ZoneInfo

from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


URL = "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/key_ecb_interest_rates/html/index.en.html"
SIZE_LIMIT = 262_144
_ERROR = "INVALID_ECB_POLICY"
_FIXED_FROM = date(2008, 10, 15)
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_COLUMNS = ("deposit", "refinancing", "lending")
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_RATE = re.compile(r"-?(?:0|[1-9][0-9]?)\.[0-9]{2}")


class ExpiredRates(ValueError):
    """The observation, not necessarily the underlying rate, needs refreshing."""


def _require(ok):
    if not ok:
        raise ValueError(_ERROR)


def _date(value):
    _require(type(value) is str and len(value) == 10)
    stamp = date.fromisoformat(value)
    _require(stamp.isoformat() == value)
    return stamp


def _effective(row):
    _require(type(row) is dict and row.keys() == {"date", *_COLUMNS})
    rates = [row[k] for k in _COLUMNS]
    _require(all(type(r) is str and _RATE.fullmatch(r) and r != "-0.00" for r in rates))
    floor, main, ceiling = map(Decimal, rates)
    _require(floor < main < ceiling)
    return _date(row["date"])


def _changed(current, previous):
    # Both rows already contain canonical decimal strings. At least one
    # facility must differ for a comparison with the previous rate change.
    return any(current[k] != previous[k] for k in _COLUMNS)


def _day(received_ms, close_ms, asof_ms):
    _require(all(type(t) is int and 10**12 <= t < 10**13 for t in (received_ms, close_ms, asof_ms))
             and close_ms % INTERVAL_MS == 0 and close_ms <= asof_ms < close_ms + INTERVAL_MS
             and received_ms <= asof_ms)
    zone = ZoneInfo("Europe/Berlin")
    received = datetime.fromtimestamp(received_ms // 1000, zone).date()
    # A future row excluded today may become effective tomorrow. Refetch
    # at the civil-day boundary without inferring an intraday change time.
    if asof_ms - received_ms > MAX_AGE_MS or datetime.fromtimestamp(asof_ms // 1000, zone).date() != received:
        raise ExpiredRates("EXPIRED_ECB_POLICY")
    return received


def valid(receipt, close_ms, asof_ms):
    try:
        _require(type(receipt) is dict and receipt.keys() == {"provider", "received_ms", "current", "previous"}
                 and receipt["provider"] == "ECB")
        day = _day(receipt["received_ms"], close_ms, asof_ms)
        current, previous = receipt["current"], receipt["previous"]
        return _FIXED_FROM <= _effective(previous) < _effective(current) <= day and _changed(current, previous)
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError):
        return False


class _Page(HTMLParser):
    """Recognize a single official table. Ignore page scripts, styles and navigation."""
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.canonical, self.author, self.published = [], [], []
        self.head = self.main = self.table = False
        self.parts = []
        self.parents = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.head = True
        if tag == "main":
            self.main = True
        if self.main:
            _require(tag not in ("noscript", "textarea", "template", "iframe", "script", "style")
                     and "hidden" not in dict(attrs))
        if self.head and tag in ("meta", "link"):
            fields = dict(attrs)
            if ("rel", "canonical") in attrs:
                _require(tag == "link" and len(fields) == len(attrs))
                self.canonical.append(fields.get("href"))
            if ("name", "author") in attrs or ("property", "article:published_time") in attrs:
                _require(tag == "meta" and len(fields) == len(attrs))
                target = self.author if ("name", "author") in attrs else self.published
                target.append(fields.get("content"))
        if tag == "table":
            _require(self.main and not self.head and not self.parts and not attrs)
            # Check the complete path to the source table, including wrappers
            # outside main. Do not attempt to interpret arbitrary inline CSS.
            _require([name for name, _ in self.parents if name != "div"] == ["html", "body", "main"])
            _require(all(not fields.intersection({"hidden", "inert", "style", "aria-hidden"})
                         for _, fields in self.parents))
            self.table = True
        elif not self.parts and tag not in _VOID:
            _require(len(self.parents) < 128)
            self.parents.append((tag, {name for name, _ in attrs}))
        if self.table:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if not self.parts and tag not in _VOID:
            _require(self.parents and self.parents.pop()[0] == tag)
        if self.table:
            self.parts.append(f"</{tag}>")
        if tag == "table":
            _require(self.table)
            self.table = False
        if tag == "head":
            self.head = False
        if tag == "main":
            _require(not self.table)
            self.main = False

    def handle_data(self, data):
        if self.table:
            self.parts.append(data)

    def handle_entityref(self, name):
        if self.table:
            _require(name == "nbsp")
            self.parts.append(" ")

    def handle_comment(self, data):
        _require(not self.table)

    handle_charref = handle_decl = handle_pi = unknown_decl = handle_comment


_HEADER = ('<table><thead><tr class="notitle"><th colspan="2">Date (with effect from)</th>'
           '<th>Deposit facility</th><th colspan="2">Main refinancing operations</th>'
           '<th>Marginal lending facility</th></tr><tr><th colspan="2"></th><th></th>'
           '<th class="subrow">Fixed rate tenders<br>Fixed rate</th>'
           '<th class="subrow">Variable rate tenders<br>Minimum bid rate</th><th></th></tr></thead><tbody>')
_UNITS = '</tbody><tfoot><tr><td colspan="6">(interest rate levels in percentages per annum)</td></tr>'
_CELL = '<td class="number">'
_ROW = re.compile('<tr>' + _CELL + r'(?:<strong>([0-9]{4})</strong>)?</td>'
                  + _CELL + r'([0-9]{1,2}) ([A-Z][a-z]{2})\.?(?: ?<sup>[1-9]</sup>)?</td>'
                  + (_CELL + r'([0-9.−-]{1,6})</td>')*4 + '</tr>')


def _rows(body, day):
    _require(type(body) is bytes and 0 < len(body) <= SIZE_LIMIT)
    page = _Page()
    page.feed(body.decode("utf-8"))
    page.close()
    _require(not (page.head or page.main or page.table) and page.canonical == [URL]
             and page.author == ["European Central Bank"] and len(page.published) == 1
             and _date(page.published[0]) <= day)
    table = re.sub(r">\s+<", "><", "".join(page.parts))
    _require(table.startswith(_HEADER) and table.endswith("</tfoot></table>") and table.count(_UNITS) == 1
             and all(table.count(f"<{tag}") == table.count(f"</{tag}>") == 1 for tag in ("thead", "tbody", "tfoot")))
    rows = table[len(_HEADER):table.index(_UNITS)]
    offset, year, last, pair = 0, None, None, []
    while offset < len(rows):
        match = _ROW.match(rows, offset)
        _require(match)
        offset = match.end()
        label, number, month, deposit, fixed, variable, lending = match.groups()
        year = label or year
        _require(year)
        effective = date(int(year), _MONTHS.index(month)+1, int(number))
        _require(last is None or effective < last)
        last = effective
        # The historical variable tender column is not a fixed policy rate.
        if effective < _FIXED_FROM:
            continue
        _require(variable == "-")
        row = dict(date=effective.isoformat(), deposit=deposit.replace("−", "-"),
                   refinancing=fixed.replace("−", "-"), lending=lending.replace("−", "-"))
        _effective(row)
        if effective <= day and len(pair) < 2:
            pair.append(row)
    _require(len(pair) == 2 and _changed(*pair))
    return pair


def parse(body, *, received_ms, close_ms, asof_ms):
    try:
        day = _day(received_ms, close_ms, asof_ms)
        current, previous = _rows(body, day)
        return dict(provider="ECB", received_ms=received_ms, current=current, previous=previous)
    except ExpiredRates:
        raise
    except (ValueError, TypeError, LookupError, ArithmeticError, AssertionError, OSError):
        raise ValueError(_ERROR) from None
