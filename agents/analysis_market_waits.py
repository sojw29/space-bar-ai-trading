"""Per-process admission times for public chart reads. The caller holds the report lock."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil, inf
from urllib.error import HTTPError

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_INTERVAL = INTERVAL_MS // 1000
_LIMITS = {"MARKET_RATE_LIMITED", "HTTP_RATE_LIMITED"}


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
        elif isinstance(exc, HTTPError) and exc.code in (429, 503):
            delay = _retry_seconds((exc.headers or {}).get("Retry-After"), clock())
            if exc.code == 429:
                self._extend(venue, tick+max(_INTERVAL, delay or 0), "HTTP_RATE_LIMITED", "CHART")
            elif delay:
                self._extend(venue, tick+delay, "HTTP_UNAVAILABLE", "CHART")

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
