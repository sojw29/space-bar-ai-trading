"""Pure calendar for private, opt-in paper research. Times are fixed KST (UTC+09).

Defaults are suggestions only. The caller owns activation, pause, journal state
and checking the actual market/position conditions. No system clock is read.
"""
from calendar import monthrange
from datetime import datetime, timedelta, timezone
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


DEFAULTS = dict(interval=60, morning="08:00", evening="22:00", weekly="18:00",
                monthly="09:00", movement_bps=150, positions=True)
LAG_MS = 30_000
_KEYS = tuple(DEFAULTS)
_CLOCKS = ("morning", "evening", "weekly", "monthly")
_HHMM = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][05]")
_EPOCH = datetime.fromtimestamp(0, timezone(timedelta(hours=9)))


def validate(config):
    """Keep legacy grants unchanged. Independent grading requires explicit opt-in."""
    if (type(config) is not dict or config.keys() - {"audit"} != set(_KEYS)
            or type(config.get("audit", False)) is not bool
            or type(config["interval"]) is not int
            or config["interval"] not in (0, 15, 30, 60, 120, 240)
            or any(type(config[k]) is not str or (config[k] and not _HHMM.fullmatch(config[k]))
                   for k in _CLOCKS)
            or type(config["movement_bps"]) is not int
            or not (config["movement_bps"] == 0 or 25 <= config["movement_bps"] <= 3000)
            or type(config["positions"]) is not bool or not any(config.values())):
        raise ValueError("SCHEDULE_INVALID")
    saved = {k: config[k] for k in _KEYS}
    if config.get("audit"):
        saved["audit"] = True
    return saved


def _kst(ms):
    if type(ms) is not int:
        raise ValueError("SCHEDULE_INVALID")
    try:
        return _EPOCH + timedelta(milliseconds=ms)
    except OverflowError:
        raise ValueError("SCHEDULE_INVALID") from None


def latest_ms(now_ms):
    """UTC close timestamp of the newest five-minute bar eligible after its 30 s reporting lag."""
    _kst(now_ms)
    return (now_ms - LAG_MS) // INTERVAL_MS * INTERVAL_MS


def _slots(config, close_ms):
    """Yield each trigger's first close at or after close_ms, in stable priority order."""
    local = _kst(close_ms)
    if close_ms % INTERVAL_MS:
        raise ValueError("SCHEDULE_INVALID")
    minute = local.hour*60 + local.minute
    interval = config["interval"]
    if interval:
        # All supported periods divide the KST day and align to local midnight.
        yield "interval", close_ms + (-minute % interval)*60_000
    for key in _CLOCKS:
        value = config[key]
        if not value:
            continue
        target = int(value[:2])*60 + int(value[3:])
        if key == "weekly":
            days = 6 - local.weekday()  # Sunday
            if not days and target < minute:
                days = 7
        elif key == "monthly":
            days = 0
            if local.day != 1 or target < minute:
                days = monthrange(local.year, local.month)[1] - local.day + 1
        else:
            days = int(target < minute)
        yield key, close_ms + (days*1440 + target - minute)*60_000
    if config["movement_bps"]:
        yield "movement", close_ms
    if config["positions"]:
        yield "positions", close_ms
    if config.get("audit"):
        yield "audit", close_ms


def due(config, close_ms):
    """Return coinciding candidates for exactly one UTC close. Conditional checks happen later."""
    return [code for code, slot in _slots(validate(config), close_ms) if slot == close_ms]


def next_ms(config, now_ms):
    """Earliest scheduled UTC wake strictly after now, including lag. Never replay older slots."""
    first = latest_ms(now_ms) + INTERVAL_MS
    wake = min(slot for _, slot in _slots(validate(config), first)) + LAG_MS
    _kst(wake)  # Reject unrepresentable dates at the end of the calendar.
    return wake
