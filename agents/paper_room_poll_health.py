"""Reconcile the public observer's private JSON Lines against committed observations."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.paper_room_news_health import source_states
from agents.paper_room_http import poll_wait
from agents.paper_room_observer import FAILURE_CODES, encode
from agents.paper_room_outbox import MAX_LINE
from agents.paper_room_timing import slot_ms


COVERAGE_SECONDS = 24 * 60 * 60


def _unique_object(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("DUPLICATE_LOG_FIELD")
    return obj


def _polls(path, prefix):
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
            if prefix is not None:
                prefix.append("polls", line)
            yield poll
        if stream.read(1):
            raise ValueError("TOO_MANY_POLLS")


def _utc(stamp):
    return stamp.astimezone(timezone.utc).isoformat() if stamp else None


def _coverage(start, bars, seconds, interruption):
    return {"start_utc":_utc(start), "bars":bars, "elapsed_seconds":seconds,
            "last_interruption":interruption}


class _FailureRuns:
    """Group adjacent failed reads until the next reconciled success."""

    def __init__(self):
        self.start = self.latest = None
        self.same = self.later = 0

    def failure(self, now, code, poll):
        if self.start is None:
            self.start = now
            self.latest = {"first_failure_utc":_utc(now), "first_code":code, "failures":0,
                           "recovery":"PENDING", "next_success_utc":None,
                           "elapsed_ms":None, "inserted":None}
        self.latest["failures"] += 1
        self.latest["last_code"] = code
        self.latest.pop("retry_after_seconds",None)
        if "retry_after_seconds" in poll:
            self.latest["retry_after_seconds"] = poll["retry_after_seconds"]

    def success(self, now, inserted):
        if self.start is None:
            return
        # Compare UTC slots, not the length of the gap. Even a one-second
        # interval can cross a candle boundary.
        epoch = datetime(1970,1,1,tzinfo=timezone.utc)
        interval = timedelta(milliseconds=INTERVAL_MS)
        same = (self.start-epoch)//interval == (now-epoch)//interval
        self.same += int(same)
        self.later += int(not same)
        self.latest.update(recovery="SAME_SLOT" if same else "LATER_SLOT",
                           next_success_utc=_utc(now), inserted=inserted,
                           elapsed_ms=(now-self.start)//timedelta(milliseconds=1))
        self.start = None

    def report(self):
        return {"total":self.same+self.later+int(self.start is not None),
                "same_slot":self.same, "later_slot":self.later, "latest":self.latest}


def reconcile_polls(path, digests, *, prefix=None, timeline=None, gap_slots=None):
    """One insertion per database row. Retries refer to the same immutable snapshot."""
    remaining = iter(digests)
    current = previous = last_failure = streak_start = None
    attempts = failed = retries = degraded = 0
    news_start = None
    market_break = news_break = None
    streak_bars = news_bars = 0
    last_code = None
    explicit_wait = 0
    codes = {}
    runs = _FailureRuns()
    states = None
    for poll in _polls(path, prefix):
        now = datetime.fromisoformat(poll["poll_utc"])
        if now.tzinfo is None or (previous and now < previous):
            raise ValueError("INVALID_POLL_CLOCK")
        if explicit_wait and (now-previous).total_seconds() < explicit_wait:
            raise ValueError("POLL_BEFORE_RETRY_DEADLINE")
        explicit_wait = 0
        previous = now
        attempts += 1
        if timeline is not None:
            timeline.append((now, "error" not in poll))
        if "error" in poll:
            if (set(poll)-{"retry_after_seconds"} != {"poll_utc", "error", "orders_enabled", "strategy_approved"}
                    or not isinstance(poll["error"], str) or not poll["error"]
                    or poll["orders_enabled"] is not False or poll["strategy_approved"] is not False):
                raise ValueError("INVALID_FAILURE_RECORD")
            failed += 1
            last_failure = now
            # Earlier observers recorded Python exception class names only.
            last_code = poll["error"] if poll["error"] in FAILURE_CODES else "UNCLASSIFIED"
            if "retry_after_seconds" in poll:
                explicit_wait = poll_wait(last_code,poll)
            # The caller preselects only missing receipts. Retries in a direct
            # slot, including the eventual recovery slot, belong to neither gap.
            if gap_slots and (gap := gap_slots.get(slot_ms(now))) is not None:
                gap["failures"] += 1
                gap.update(last_failure_utc=_utc(now), last_code=last_code)
            codes[last_code] = codes.get(last_code, 0) + 1
            runs.failure(now,last_code,poll)
            states = streak_start = news_start = None
            streak_bars = news_bars = 0
            market_break = news_break = {"poll_utc":_utc(now),"reason":"MARKET_FAILURE"}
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
            if row["backfilled_bars"]:
                market_break = news_break = {"poll_utc":_utc(now),"reason":"BACKFILL"}
            if row["backfilled_bars"] or streak_start is None:
                streak_start = now
                streak_bars = news_bars = 0
                news_start = None
            streak_bars += 1
        states = source_states(poll["news_status"])
        runs.success(now,poll["inserted"])
        # A retry may invalidate coverage, but only a new verified snapshot
        # carrying articles can begin or extend a run of covered bars.
        if "OK" not in states.values():
            news_start, news_bars = None, 0
            news_break = {"poll_utc":_utc(now),"reason":"NO_USABLE_FEED"}
        elif poll["inserted"]:
            if news_start is None:
                news_start = now
            news_bars += 1
        degraded += int(any(value != "OK" for value in states.values()))

    if current is None or next(remaining, None) is not None:
        raise ValueError("INCOMPLETE_POLL_LEDGER")
    seconds = int((previous-streak_start).total_seconds()) if streak_start else 0
    news_seconds = int((previous-news_start).total_seconds()) if news_start else 0
    day_bars = COVERAGE_SECONDS * 1000 // INTERVAL_MS + 1
    return {
        "coverage_runs":{"as_of_utc":_utc(previous),"required_bars":day_bars,
                         "market":_coverage(streak_start,streak_bars,seconds,market_break),
                         "news":_coverage(news_start,news_bars,news_seconds,news_break)},
        "uninterrupted_bars": streak_bars,
        "news_covered_bars": news_bars, "news_covered_seconds": news_seconds,
        "news_covered_day": news_seconds >= COVERAGE_SECONDS and news_bars >= day_bars,
        "attempts": attempts, "failures": failed, "duplicates": retries,
        "last_poll_utc": _utc(previous),
        "last_failure_utc": _utc(last_failure),
        "last_failure_code": last_code, "failures_by_code": codes,
        "failure_runs":runs.report(),
        "market_status": "FAILED" if states is None else "OK",
        "latest_news_status": states, "degraded_news_polls": degraded,
        "uninterrupted_seconds": seconds, "uninterrupted_day": seconds >= COVERAGE_SECONDS and streak_bars >= day_bars,
    }
