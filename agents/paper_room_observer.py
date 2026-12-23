"""Explicitly opt-in public observation and local recovery of a shadow paper book."""
import argparse
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
import json
from math import inf
import os
import stat
from pathlib import Path
import sqlite3
import time
from urllib.error import HTTPError, URLError

from agents import ohlcv_indicators_v225
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS, validate_candles
from agents.ohlcv_indicators_v225 import PROVIDERS, completed_bars
from agents.paper_room import LOOKBACK, POLICY, replay
from agents.paper_room_checks import verify_risk
from agents.paper_room_http import http_wait, poll_wait
from agents.paper_room_news import collect_news, fetch_rss
from agents.paper_room_outbox import pending
from agents.paper_room_timing import MissedPollSlot, PollClock, slot_ms, wait_for_slot


def utc_now():
    return datetime.now(timezone.utc)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _append(db, source, bars, news, observed, market_time_ms):
    """Commit the immutable input, simulated result and observation as one unit."""
    db.execute("BEGIN IMMEDIATE")
    if pending(db):
        raise RuntimeError("PENDING_POLL_REQUIRES_RESUME")
    db.execute("CREATE TABLE IF NOT EXISTS room_config (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS bars (stamp INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS observations "
               "(stamp INTEGER PRIMARY KEY, value TEXT NOT NULL, digest TEXT NOT NULL)")
    config = encode({"source": source, "symbol": "BTCUSDT", "policy": POLICY, "version": 1})
    db.execute("INSERT OR IGNORE INTO room_config VALUES (1, ?)", (config,))
    if db.execute("SELECT value FROM room_config WHERE id=1").fetchone()[0] != config:
        raise ValueError("SESSION_CONFIGURATION_CHANGED")
    stored = db.execute("SELECT stamp, value FROM bars ORDER BY stamp LIMIT ?", (MAX_BARS+1,)).fetchall()
    prior = dict(stored)
    latest = bars[-1]["timestamp_ms"]
    if not stored and db.execute("SELECT 1 FROM observations LIMIT 1").fetchone():
        raise ValueError("MISSING_HISTORY")
    if stored:
        last = stored[-1][0]
        if latest < last:
            raise ValueError("MARKET_MOVED_BACKWARD")
        if bars[0]["timestamp_ms"] > last:
            raise ValueError("NO_RECOVERY_OVERLAP")
        for bar in bars:
            stamp = bar["timestamp_ms"]
            if stamp in prior and prior[stamp] != encode(bar):
                raise ValueError("REVISED_CLOSED_CANDLE")
        new = [row for row in bars if row["timestamp_ms"] > last]
        existing = db.execute("SELECT value, digest FROM observations WHERE stamp=?", (last,)).fetchone()
        if not existing:
            raise ValueError("MISSING_OBSERVATION")
        if sha256(existing[0].encode()).hexdigest() != existing[1]:
            raise ValueError("OBSERVATION_MISMATCH")
        previous = json.loads(existing[0])
        if (previous.get("history_bars") != len(stored) or
                previous.get("bar_open_ms") != last or
                previous.get("history_sha256") != sha256(encode(stored).encode()).hexdigest()):
            raise ValueError("HISTORY_MISMATCH")
        if datetime.fromisoformat(previous["observed_at_utc"]) > observed:
            raise ValueError("CLOCK_MOVED_BACKWARD")
        if not new:
            return previous, False
    else:
        # Seed indicators without pretending to have observed earlier decisions.
        new = bars[-LOOKBACK:]
    history = [json.loads(value) for _,value in stored] + new
    if len(history) > MAX_BARS:
        raise ValueError("SESSION_CAPACITY_REACHED")
    if any(row["timestamp_ms"] != stamp for row,(stamp,_) in zip(history,stored)):
        raise ValueError("STORED_TIMESTAMP_MISMATCH")
    result = replay(history,trace=True)
    # Reject an inconsistent vote or settlement before committing any
    # additions, including recovered candles that affect the latest book.
    verify_risk(result["timeline"],history,summaries=result["summaries"])
    additions = [(bar["timestamp_ms"],encode(bar)) for bar in new]
    snapshot = {
        "version": "PAPER_OBSERVER_1", "source": source, "symbol": "BTCUSDT",
        "bar_open_ms": latest, "observed_at_utc": observed.isoformat(),
        "backfilled_bars": len(new)-1 if stored else 0,
        "history_sha256": sha256(encode(stored + additions).encode()).hexdigest(),
        "history_bars": len(history), "news": news, "latest": result["latest"],
        "summary": result["summary"], "mode": "SHADOW_REPLAY",
        "orders_enabled": False, "live_trading_approved": False, "paper_only": True,
        "strategy_approved": False, "model_inference_performed": False,
    }
    if market_time_ms is not None:
        snapshot["market_time_ms"] = market_time_ms
    db.executemany("INSERT INTO bars VALUES (?,?)", additions)
    payload = encode(snapshot)
    db.execute("INSERT INTO observations VALUES (?,?,?)",
               (latest, payload, sha256(payload.encode()).hexdigest()))
    return snapshot, True


