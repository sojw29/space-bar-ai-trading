"""Compare independently audited BTC perpetual closes. Never substitute a price."""
from datetime import datetime
from math import isfinite
import sqlite3

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK
from agents.paper_room_audit import audit, watch_inputs

DAY = 86_400_000


def _observations(report):
    bars, steps, receipts = report["_evidence"]
    return {bars[i]["timestamp_ms"]:(bars[i]["close"],steps[i-LOOKBACK+1]["meeting"]["verdict"])
            for i in receipts}


def _paired(primary, other, now):
    source = other["source"]
    if source == primary["source"]:
        raise ValueError("SAME_MARKET_SOURCE")
    if now < datetime.fromisoformat(other["poll_health"]["last_poll_utc"]).timestamp():
        raise ValueError("REFERENCE_CLOCK_ROLLBACK")
    if other["poll_health"]["market_status"] != "OK":
        return {"status":"REFERENCE_FAILED","source":source}
    main, ref = _observations(primary), _observations(other)
    latest = max(main)
    if latest != max(ref):
        return {"status":"DIFFERENT_BARS","source":source,"reference_ms":max(ref)}
    # The overlapping part of the last 24h, after both first direct reads.
    start = max(min(main), min(ref), latest-DAY+INTERVAL_MS)
    slots = (latest-start)//INTERVAL_MS+1
    matched = disagreements = 0
    maximum = 0.
    for stamp in range(start,latest+1,INTERVAL_MS):
        if stamp not in main or stamp not in ref:
            continue
        price, verdict = main[stamp]
        reference, peer = ref[stamp]
        difference = 10_000 * (price/reference - 1)
        if not isfinite(difference):
            raise ValueError("INVALID_CLOSE_COMPARISON")
        maximum = max(maximum,abs(difference))
        disagreements += int(verdict != peer)
        matched += 1
    # Both latest direct timestamps matched, so the final iteration is current.
    return {"status":"PAIRED", "source":source, "bar_open_ms":latest,
            "reference_close":reference, "difference_bps":difference,
            "primary_verdict":verdict, "reference_verdict":peer,
            "window_start_ms":start, "paired_bars":matched, "excluded_bars":slots-matched,
            "max_absolute_bps":maximum, "different_verdicts":disagreements}


def cross_check(primary, reference, now, prefix):
    """An optional second book must not break the independent primary audit."""
    try:
        book, log = reference
        with watch_inputs(book,log) as ensure_current:
            other = audit(book,poll_log=log,with_evidence=True,prefix=prefix)
            if prefix is not None:
                prefix.checkpoint()
            result = _paired(primary,other,now)
            ensure_current()
    except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
            ArithmeticError, AttributeError, OSError, RecursionError):
        result = {"status":"UNVERIFIED"}
    return {**result, "used_for_decisions":False, "orders_enabled":False}
