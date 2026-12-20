"""Reconcile the public observer's private JSON Lines against committed observations."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.paper_room_news_health import source_states
from agents.paper_room_observer import FAILURE_CODES, encode

MAX_LINE = 2 * 1024 * 1024


def _unique_object(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("DUPLICATE_LOG_FIELD")
    return obj


def _polls(path):
    with Path(path).open("rb") as stream:
        for _ in range(MAX_BARS * 4):
            line = stream.readline(MAX_LINE+1)
            if not line:
                return
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("INCOMPLETE_OR_OVERSIZED_POLL")
            poll = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object)
            if not isinstance(poll, dict) or not isinstance(poll.get("poll_utc"), str):
                raise ValueError("INVALID_POLL")
            yield poll
        if stream.read(1):
            raise ValueError("TOO_MANY_POLLS")


def reconcile_polls(path, digests):
    """One insertion per database row. Retries refer to the same immutable snapshot."""
    remaining = iter(digests)
    current = previous = last_failure = streak_start = None
    attempts = failed = retries = degraded = 0
    last_code = None
    codes = {}
    states = None
    for poll in _polls(path):
        now = datetime.fromisoformat(poll["poll_utc"])
        if now.tzinfo is None or (previous and now < previous):
            raise ValueError("INVALID_POLL_CLOCK")
        previous = now
        attempts += 1
        if "error" in poll:
            if (set(poll) != {"poll_utc", "error", "orders_enabled", "strategy_approved"}
                    or not isinstance(poll["error"], str) or not poll["error"]
                    or poll["orders_enabled"] is not False or poll["strategy_approved"] is not False):
                raise ValueError("INVALID_FAILURE_RECORD")
            failed += 1
            last_failure = now
            # Earlier observers recorded Python exception class names only.
            last_code = poll["error"] if poll["error"] in FAILURE_CODES else "UNCLASSIFIED"
            codes[last_code] = codes.get(last_code, 0) + 1
            states = streak_start = None
            continue

        row = poll.get("snapshot")
        if (set(poll) != {"poll_utc", "inserted", "snapshot", "news_status"}
                or type(poll.get("inserted")) is not bool or not isinstance(row, dict)):
            raise ValueError("INVALID_SUCCESS_RECORD")
        if poll["inserted"]:
            current = next(remaining, None)
        else:
            retries += 1
        if current is None or sha256(encode(row).encode()).hexdigest() != current:
            raise ValueError("POLL_LEDGER_MISMATCH")
        elapsed = now.timestamp()*1000 - row["bar_open_ms"]
        if not INTERVAL_MS <= elapsed < 2*INTERVAL_MS:
            raise ValueError("POLL_OUTSIDE_BAR")
        if poll["inserted"]:
            if poll["poll_utc"] != row["observed_at_utc"] or poll["news_status"] != row["news"]["sources"]:
                raise ValueError("POLL_OBSERVATION_MISMATCH")
            if row["backfilled_bars"] or streak_start is None:
                streak_start = now
        states = source_states(poll["news_status"])
        degraded += int(any(value != "OK" for value in states.values()))

    if current is None or next(remaining, None) is not None:
        raise ValueError("INCOMPLETE_POLL_LEDGER")
    seconds = int((previous-streak_start).total_seconds()) if streak_start else 0
    return {
        "attempts": attempts, "failures": failed, "duplicates": retries,
        "last_poll_utc": previous.astimezone(timezone.utc).isoformat(),
        "last_failure_utc": last_failure.astimezone(timezone.utc).isoformat() if last_failure else None,
        "last_failure_code": last_code, "failures_by_code": codes,
        "market_status": "FAILED" if states is None else "OK",
        "latest_news_status": states, "degraded_news_polls": degraded,
        "uninterrupted_seconds": seconds, "uninterrupted_day": seconds >= 86400,
    }
