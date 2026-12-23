"""Public feed retry hints shared by the paper observer and the chart."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil, inf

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


def http_wait(error, clock):
    """Seconds before a public read may be retried. Zero imposes no extra wait."""
    if error.code not in (429, 503):
        return 0
    delay = _retry_seconds((error.headers or {}).get("Retry-After"), clock()) or 0
    return max(_INTERVAL, delay) if error.code == 429 else delay


def poll_wait(code, fields):
    """Accept only normalized HTTP delays. Older rate-limit receipts imply one bar."""
    if "retry_after_seconds" not in fields:
        return _INTERVAL if code in _LIMITS else 0
    delay = fields["retry_after_seconds"]
    minimum = _INTERVAL if code == "HTTP_RATE_LIMITED" else 0
    if code not in ("HTTP_RATE_LIMITED", "TEMPORARY_HTTP_FAILURE") or (
            delay is not None and (type(delay) is not int or not minimum < delay < 10**12)):
        raise ValueError("INVALID_FAILURE_RECORD")
    return inf if delay is None else delay


def pending_cooldown(health):
    incident = health["failure_runs"]["latest"]
    if incident and incident["recovery"] == "PENDING":
        delay = poll_wait(incident["last_code"], incident)
        if delay:
            return datetime.fromisoformat(health["last_poll_utc"]), delay
    return None
