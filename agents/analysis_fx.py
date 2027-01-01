"""Minimal EUR reference observations from ECB's public XML history."""
from datetime import date, datetime
import re
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
SIZE_LIMIT = 131_072
_ERROR = "INVALID_ECB_FX"
_GESMES = "{http://www.gesmes.org/xml/2002-08-01}"
_CUBE = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube"
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?")
_FIELDS = {"provider", "received_ms", "current", "previous"}


class ExpiredRates(ValueError):
    """Well-formed rates beyond a permitted age."""


def _require(value):
    if not value:
        raise ValueError(_ERROR)


def _rate(s):
    return type(s) is str and _DECIMAL.fullmatch(s) and any("1" <= c <= "9" for c in s)


def _weekday(s):
    _require(type(s) is str and len(s) == 10)
    day = date.fromisoformat(s)
    _require(day.isoformat() == s and day.weekday() < 5)
    return day


def _day(row):
    _require(type(row) is dict and row.keys() == {"date", "usd", "krw"}
             and _rate(row["usd"]) and _rate(row["krw"]))
    return _weekday(row["date"])


def _check(receipt, close_ms, asof_ms):
    _require(type(receipt) is dict and receipt.keys() == _FIELDS and receipt["provider"] == "ECB")
    received = receipt["received_ms"]
    _require(all(type(t) is int and 10**12 <= t < 10**13 for t in (close_ms, asof_ms, received))
             and close_ms % INTERVAL_MS == 0 and close_ms <= asof_ms < close_ms + INTERVAL_MS
             and received <= asof_ms)
    current = _day(receipt["current"])
    _require(1 <= (current - _day(receipt["previous"])).days <= 7)
    # The ECB assigns a civil date, not an intraday publication timestamp.
    # Only the actual server receipt can begin the observation's lifetime.
    zone = ZoneInfo("Europe/Berlin")
    _require(current <= datetime.fromtimestamp(received // 1000, zone).date())
    if (asof_ms - received > MAX_AGE_MS or
            (datetime.fromtimestamp(asof_ms // 1000, zone).date() - current).days > 5):
        raise ExpiredRates("EXPIRED_ECB_FX")


def valid(receipt, close_ms, asof_ms):
    """Validate only against this meeting's clock, including during replay."""
    try:
        _check(receipt, close_ms, asof_ms)
        return True
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError):
        return False


def _observations(body):
    _require(type(body) is bytes and 0 < len(body) <= SIZE_LIMIT)
    # Only flat XML produced by this endpoint. No DTDs, entities, processing
    # instructions, comments, alternate encodings or embedded markup.
    raw = body.decode("ascii").removeprefix('<?xml version="1.0" encoding="UTF-8"?>')
    _require(not any(token in raw for token in ("<!", "<?", "&")))
    root = ET.fromstring(raw)
    _require(root.tag == _GESMES+"Envelope" and len(root) == 3 and not root.attrib)
    subject, sender, series = root
    _require(subject.tag == _GESMES+"subject" and not subject.attrib and not len(subject)
             and subject.text == "Reference rates")
    _require(sender.tag == _GESMES+"Sender" and not sender.attrib and len(sender) == 1
             and sender[0].tag == _GESMES+"name" and not sender[0].attrib and not len(sender[0])
             and sender[0].text == "European Central Bank")
    _require(series.tag == _CUBE and not series.attrib and 2 <= len(series) <= 90)
    for node in root.iter():
        _require(not (node.tail or "").strip())
        if node is not subject and node is not sender[0]:
            _require(not (node.text or "").strip())

    dates = []
    last = None
    for entry in series:
        _require(entry.tag == _CUBE and entry.attrib.keys() == {"time"} and 2 <= len(entry) <= 100)
        label = entry.attrib["time"]
        day = _weekday(label)
        _require(last is None or 1 <= (last-day).days <= 7)
        last = day
        values = {}
        for cell in entry:
            _require(cell.tag == _CUBE and not len(cell) and cell.attrib.keys() == {"currency", "rate"})
            code, rate = cell.attrib["currency"], cell.attrib["rate"]
            _require(re.fullmatch("[A-Z]{3}", code) and code != "EUR" and code not in values and _rate(rate))
            values[code] = rate
        _require({"USD", "KRW"} <= values.keys())
        if len(dates) < 2:
            dates.append(dict(date=label, usd=values["USD"], krw=values["KRW"]))
    return dates


def parse(body, *, received_ms, close_ms, asof_ms):
    """Do not silently skip an incomplete newer row to find an older pair."""
    try:
        current, previous = _observations(body)
        receipt = dict(provider="ECB", received_ms=received_ms, current=current, previous=previous)
        _check(receipt, close_ms, asof_ms)
        return receipt
    except ExpiredRates:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError, ET.ParseError):
        raise ValueError(_ERROR) from None
