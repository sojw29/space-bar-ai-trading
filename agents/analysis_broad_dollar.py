"""Read-only FRED DTWEXBGS. Daily observations arrive with the weekly H.10 release."""
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from agents.analysis_rates import MAX_AGE_MS
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTWEXBGS"
SIZE_LIMIT = 131_072
_ERROR = "INVALID_BROAD_DOLLAR"
_FIELDS = {"provider", "series", "received_ms", "current", "previous"}
_VALUE = re.compile(r"(?:0|[1-9][0-9]{0,3})\.[0-9]{4}")
_START = date(2006, 1, 2)
_INVALID = (ValueError, TypeError, KeyError, ArithmeticError, OSError)


class ExpiredIndex(ValueError):
    """A well-formed receipt or its latest published observation has aged out."""


def _require(ok):
    if not ok:
        raise ValueError(_ERROR)


def _weekday(label):
    _require(type(label) is str and len(label) == 10)
    day = date.fromisoformat(label)
    _require(day.isoformat() == label and day.weekday() < 5)
    return day


def _value(raw):
    return type(raw) is str and _VALUE.fullmatch(raw) and raw != "0.0000"


def _observation(item):
    _require(type(item) is dict and item.keys() == {"date", "value"} and _value(item["value"]))
    day = _weekday(item["date"])
    _require(day >= _START)
    return day


def _ny(ms):
    return datetime.fromtimestamp(ms // 1000, ZoneInfo("America/New_York")).date()


def _check(receipt, close_ms, asof_ms):
    _require(type(receipt) is dict and receipt.keys() == _FIELDS and
             receipt["provider"] == "FRED" and receipt["series"] == "DTWEXBGS")
    received = receipt["received_ms"]
    _require(all(type(t) is int and 10**12 <= t < 10**13 for t in (received, close_ms, asof_ms))
             and close_ms % INTERVAL_MS == 0 and close_ms <= asof_ms < close_ms + INTERVAL_MS
             and received <= asof_ms)
    current = _observation(receipt["current"])
    previous = _observation(receipt["previous"])
    # FRED's observation date cannot establish availability. A later replay
    # must still reject any observation that was future-dated on receipt.
    _require(1 <= (current - previous).days <= 7 and current < _ny(received))
    if asof_ms - received > MAX_AGE_MS or (_ny(asof_ms) - current).days > 12:
        raise ExpiredIndex("EXPIRED_BROAD_DOLLAR")


def valid(receipt, close_ms, asof_ms):
    """Check saved evidence at this meeting's cutoff, independently of today's date."""
    try:
        _check(receipt, close_ms, asof_ms)
        return True
    except _INVALID:
        return False


def _observations(raw, received_ms):
    _require(type(raw) is bytes and 0 < len(raw) <= SIZE_LIMIT)
    text = raw.decode("ascii")
    ending = "\r\n" if "\r" in text else "\n"
    _require(text.endswith(ending))
    header, *rows = text[:-len(ending)].split(ending)
    _require(header == "observation_date,DTWEXBGS")
    last_day = previous = current = None
    for line in rows:
        label, value = line.split(",")
        day = _weekday(label)
        # The fixed, unfiltered feed covers every weekday from Jan 2, 2006.
        # Permit a longer history, but never a cropped start or missing row.
        if last_day is None:
            _require(day <= _START)
        else:
            _require((day - last_day).days == (3 if last_day.weekday() == 4 else 1))
        last_day = day
        if value:
            _require(_value(value))
            previous, current = current, dict(date=label, value=value)
    # Blank cells mark non-publication days. Validate even the final date,
    # without carrying a price forward to any of the empty cells.
    _require(previous is not None and last_day < _ny(received_ms))
    return current, previous


def parse(raw, received_ms):
    """Keep only the two latest printed values, exactly as the publisher supplied them."""
    try:
        _require(type(received_ms) is int and 10**12 <= received_ms < 10**13)
        current, previous = _observations(raw, received_ms)
        receipt = dict(provider="FRED", series="DTWEXBGS", received_ms=received_ms,
                       current=current, previous=previous)
        _check(receipt, received_ms // INTERVAL_MS * INTERVAL_MS, received_ms)
        return receipt
    except ExpiredIndex:
        raise
    except _INVALID:
        raise ValueError(_ERROR) from None
