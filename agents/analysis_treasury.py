"""Read-only US Treasury daily yield curve. Atom updates are not release times."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


SIZE_LIMIT = 262144
_BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
_QUERY = "?data=daily_treasury_yield_curve"
_FEED = _BASE + "-item" + _QUERY
_TITLE = "DailyTreasuryYieldCurveRateData"
_ATOM = "{http://www.w3.org/2005/Atom}"
_ADO = "http://schemas.microsoft.com/ado/2007/08/dataservices"
_DATA = "{" + _ADO + "}"
_META = "{" + _ADO + "/metadata}"
_TYPE = _META + "type"
_YIELDS = {_DATA + "BC_" + k for k in (
    "1MONTH", "1_5MONTH", "2MONTH", "3MONTH", "4MONTH", "6MONTH", "1YEAR", "2YEAR",
    "3YEAR", "5YEAR", "7YEAR", "10YEAR", "20YEAR", "30YEAR", "30YEARDISPLAY")}
_KEYS = {"source", "date", "updated_ms", "received_ms", "two_pct", "ten_pct"}
_ERRORS = (KeyError, TypeError, ValueError, ArithmeticError, OSError, ET.ParseError)


def _require(ok):
    if not ok:
        raise ValueError("INVALID_TREASURY_YIELDS")


def _ny(ms):
    _require(type(ms) is int and ms > 0)
    return datetime.fromtimestamp(ms//1000, ZoneInfo("America/New_York")).date()


def _month(day, previous):
    if not previous:
        return day.replace(day=1)
    # Even the final day of the previous month would be too old after day 5.
    _require(day.day <= 5)
    return (day.replace(day=1)-timedelta(days=1)).replace(day=1)


def _url(at_ms, previous):
    try:
        return _BASE + _QUERY + f"&field_tdr_date_value_month={_month(_ny(at_ms), previous):%Y%m}"
    except _ERRORS:
        raise ValueError("INVALID_TREASURY_YIELDS") from None


def url(at_ms):
    return _url(at_ms, False)


def previous_url(at_ms):
    """Only the directly preceding New York month, never a caller-supplied date."""
    return _url(at_ms, True)


def valid(receipt, close_ms, asof_ms):
    """Do not carry a quote across a change of New York query month."""
    return _valid(receipt, close_ms, asof_ms, previous=False)


def valid_previous(receipt, close_ms, asof_ms):
    """For a same-slot dashboard note only. Not a current observation."""
    return _valid(receipt, close_ms, asof_ms, previous=True)


def _valid(receipt, close_ms, asof_ms, *, previous):
    try:
        if (type(receipt) is not dict or receipt.keys() != _KEYS or receipt["source"] != "UST"
                or type(close_ms) is not int or close_ms <= 0 or close_ms % INTERVAL_MS
                or not all(type(receipt[k]) is float and -100 < receipt[k] <= 100
                           and Decimal(str(receipt[k])).as_tuple().exponent >= -6
                           for k in ("two_pct", "ten_pct"))):
            return False
        day = date.fromisoformat(receipt["date"])
        update, received = receipt["updated_ms"], receipt["received_ms"]
        return (day.isoformat() == receipt["date"] and day <= _ny(update)
                and (not previous or close_ms <= received)
                and all(_month(d, previous) == day.replace(day=1) and 0 <= (d-day).days <= 5
                        for d in (_ny(received), _ny(asof_ms)))
                and close_ms <= asof_ms < close_ms + INTERVAL_MS
                and update <= received <= asof_ms <= received+MAX_AGE_MS)
    except _ERRORS:
        return False


def _fields(node, allowed):
    """Match direct children only. Do not accept duplicate or shadow fields."""
    _require(not (node.text or "").strip())
    result = {}
    for child in node:
        _require(child.tag in allowed and child.tag not in result and not (child.tail or "").strip())
        result[child.tag] = child
    return result


def _text(node, attrs=None):
    _require(not len(node) and node.attrib == (attrs or {}))
    return node.text or ""


def _updated(node):
    raw = _text(node)
    _require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", raw))
    return int(datetime.fromisoformat(raw[:-1]+"+00:00").timestamp()) * 1000


def _entry(entry, month, updated):
    _require(not entry.attrib)
    parts = _fields(entry, {_ATOM + k for k in ("title", "id", "updated", "author", "link", "category", "content")})
    content = parts[_ATOM+"content"]
    _require(content.attrib == {"type": "application/xml"})
    props = _fields(content, {_META+"properties"})[_META+"properties"]
    _require(not props.attrib)
    fields = _fields(props, _YIELDS | {_DATA+"Id", _DATA+"NEW_DATE"})
    number = _text(fields[_DATA+"Id"], {_TYPE: "Edm.Int32"})
    identifier = _FEED + "&id=" + number
    _require(re.fullmatch("[1-9][0-9]{0,9}", number) and int(number) < 2**31
             and _text(parts[_ATOM+"id"]) == identifier)
    if _ATOM+"title" in parts:
        _require(not _text(parts[_ATOM+"title"], {"type": "text"}))
    if _ATOM+"author" in parts:
        author = parts[_ATOM+"author"]
        _require(not author.attrib and not _text(_fields(author, {_ATOM+"name"})[_ATOM+"name"]))
    if _ATOM+"link" in parts:
        _require(not _text(parts[_ATOM+"link"], dict(rel="edit", title="DailyTreasuryYieldCurveRateDatum",
                           href=identifier.removeprefix("https://home.treasury.gov"))))
    if _ATOM+"category" in parts:
        _require(not _text(parts[_ATOM+"category"], dict(scheme=_ADO+"/scheme",
                           term="TreasuryDataWarehouseModel.DailyTreasuryYieldCurveRateDatum")))
    raw = _text(fields[_DATA+"NEW_DATE"], {_TYPE: "Edm.DateTime"})
    day = date.fromisoformat(raw[:10])
    stamp = _updated(parts[_ATOM+"updated"])
    _require(raw == day.isoformat()+"T00:00:00" and day.replace(day=1) == month
             and day <= _ny(stamp) and stamp <= updated)
    rates = {}
    for key in fields.keys() & _YIELDS:
        value = _text(fields[key], {_TYPE: "Edm.Double"})
        _require(re.fullmatch(r"-?(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,6})?", value))
        rates[key] = float(value)
        _require(-100 < rates[key] <= 100)
    return number, day, rates[_DATA+"BC_2YEAR"], rates[_DATA+"BC_10YEAR"]


def parse(raw_bytes, received_ms):
    """Validate the complete monthly response before selecting its latest date."""
    return _parse(raw_bytes, received_ms, previous=False)


def parse_previous(raw_bytes, received_ms):
    """Validate a fresh, separate response for the previous month."""
    return _parse(raw_bytes, received_ms, previous=True)


def _parse(raw_bytes, received_ms, *, previous):
    try:
        _require(type(raw_bytes) is bytes and 0 < len(raw_bytes) <= SIZE_LIMIT)
        raw = raw_bytes.decode("utf-8-sig")
        # The provider's fixed Atom ids use &amp;. Reject DTDs, custom
        # entities and alternate encodings before invoking the XML parser.
        _require("<!" not in raw and "\0" not in raw and not re.search(r"&(?!amp;)", raw)
                 and "<?" not in raw.removeprefix("<?xml "))
        if raw.startswith("<?xml "):
            encoding = re.search(r"""encoding\s*=\s*["']([^"']+)""", raw.partition("?>")[0])
            _require(not encoding or encoding[1].lower() == "utf-8")
        root = ET.fromstring(raw)
        _require(root.tag == _ATOM+"feed" and root.attrib in (
            {}, {"{http://www.w3.org/XML/1998/namespace}base": _BASE}))
        entries = root.findall(_ATOM+"entry")
        _require(len(entries) <= 31)
        for entry in entries:
            _require(not (entry.tail or "").strip())
            root.remove(entry)
        header = _fields(root, {_ATOM + k for k in ("id", "title", "link", "updated")})
        _require(_text(header[_ATOM+"id"]) == _FEED
                 and _text(header[_ATOM+"title"], {"type": "text"}) == _TITLE)
        if _ATOM+"link" in header:
            _require(not _text(header[_ATOM+"link"], {"rel": "self", "title": _TITLE, "href": _TITLE}))
        updated = _updated(header[_ATOM+"updated"])
        month = _month(_ny(received_ms), previous)
        _require(0 < updated <= received_ms)
        if not entries:
            return None
        numbers, rows = set(), {}
        for entry in entries:
            number, day, two, ten = _entry(entry, month, updated)
            _require(number not in numbers and day not in rows)
            numbers.add(number)
            rows[day] = dict(source="UST", date=day.isoformat(), updated_ms=updated,
                             received_ms=received_ms, two_pct=two, ten_pct=ten)
        receipt = rows[max(rows)]
        _require(_valid(receipt, received_ms - received_ms % INTERVAL_MS, received_ms, previous=previous))
        return receipt
    except _ERRORS:
        raise ValueError("INVALID_TREASURY_YIELDS") from None


def metrics(receipt):
    two, ten = (Decimal(str(receipt[k])) for k in ("two_pct", "ten_pct"))
    return dict(receipt, slope_bps=float((ten-two)*100))
