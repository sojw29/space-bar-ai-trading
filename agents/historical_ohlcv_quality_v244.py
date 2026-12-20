"""V244 validate offline historical OHLCV before backtesting. No network or orders."""
import argparse
import csv
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from itertools import islice

INTERVAL_MS = 5 * 60 * 1000
MIN_BARS = 300
MAX_BARS = 10000

def validate_candles(rows, *, now=None, min_bars=MIN_BARS):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("NAIVE_NOW")
    now = now.astimezone(timezone.utc)
    if type(min_bars) is not int or not 1 <= min_bars <= MAX_BARS:
        raise ValueError("INVALID_MIN_BARS")
    if not isinstance(rows, list) or not min_bars <= len(rows) <= MAX_BARS:
        raise ValueError("INVALID_HISTORY_LENGTH")
    normalized = []
    previous = None
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"timestamp_ms", "open", "high", "low", "close", "volume"}:
            raise ValueError("INVALID_CANDLE_SCHEMA")
        ts = row["timestamp_ms"]
        if type(ts) is not int or ts <= 0 or ts % INTERVAL_MS != 0:
            raise ValueError("INVALID_TIMESTAMP")
        if previous is not None and ts - previous != INTERVAL_MS:
            raise ValueError("NONCONTIGUOUS_OR_DUPLICATE_CANDLES")
        if ts + INTERVAL_MS > int(now.timestamp() * 1000):
            raise ValueError("UNFINISHED_CANDLE")
        prices = []
        for key in ("open", "high", "low", "close", "volume"):
            value = row[key]
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("NONFINITE_CANDLE")
            if value < 0 if key == "volume" else value <= 0:
                raise ValueError("INVALID_CANDLE_VALUE")
            prices.append(float(value))
        o, h, l, c, v = prices
        if h < max(o, c, l) or l > min(o, c, h):
            raise ValueError("INVALID_OHLC_ORDER")
        normalized.append((ts, o, h, l, c, v))
        previous = ts
    return {"version": "V244.0", "type": "OFFLINE_OHLCV_QUALITY_REPORT",
            "interval_minutes": 5, "bars": len(normalized),
            "first_timestamp_ms": normalized[0][0], "last_timestamp_ms": normalized[-1][0],
            "research_only": True, "orders_enabled": False,
            "backtest_performed": False, "quality_gate": "PASS",
            "warning": "Contiguous candles alone do not establish exchange authenticity or historical survivorship."}

def read_history(source):
    """Read the bounded V244 CSV once. Call validate_candles before consuming it."""
    with source.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, strict=True)
        fields = {"timestamp_ms", "open", "high", "low", "close", "volume"}
        if (reader.fieldnames is None or len(reader.fieldnames) != len(fields)
                or set(reader.fieldnames) != fields):
            raise ValueError("INVALID_CSV_SCHEMA")
        # Read one extra record to detect overflow without consuming the tail.
        rows = list(islice(reader, MAX_BARS + 1))
        if len(rows) > MAX_BARS:
            raise ValueError("INVALID_HISTORY_LENGTH")
        if any(None in row or any(value is None for value in row.values()) for row in rows):
            raise ValueError("INVALID_CSV_ROW")
    # CSV conversion is explicit; invalid values fail closed.
    return [{"timestamp_ms": int(row["timestamp_ms"]),
             **{key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}}
            for row in rows]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_path")
    parser.add_argument("destination")
    args = parser.parse_args()
    source = Path(args.csv_path)
    target = Path(args.destination)
    # Reject aliases (including symlinks and hardlinks) BEFORE error cleanup.
    # Otherwise a bad CSV could delete the source instead of stale output.
    if source.resolve() == target.resolve() or (
        source.exists() and target.exists() and os.path.samefile(source, target)
    ):
        raise ValueError("INPUT_OUTPUT_PATH_COLLISION")
    temporary = None
    try:
        converted = read_history(source)
        result = validate_candles(converted)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Atomic replacement avoids partial reports and never follows a target symlink.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent,
            prefix=f".{target.name}.", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            json.dump(result, handle, ensure_ascii=False, indent=2)
        os.replace(temporary, target)
        temporary = None
    except (ValueError, TypeError, KeyError, OSError, OverflowError, csv.Error):
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        # Do not attempt to unlink a directory on a failed write.
        if target.is_file() or target.is_symlink():
            target.unlink(missing_ok=True)
        raise

if __name__ == "__main__":
    main()
