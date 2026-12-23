"""Scheduling and elapsed times within five-minute paper recording windows."""
from datetime import datetime, timedelta, timezone

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_EPOCH = datetime(1970,1,1,tzinfo=timezone.utc)
_INTERVAL = timedelta(milliseconds=INTERVAL_MS)


def slot_ms(when):
    """UTC opening timestamp of the slot containing this aware datetime."""
    if when.tzinfo is None:
        raise ValueError("NAIVE_SLOT_TIME")
    return ((when-_EPOCH)//_INTERVAL)*INTERVAL_MS


class MissedPollSlot(RuntimeError):
    """The scheduled slot ended before the market request."""


class PollClock:
    """Keep preflight checks and the observer cutoff in the admitted slot."""

    def __init__(self, read, admitted):
        self.read = read
        self.slot = slot_ms(admitted)
        self.last = admitted.astimezone(timezone.utc)

    def __call__(self):
        try:
            now = self.read()
        except (ValueError, OSError) as error:
            # Keep local clock failures out of the transport retry handler.
            raise RuntimeError("POLL_CLOCK_UNAVAILABLE") from error
        if now.tzinfo is None or now.astimezone(timezone.utc) < self.last:
            raise RuntimeError("CLOCK_ROLLBACK")
        if slot_ms(now) != self.slot:
            raise MissedPollSlot("MISSED_POLL_SLOT")
        self.last = now.astimezone(timezone.utc)
        return now


def cooldown_deadline(cooldown, now):
    """Return the retry time or suspend waits beyond the observation day."""
    stamp, delay = cooldown
    if delay - (now-stamp).total_seconds() > 86400:
        return None
    return stamp + timedelta(seconds=delay)


def wait_for_slot(previous, offset_seconds, clock, sleep, *, not_before=None, cooldown=None):
    """Wait for the earliest still available slot after the last attempt."""
    earliest = slot_ms(previous)+INTERVAL_MS
    now = clock()
    if now.tzinfo is None or now < previous or (not_before is not None and now < not_before):
        raise RuntimeError("CLOCK_ROLLBACK")
    retry_at = None
    if cooldown:
        stamp, _ = cooldown
        # A failed slot may still need its supervision check. Only a later
        # slot can initiate another market read. Never hold a writer lock
        # on an unbounded server delay beyond a full observation day.
        if max(earliest,slot_ms(now)) > slot_ms(stamp):
            retry_at = cooldown_deadline(cooldown,now)
            if retry_at is None:
                raise RuntimeError("POLL_RETRY_DEFERRED")
            earliest = max(earliest,slot_ms(retry_at))
    # A suspended process can wake in a later slot before its target offset.
    # Allow one realignment, never a burst of reads for elapsed slots.
    for attempt in range(3):
        target = max(earliest,slot_ms(now))
        due = _EPOCH+timedelta(milliseconds=target,seconds=offset_seconds)
        if retry_at:
            due = max(due,retry_at)
        if now >= due:
            return now
        if attempt == 2:
            raise RuntimeError("UNSTABLE_SLOT_CLOCK")
        sleep((due-now).total_seconds())
        now = clock()
        if now.tzinfo is None or now < due:
            raise RuntimeError("CLOCK_ROLLBACK")


class WindowTiming:
    """Accumulate two consecutive stages from verified records in signal order."""

    def __init__(self, first_stage, second_stage):
        self.first_stage = first_stage
        self.second_stage = second_stage
        self.elapsed = []
        self.latest = self.tightest = None

    def add(self, signal_ms, middle, end):
        close = datetime.fromtimestamp((signal_ms + INTERVAL_MS)//1000, timezone.utc)
        if not close <= middle <= end < close + timedelta(milliseconds=INTERVAL_MS):
            raise ValueError("INVALID_WINDOW_TIMING")
        unit = timedelta(microseconds=1)
        elapsed = (end-close)//unit
        self.elapsed.append(elapsed)
        self.latest = {"signal_ms":signal_ms, self.first_stage:(middle-close)//unit,
                       self.second_stage:(end-middle)//unit, "elapsed_us":elapsed,
                       "remaining_us":INTERVAL_MS*1000-elapsed}
        if self.tightest is None or elapsed > self.tightest["elapsed_us"]:
            self.tightest = self.latest

    def report(self):
        if not self.elapsed:
            return None
        n = len(self.elapsed)
        # Nearest rank, without interpolating a time that never occurred.
        return {"samples":n, "p95_elapsed_us":sorted(self.elapsed)[(95*n-1)//100],
                "latest":self.latest, "tightest":self.tightest}
