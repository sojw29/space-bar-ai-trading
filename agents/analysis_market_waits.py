"""Public HTTP retry delays and per-process chart admission times."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil, inf
from http.client import HTTPException
from socket import gaierror
from ssl import SSLError
from urllib.error import HTTPError, URLError

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_INTERVAL = INTERVAL_MS // 1000
_LIMITS = {"MARKET_RATE_LIMITED", "HTTP_RATE_LIMITED"}


def transport_reason(error):
    if isinstance(error, HTTPError):
        if error.code == 429:
            return "RATE_LIMIT"
        if error.code in (401, 403):
            return "ACCESS_DENIED"
        if 300 <= error.code < 400:
            return "REDIRECT"
        return "SERVER" if 500 <= error.code < 600 else "HTTP"
    if isinstance(error, URLError):
        error = error.reason
    if isinstance(error, TimeoutError):
        return "TIMEOUT"
    if isinstance(error, gaierror):
        return "DNS"
    if isinstance(error, SSLError):
        return "TLS"
    return "NETWORK"


_CHART_ERRORS = {
    "MARKET_RATE_LIMITED":"RATE_LIMIT", "MARKET_TIMEOUT":"TIMEOUT",
    "MARKET_SERVER_ERROR":"SERVER", "MARKET_REJECTED":"REJECTED",
    "MARKET_STATUS_INVALID":"INVALID_RESPONSE", "OHLCV_SOURCE_UNAVAILABLE":"INVALID_RESPONSE",
    "OHLCV_RESPONSE_TOO_LARGE":"INVALID_RESPONSE", "INVALID_MARKET_IDENTITY":"IDENTITY",
    "MISSING_MARKET_METADATA":"IDENTITY", "INVALID_MARKET_CLOCK":"CLOCK",
    "MARKET_CLOCK_AHEAD":"CLOCK", "MARKET_CLOCK_ROLLBACK":"CLOCK",
    "INSUFFICIENT_OHLCV":"SHORT_HISTORY", "STALE_OR_INSUFFICIENT_CANDLES":"STALE_OR_SHORT",
    "INVALID_OKX_CANDLE":"INVALID_BAR", "INVALID_OHLCV_ROW":"INVALID_BAR",
    "INVALID_CANDLE_TIMESTAMP":"INVALID_BAR", "INVALID_OHLCV_VALUE":"INVALID_BAR",
    "INVALID_OHLC_ORDER":"INVALID_BAR", "INVALID_CANDLE_VALUE":"INVALID_BAR",
    "NONFINITE_CANDLE":"INVALID_BAR", "DUPLICATE_CANDLE":"DUPLICATE",
    "NON_CONTIGUOUS_CANDLES":"GAP", "STALE_MARKET":"STALE",
    "MARKET_WINDOW_EXPIRED":"WINDOW_CHANGED", "HISTORY_CONFLICT":"HISTORY_CONFLICT",
    "CLOSED_BAR_CHANGED":"REVISED",
}


def chart_failure(previous, error, started, retained):
    """Summarize actual rejected chart reads without echoing payloads or exception text."""
    reason = "UNVERIFIED"
    if isinstance(error,(OSError,HTTPException)):
        reason = transport_reason(error)
    elif isinstance(error,ValueError) and len(error.args)==1 and type(error.args[0]) is str:
        reason = _CHART_ERRORS.get(error.args[0],reason)
    ongoing = previous and previous["status"]=="OPEN"
    return dict(status="OPEN", reason=reason, attempts=previous["attempts"]+1 if ongoing else 1,
                first_attempt=previous["first_attempt"] if ongoing else started.isoformat(),
                last_attempt=started.isoformat(), retained_close_ms=retained)


def _retry_seconds(value, now):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        digits = value.lstrip("0") or "0"
        # A delay beyond the representable calendar must never wrap to an early retry.
        return int(digits) if len(digits) <= 12 else inf
    if not 0 < len(value) <= 128:
        return None
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, ceil((date-now).total_seconds()))
    except (TypeError, ValueError, OverflowError, IndexError):
        return None


def http_wait(error, clock):
    """Seconds before a chart or RSS read may be retried. Zero imposes no extra wait."""
    if error.code not in (429, 503):
        return 0
    delay = _retry_seconds((error.headers or {}).get("Retry-After"), clock()) or 0
    return max(_INTERVAL, delay) if error.code == 429 else delay


class MarketWaits:
    """Use elapsed time after admission. Refreshes and wall-clock jumps cannot shorten it."""

    def __init__(self):
        self.deadlines = {}
        self.seen = {}

    def _extend(self, venue, until, reason, source):
        if venue not in self.deadlines or self.deadlines[venue][0] < until:
            self.deadlines[venue] = (until, reason, source)

    def failed(self, venue, exc, clock, tick):
        if isinstance(exc, ValueError) and str(exc) == "MARKET_RATE_LIMITED":
            self._extend(venue, tick+_INTERVAL, "MARKET_RATE_LIMITED", "CHART")
        elif isinstance(exc, HTTPError):
            delay = http_wait(exc, clock)
            if delay:
                reason = "HTTP_RATE_LIMITED" if exc.code == 429 else "HTTP_UNAVAILABLE"
                self._extend(venue, tick+delay, reason, "CHART")

    def observed(self, venue, view, tick):
        incident = view["incident"]
        if not incident or incident["recovery"] != "PENDING" or incident["last_code"] not in _LIMITS:
            return
        stamp = datetime.fromisoformat(view["last_poll"])
        if stamp == self.seen.get(venue):
            return
        self.seen[venue] = stamp
        remaining = _INTERVAL - (datetime.fromisoformat(view["checked"])-stamp).total_seconds()
        if remaining > 0:
            self._extend(venue, tick+remaining, incident["last_code"], "OBSERVER")

    def active(self, venue, tick):
        return venue in self.deadlines and tick < self.deadlines[venue][0]

    def report(self, tick):
        return {venue:dict(reason=reason, source=source,
                           remaining_seconds=ceil(until-tick) if until != inf else None)
                for venue,(until,reason,source) in self.deadlines.items() if tick < until}