_STATUS_ERRORS = {
    "bybit": {10006:"MARKET_RATE_LIMITED", 10000:"MARKET_TIMEOUT", 10016:"MARKET_SERVER_ERROR"},
    "okx": {"50011":"MARKET_RATE_LIMITED", "50004":"MARKET_TIMEOUT",
            "50013":"MARKET_SERVER_ERROR", "50001":"MARKET_SERVER_ERROR"},
}


def _market_response(symbol, provider, fetch):
    """Classify only the public candle response status, before V225 normalizes it."""
    try:
        data = ohlcv_indicators_v225.fetch_public(symbol,provider) if fetch is None else fetch(symbol)
    except (json.JSONDecodeError,UnicodeDecodeError,RecursionError):
        raise ValueError("MARKET_INVALID_JSON") from None
    return check_market_status(data, provider)


def check_market_status(data, provider):
    """Share the same strictly typed venue status codes with the chart reader."""
    if not isinstance(data,dict):
        raise ValueError("MARKET_STATUS_INVALID")
    if provider == "bybit":
        code = data.get("retCode")
        if type(code) is not int:
            raise ValueError("MARKET_STATUS_INVALID")
        if code == 0:
            return data
    else:
        code = data.get("code")
        if not isinstance(code,str) or not code.isascii() or not code.isdigit():
            raise ValueError("MARKET_STATUS_INVALID")
        if code == "0":
            return data
    # Unknown failures may be refusals. Do not persist the supplied value,
    # interpret a provider message, or schedule an automatic second request.
    raise ValueError(_STATUS_ERRORS[provider].get(code,"MARKET_REJECTED"))


def observe(path, *, provider, market_fetch=None, news_fetch=fetch_rss, clock=utc_now, stage_poll=None,
            history_prefix=None):
    """One poll. No implicit venue switching. No open candle enters the paper book."""
    before = None

    def checked_time():
        nonlocal before
        current = clock()
        if current.tzinfo is None or (before and current < before):
            raise ValueError("CLOCK_MOVED_BACKWARD")
        before = current.astimezone(timezone.utc)
        return before

    cutoff = checked_time()
    # Once dispatched, a late response is an actual failed attempt. The
    # market and news deadline checks below must see the unwrapped clock.
    if isinstance(clock,PollClock):
        clock = clock.read
    try:
        raw = _market_response("BTCUSDT",provider,market_fetch)
        bars = completed_bars("BTCUSDT",lambda _:raw,
                              provider=provider,now=cutoff,strict=True)
    except OverflowError:
        # A JSON integer can exceed the range of the candle's float fields.
        raise ValueError("INVALID_OHLCV_VALUE") from None
    validate_candles(bars, now=cutoff, min_bars=LOOKBACK)
    latest_close = bars[-1]["timestamp_ms"] + INTERVAL_MS
    if slot_ms(cutoff) != latest_close:
        raise ValueError("STALE_MARKET")

    def market_window():
        if slot_ms(checked_time()) != latest_close:
            raise ValueError("MARKET_WINDOW_EXPIRED")

    market_window()
    market_time_ms = raw["time"] if provider == "bybit" else None
    if market_time_ms is not None and market_time_ms > before.timestamp()*1000 + 60000:
        raise ValueError("INVALID_MARKET_CLOCK")
    if history_prefix is not None:
        bars = history_prefix(bars,provider,market_window)+bars
        validate_candles(bars,now=cutoff,min_bars=LOOKBACK)
        market_window()

    def news_time():
        current = checked_time()
        if slot_ms(current) != latest_close:
            raise ValueError("NEWS_WINDOW_EXPIRED")
        return current

    news = collect_news(fetch=news_fetch, clock=news_time, before_fetch=news_time)
    observed = news_time()
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        snapshot, inserted = _append(db, PROVIDERS[provider], bars, news, observed, market_time_ms)
        item = {"inserted": inserted, "snapshot": snapshot,
                "poll_utc": observed.isoformat(), "news_status": news["sources"]}
        if stage_poll is not None:
            stage_poll(db,item)
        return item


POLL_OFFSET = 15
RETRY_DELAY = 10
TRANSIENT = {"STALE_MARKET", "STALE_OR_INSUFFICIENT_CANDLES", "MARKET_TIMEOUT", "MARKET_SERVER_ERROR",
             "NETWORK_TIMEOUT", "CONNECTION_FAILED", "TEMPORARY_HTTP_FAILURE"}
