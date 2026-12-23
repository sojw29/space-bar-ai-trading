"""Reconcile one local observer database with an offline rebuild. Never writes."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room import LOOKBACK, POLICY, replay
from agents.paper_room_checks import verify_risk
from agents.paper_room_daily import DailyModels, _DailyReview
from agents.paper_room_minutes import checked_review, diagnose_traders
from agents.paper_room_news_health import BitcoinWindows, NewsHistory
from agents.paper_room_observer import encode, file_identity
from agents.paper_room_poll_health import reconcile_polls
from agents.paper_room_outbox import require_complete
from agents.paper_room_review import review_window

CHART_BARS = 48
ANALYSIS_CHART_BARS = 144


def _chart_gap_slots(history, receipts):
    """Associate each recovered close with its first later direct receipt."""
    start = max(LOOKBACK-1, len(history)-ANALYSIS_CHART_BARS)
    slots = {}
    # The completeness check guarantees the last bar has a direct receipt.
    for i in range(len(history)-1, start-1, -1):
        if i in receipts:
            received = receipts[i][0].isoformat()
        else:
            close = history[i]["timestamp_ms"] + INTERVAL_MS
            slots[close] = dict(close_ms=close, received_utc=received, failures=0,
                                last_failure_utc=None, last_code=None)
    return slots


@contextmanager
def watch_inputs(database, poll_log=None, *, changed="SESSION_INPUT_CHANGED"):
    """Detect replacement, appends and SQLite commits without holding a read lock."""
    book = Path(database)
    paths = [book] if poll_log is None else [book, Path(poll_log)]
    identities = [file_identity(path) for path in paths]
    uri = book.resolve().as_uri()+"?mode=ro"
    # A separate connection outside a transaction observes commits to the WAL
    # even when the database file metadata has not changed.
    with closing(sqlite3.connect(uri,uri=True,timeout=0)) as observer:
        version = observer.execute("PRAGMA data_version").fetchone()

        def ensure_current():
            if (observer.execute("PRAGMA data_version").fetchone() != version
                    or [file_identity(path) for path in paths] != identities):
                raise ValueError(changed)

        yield ensure_current


def audit(path, *, with_monitor=False, advisory=None, poll_log=None, with_evidence=False, prefix=None,
          news_window=None, with_levels=False, with_chart=False):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        require_complete(db,poll_log)
        config = json.loads(db.execute("SELECT value FROM room_config WHERE id=1").fetchone()[0])
        source = config["source"]
        if source not in PROVIDERS.values() or config != {
                "source": source, "symbol":"BTCUSDT", "policy": POLICY, "version": 1}:
            raise ValueError("SESSION_CONFIGURATION_CHANGED")
        stored = db.execute("SELECT stamp, value FROM bars ORDER BY stamp LIMIT ?",(MAX_BARS+1,)).fetchall()
        history = [json.loads(value) for _,value in stored]
        if any(bar["timestamp_ms"] != stamp for bar,(stamp,_) in zip(history,stored)):
            raise ValueError("STORED_TIMESTAMP_MISMATCH")
        rebuilt = replay(history,trace=True)
        digests = []
        observed_steps = set()
        chart_start = max(0,len(history)-CHART_BARS)
        candle_sources = []
        receipts = {}
        headlines = NewsHistory()
        windows = BitcoinWindows() if with_monitor else None
        prior_count = count = backfilled = degraded = 0
        previous_time = None
        # Incrementally reproduce encode(stored[:n]) without quadratic hashing.
        history_hash = sha256(b"[")
        for stamp,payload,digest in db.execute("SELECT stamp,value,digest FROM observations ORDER BY stamp"):
            if sha256(payload.encode()).hexdigest() != digest:
                raise ValueError("OBSERVATION_MISMATCH")
            digests.append(digest)
            if prefix is not None:
                prefix.append("observations", digest.encode("ascii"))
            row = json.loads(payload)
            n = row["history_bars"]
            if (type(n) is not int or n < LOOKBACK or n <= prior_count or n > len(history)
                    or (not count and n != LOOKBACK) or stored[n-1][0] != stamp
                    or row["bar_open_ms"] != stamp or row["source"] != source
                    or row["symbol"] != "BTCUSDT" or row["mode"] != "SHADOW_REPLAY"):
                raise ValueError("INVALID_OBSERVATION")
            for i in range(prior_count,n):
                if i:
                    history_hash.update(b",")
                history_hash.update(encode(stored[i]).encode())
            checkpoint = history_hash.copy()
            checkpoint.update(b"]")
            if row["history_sha256"] != checkpoint.hexdigest():
                raise ValueError("HISTORY_MISMATCH")
            if (row["paper_only"] is not True or row["orders_enabled"] is not False
                    or row["strategy_approved"] is not False or row["live_trading_approved"] is not False
                    or row["model_inference_performed"] is not False
                    or row["news"]["used_for_decisions"] is not False):
                raise ValueError("UNSAFE_OBSERVATION")
            observed = datetime.fromisoformat(row["observed_at_utc"])
            if (observed.tzinfo is None or (previous_time and observed <= previous_time)
                    or not INTERVAL_MS <= observed.timestamp()*1000-stamp < 2*INTERVAL_MS):
                raise ValueError("INVALID_OBSERVATION_TIME")
            close = datetime.fromtimestamp((stamp + INTERVAL_MS)/1000, timezone.utc)
            # Old Bybit receipts did not retain the exchange clock. They
            # remain valid for replay but cannot replace a fresh chart read.
            if "market_time_ms" in row:
                server_ms = row["market_time_ms"]
                if (source != PROVIDERS["bybit"] or type(server_ms) is not int
                        or not stamp + INTERVAL_MS <= server_ms <= observed.timestamp()*1000 + 60000):
                    raise ValueError("INVALID_MARKET_CLOCK")
            headlines.append(row["news"], close, observed)
            if news_window is not None and stored[-1][0]-stamp < 86_400_000:
                news_window[stamp] = headlines.comparison_sample()
            if windows is not None:
                # One receipt can include warm-up history or recover several
                # missing bars. Only its final close was observed directly.
                for i in range(max(prior_count,chart_start),n):
                    kind = "DIRECT" if i == n-1 else "BACKFILLED" if count else "WARMUP"
                    candle_sources.append({"bar_open_ms":stored[i][0], "kind":kind,
                                           "received_utc":observed.isoformat()})
                windows.observe(n-LOOKBACK,observed,headlines.latest)
            missed = n-prior_count-1 if count else 0
            if (type(row["backfilled_bars"]) is not int or row["backfilled_bars"] != missed
                    or encode(row["latest"]) != encode(rebuilt["timeline"][n-LOOKBACK])
                    or encode(row["summary"]) != encode(rebuilt["summaries"][n-LOOKBACK])):
                raise ValueError("REPLAY_DIVERGENCE")
            observed_steps.add(n-LOOKBACK)
            if with_evidence:
                receipts[n-1] = (observed, digest)
            backfilled += missed
            degraded += int(row["news"]["degraded"])
            count += 1
            prior_count,previous_time = n,observed
        if not count or prior_count != len(history):
            raise ValueError("INCOMPLETE_LEDGER")
    elapsed = (stored[-1][0]-stored[LOOKBACK-1][0]) // 1000
    result = {"source":source,"bars":len(stored),"observations":count,"backfilled":backfilled,
            "observation_span_seconds":elapsed,"degraded_news_observations":degraded,
            "news_health": headlines.report(),
            "risk_checks": verify_risk(rebuilt["timeline"],history,summaries=rebuilt["summaries"],
                                       with_levels=with_levels),
            "continuous_market_day":elapsed >= 86400 and backfilled == 0,
            "reconciled":True,"summary":rebuilt["summary"],"latest_utc":previous_time.isoformat(),
            "paper_only":True,"orders_enabled":False,"strategy_approved":False}

    if poll_log is not None:
        timeline = [] if with_evidence else None
        slots = (_chart_gap_slots(history, receipts)
                 if with_evidence and with_chart and source == PROVIDERS["bybit"] else None)
        result["poll_health"] = reconcile_polls(poll_log, digests, prefix=prefix, timeline=timeline,
                                                gap_slots=slots)
        if slots is not None:
            result["_chart_gaps"] = list(reversed(slots.values()))
        if with_evidence:
            result["_poll_timeline"] = timeline
    if with_evidence:
        # Local-only input for the separate forecast journal. Never serialize
        # the full history or trace in the monitor response.
        result["_evidence"] = (history, rebuilt["timeline"], receipts)
    if (with_chart and poll_log is not None and len(history) >= 200
            and (source == PROVIDERS["okx"] or "market_time_ms" in row)):
        # The final immutable observation ends at the ledger tip. Older
        # candles may be warm-up or backfill. Never infer extra receipts.
        result["_chart"] = (source, history[-220:], result["latest_utc"])
    if with_monitor:
        # Use this same read transaction's verified values. Never re-open the
        # database between reconciliation and selecting the displayed decision.
        result["monitor"] = {
            "decision_id": f'{source}-BTCUSDT-{stamp}',
            "latest": rebuilt["latest"], "candles": history[chart_start:],
            "candle_sources": candle_sources,
            "news": {"sources": row["news"]["sources"],
                     "articles": headlines.latest[:5],
                     "btc_windows":windows.report(history[LOOKBACK-1:],observed_steps)},
            "executions": rebuilt["executions"][-8:][::-1],
            "model_inference_performed": False,
        }
        if advisory is not None:
            add_opinion(result["monitor"],history,rebuilt["timeline"],observed_steps,advisory)
    return result


def add_opinion(monitor, history, steps, observed_steps, advisory):
    # Optional inference runs after reconciliation, outside the book.
    panel = None
    try:
        daily = isinstance(advisory, DailyModels)
        model = advisory.bind(history) if daily else advisory
        panel = model if isinstance(model, _DailyReview) else model.panel
        opinion = checked_review(model,history,len(history)-1,steps[-1]["meeting"])
        if opinion["status"] == "OBSERVATION_ONLY":
            opinion["history"] = review_window(history, steps, panel,
                                               observed=observed_steps)
    except (ValueError, ArithmeticError, TypeError, IndexError, KeyError, RuntimeError, AttributeError, OSError):
        opinion = {"status":"MODEL_UNAVAILABLE", "used_for_book":False}
        if panel is not None:
            try:
                opinion["diagnostics"] = diagnose_traders(panel,history[-LOOKBACK:])
            except (ValueError, ArithmeticError, TypeError, IndexError, KeyError, RuntimeError, AttributeError, OSError):
                pass
    monitor["advisory"] = opinion


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check local shadow book and observation consistency")
    parser.add_argument("database",type=Path)
    parser.add_argument("--poll-log", type=Path, help="Full JSON Lines observer output for this book")
    args = parser.parse_args()
    print(encode(audit(args.database, poll_log=args.poll_log)))
