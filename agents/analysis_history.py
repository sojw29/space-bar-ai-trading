"""Read an existing desktop BTC five-minute export for offline analysis."""
from collections import deque
import csv
import re

from agents.historical_ohlcv_quality_v244 import MAX_BARS, validate_candles
from agents.history_integrity_gate_v206 import MAX_ROWS
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_observer import file_identity


_FIELDS = ("timestamp", "open", "high", "low", "close", "volume")


def read_desktop_history(source, *, now):
    """Check the entire seconds file, keeping the newest bounded research window."""
    # The collector names several symbols and timeframes in the same directory.
    # Reject known mismatches. A filename alone cannot verify the instrument.
    match = re.fullmatch(r"([A-Z0-9]+)_(\d+)m\.csv", source.name, re.I)
    if match and (match[1].upper() not in ("BTC", "BTCUSDT") or match[2] != "5"):
        raise ValueError("EXPECTED_BTC_5M")
    identity = file_identity(source)
    if identity[2] > 200_000_000:
        raise ValueError("INVALID_HISTORY_FILE")
    window = deque(maxlen=MAX_BARS)
    batch = []
    total = 0
    with source.open(encoding="utf-8", newline="") as handle:
        rows = csv.reader(handle, strict=True)
        if tuple(next(rows, ())) != _FIELDS:
            raise ValueError("INVALID_DESKTOP_CSV_SCHEMA")
        for total, row in enumerate(rows, 1):
            if total > MAX_ROWS:
                raise ValueError("HISTORY_ROW_LIMIT")
            if len(row) != len(_FIELDS):
                raise ValueError("INVALID_CSV_ROW")
            if not re.fullmatch("[1-9][0-9]{9}", row[0]):
                raise ValueError("EXPECTED_EPOCH_SECONDS")
            candle = dict(timestamp_ms=int(row[0]) * 1000)
            candle.update((key, float(value)) for key, value in zip(_FIELDS[1:], row[1:]))
            window.append(candle)
            batch.append(candle)
            if len(batch) == MAX_BARS:
                validate_candles(batch, now=now, min_bars=1)
                # Retain one boundary bar so a gap between batches is visible.
                batch = batch[-1:]
    if file_identity(source) != identity:
        raise ValueError("DESKTOP_HISTORY_CHANGED")
    if total < TRAIN_BARS:
        raise ValueError("INVALID_HISTORY_LENGTH")
    validate_candles(batch, now=now, min_bars=1)
    return list(window), total