FAILURE_CODES = TRANSIENT | {
    "MARKET_RATE_LIMITED", "HTTP_RATE_LIMITED", "MARKET_STATUS_INVALID", "MARKET_INVALID_JSON",
    "MARKET_REJECTED", "OHLCV_SOURCE_UNAVAILABLE",
    "MARKET_WINDOW_EXPIRED", "NEWS_WINDOW_EXPIRED", "OHLCV_RESPONSE_TOO_LARGE",
    "INSUFFICIENT_OHLCV", "INVALID_OKX_CANDLE", "INVALID_CANDLE_TIMESTAMP",
    "INVALID_OHLCV_VALUE", "INVALID_OHLCV_ROW",
    "HTTP_REFUSED", "NETWORK_ERROR", "DATA_INVALID", "CLOCK_MOVED_BACKWARD",
    "INVALID_MARKET_IDENTITY", "MISSING_MARKET_METADATA", "INVALID_MARKET_CLOCK",
    "MARKET_MOVED_BACKWARD", "REVISED_CLOSED_CANDLE", "NO_RECOVERY_OVERLAP", "INVALID_RECOVERY_PAGE",
    "NON_CONTIGUOUS_CANDLES", "DUPLICATE_CANDLE", "HISTORY_MISMATCH",
    "SESSION_CONFIGURATION_CHANGED", "SESSION_CAPACITY_REACHED", "OBSERVATION_MISMATCH",
}


def failure_code(exc):
    """Return only known diagnostic codes, never raw messages, URLs or payloads."""
    if isinstance(exc, HTTPError):
        if exc.code == 429:
            return "HTTP_RATE_LIMITED"
        return "TEMPORARY_HTTP_FAILURE" if exc.code in (408, 500, 502, 503, 504) else "HTTP_REFUSED"
    if isinstance(exc, URLError):
        exc = exc.reason
    if isinstance(exc, TimeoutError):
        return "NETWORK_TIMEOUT"
    if isinstance(exc, ConnectionError):
        return "CONNECTION_FAILED"
    if isinstance(exc, ValueError):
        code = str(exc)
        return code if code in FAILURE_CODES else "DATA_INVALID"
    return "NETWORK_ERROR"


def monitor(path, *, provider, polls, collect=observe, clock=utc_now, sleep=time.sleep,
            retry_once=False):
    """Poll now and then 15 seconds after each UTC five-minute boundary."""
    if type(polls) is not int or not 1 <= polls <= 289:
        raise ValueError("INVALID_POLL_COUNT")
    previous = cooldown = None
    for _ in range(polls):
        started = clock() if previous is None else wait_for_slot(
            previous,POLL_OFFSET,clock,sleep,cooldown=cooldown)
        cooldown = None
        admitted = started
        for attempt in range(2 if retry_once else 1):
            dispatch = PollClock(clock, admitted)
            try:
                poll = collect(path, provider=provider, clock=dispatch)
            except MissedPollSlot:
                if attempt:
                    # The original failure already occupies this slot.
                    # The next scheduled poll still owns its reservation.
                    break
                raise
            except (OSError, HTTPException, ValueError) as exc:
                code = failure_code(exc)
                failed_at = previous = clock()
                failure = {"error": code, "poll_utc": failed_at.isoformat(),
                           "orders_enabled": False, "strategy_approved": False}
                delay = poll_wait(code, failure)
                if isinstance(exc,HTTPError):
                    hint = http_wait(exc,lambda:failed_at)
                    if hint > delay:
                        delay = hint
                        failure["retry_after_seconds"] = None if hint == inf else hint
                cooldown = (failed_at,delay) if delay else None
                yield failure
                if attempt or not retry_once or code not in TRANSIENT or delay >= INTERVAL_MS//1000:
                    break
                # The consumer may pause while persisting the failure. Never
                # initiate the retry in a new bar or after a clock regression.
                before = clock()
                due = max(before + timedelta(seconds=RETRY_DELAY),failed_at + timedelta(seconds=delay))
                if not started <= failed_at <= before or slot_ms(due) != slot_ms(started):
                    break
                sleep((due-before).total_seconds())
                admitted = clock()
                if admitted < due or slot_ms(admitted) != slot_ms(started):
                    break
            else:
                cooldown = None
                previous = datetime.fromisoformat(poll["poll_utc"])
                yield poll
                break


def file_identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("UNSAFE_SESSION_PATH")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def writer_lock(path,flags):
    # flock is advisory. A legacy stdout collector must be stopped separately.
    import fcntl
    expected = file_identity(path)
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if expected[:2] != (info.st_dev,info.st_ino):
            raise ValueError("SESSION_FILE_CHANGED")
        try:
            fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("SESSION_WRITER_BUSY") from exc
        yield fd
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description="Public BTCUSDT observer with local simulated accounting")
    parser.add_argument("database", type=Path)
    parser.add_argument("--provider", choices=PROVIDERS, required=True)
    parser.add_argument("--public", action="store_true", required=True, help="Read public prices and RSS")
    parser.add_argument("--polls", type=int, default=1, help="1 to 289 public polls at five-minute intervals")
    parser.add_argument("--retry-once", action="store_true",
                        help="Log transient failures and retry once within the same five-minute bar")
    args = parser.parse_args()
    failed = False
    with ExitStack() as locks:
        locked = False

        def lock_existing_book():
            nonlocal locked
            if os.name == "posix" and not locked and args.database.exists():
                locks.enter_context(writer_lock(args.database,os.O_RDONLY))
                locked = True

        lock_existing_book()
        for item in monitor(args.database, provider=args.provider, polls=args.polls,
                            retry_once=args.retry_once):
            # A new database is first created by a successful collection.
            lock_existing_book()
            print(encode(item), flush=True)
            failed |= "error" in item
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
