"""Capacity of an audited paper observer at the next eligible public poll."""
from datetime import datetime

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.paper_room_timing import slot_ms


def recovery_capacity(report, now, *, limit=MAX_BARS, supervision_rows=None):
    """Count ledger and log rows only. This cannot guarantee provider overlap."""
    health = report["poll_health"]
    # Every audited observation was issued in the UTC slot of its candle
    # close. A failed attempt consumes a slot without advancing that close.
    close = slot_ms(datetime.fromisoformat(report["latest_utc"]))
    last = slot_ms(datetime.fromisoformat(health["last_poll_utc"]))
    target = max(last+INTERVAL_MS, slot_ms(now))
    backfill = (target-close)//INTERVAL_MS - 1
    bars = limit-report["bars"]
    attempts = 4*limit-health["attempts"]
    receipts = None if supervision_rows is None else 4*limit-supervision_rows
    if min(bars,attempts,backfill,receipts or 0)<0:
        raise ValueError("SESSION_CAPACITY_REACHED")
    available = max(0,bars-backfill)
    return {"next_poll_slot_ms":target, "backfill_bars":backfill, "remaining_bars":bars,
            "remaining_attempts":attempts, "remaining_supervision_rows":receipts,
            "poll_slots":min(available,attempts), "retry_slots":min(available,attempts//2)}
