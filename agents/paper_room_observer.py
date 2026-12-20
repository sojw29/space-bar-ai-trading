"""Explicitly opt-in public observation and local recovery of a shadow paper book."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import sqlite3
import time
from urllib.error import HTTPError, URLError

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS, validate_candles
from agents.ohlcv_indicators_v225 import PROVIDERS, completed_bars
from agents.paper_room import LOOKBACK, POLICY, replay
from agents.paper_room_news import collect_news, fetch_rss


def utc_now():
    return datetime.now(timezone.utc)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _append(db, source, bars, news, observed):
    """Commit the immutable input, simulated result and observation as one unit."""
    db.execute("BEGIN IMMEDIATE")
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
    result = replay(history)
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
    db.executemany("INSERT INTO bars VALUES (?,?)", additions)
    payload = encode(snapshot)
    db.execute("INSERT INTO observations VALUES (?,?,?)",
               (latest, payload, sha256(payload.encode()).hexdigest()))
    return snapshot, True


def observe(path, *, provider, market_fetch=None, news_fetch=fetch_rss, clock=utc_now):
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
    bars = completed_bars("BTCUSDT", market_fetch, provider=provider, now=cutoff, strict=True)
    validate_candles(bars, now=cutoff, min_bars=LOOKBACK)
    news = collect_news(fetch=news_fetch, clock=checked_time)
    observed = checked_time()
    latest_close = bars[-1]["timestamp_ms"] + INTERVAL_MS
    if not 0 <= int(observed.timestamp()*1000) - latest_close < INTERVAL_MS:
        raise ValueError("STALE_MARKET")
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        snapshot, inserted = _append(db, PROVIDERS[provider], bars, news, observed)
        return {"inserted": inserted, "snapshot": snapshot,
                "poll_utc": observed.isoformat(), "news_status": news["sources"]}


RETRY_DELAY = 10
TRANSIENT = {"STALE_MARKET", "STALE_OR_INSUFFICIENT_CANDLES", "OHLCV_SOURCE_UNAVAILABLE",
             "NETWORK_TIMEOUT", "CONNECTION_FAILED", "TEMPORARY_HTTP_FAILURE"}
FAILURE_CODES = TRANSIENT | {
    "HTTP_REFUSED", "NETWORK_ERROR", "DATA_INVALID", "CLOCK_MOVED_BACKWARD",
    "INVALID_MARKET_IDENTITY", "MISSING_MARKET_METADATA", "INVALID_MARKET_CLOCK",
    "MARKET_MOVED_BACKWARD", "REVISED_CLOSED_CANDLE", "NO_RECOVERY_OVERLAP",
    "NON_CONTIGUOUS_CANDLES", "DUPLICATE_CANDLE", "HISTORY_MISMATCH",
    "SESSION_CONFIGURATION_CHANGED", "SESSION_CAPACITY_REACHED", "OBSERVATION_MISMATCH",
}


def failure_code(exc):
    """Return only known diagnostic codes, never raw messages, URLs or payloads."""
    if isinstance(exc, HTTPError):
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
    for index in range(polls):
        if index:
            now = clock().timestamp()
            sleep(300 - now % 300 + 15)
        start = clock().timestamp()
        for attempt in range(2 if retry_once else 1):
            try:
                poll = collect(path, provider=provider, clock=clock)
            except (OSError, HTTPException, ValueError) as exc:
                code = failure_code(exc)
                failed_at = clock()
                yield {"error": code, "poll_utc": failed_at.isoformat(),
                       "orders_enabled": False, "strategy_approved": False}
                if attempt or not retry_once or code not in TRANSIENT:
                    break
                # The consumer may pause while persisting the failure. Never
                # initiate the retry in a new bar or after a clock regression.
                before = clock().timestamp()
                boundary = (start // 300 + 1) * 300
                if not start <= failed_at.timestamp() <= before < boundary - RETRY_DELAY:
                    break
                sleep(RETRY_DELAY)
                if not before + RETRY_DELAY <= clock().timestamp() < boundary:
                    break
            else:
                yield poll
                break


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
    for item in monitor(args.database, provider=args.provider, polls=args.polls, retry_once=args.retry_once):
        print(encode(item), flush=True)
        failed |= "error" in item
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
