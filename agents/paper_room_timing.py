"""Elapsed times within a closed candle's five-minute paper recording window."""
from datetime import datetime, timedelta, timezone

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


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
