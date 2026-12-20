"""Local supervision receipts and independent checks of their historical input prefixes."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history
from agents.paper_room_audit import watch_inputs
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, parse_checkpoint
from agents.paper_room_daily import load_advisory
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode
from agents.paper_room_receipts import PERIOD, VERSION, ReceiptIndex, reconcile, validate_session


def _ordered_clock(clock):
    """Compare the raw readings across both replay and the final receipt check."""
    last = None

    def read():
        nonlocal last
        now = clock()
        if last is not None and now < last:
            raise ValueError("CLOCK_ROLLBACK")
        last = now
        return now

    return read


def sample(database, poll_log, journal, advisory, *, session, checkpoint=None, clock=time.time):
    """Produce one private receipt. Never turn an old snapshot into a new check."""
    validate_session(session)
    clock = _ordered_clock(clock)
    prefix = SessionPrefix(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    # A poll or WAL commit after snapshot returns but before 'checked' would
    # invalidate the receipt's exact historical prefix on the next replay.
    with watch_inputs(database,poll_log) as market_ok, \
         watch_inputs(journal,changed="VOTE_INPUT_CHANGED") as votes_ok:
        report = snapshot(database,clock=clock,advisory=advisory,poll_log=poll_log,
                          vote_journal=journal,prefix=prefix)
        checked = datetime.fromtimestamp(clock(),timezone.utc)
        votes_ok()
        market_ok()
    slot = int(checked.timestamp())//PERIOD*PERIOD
    row = {"session":session,"version":VERSION,"slot":slot,"checked":checked.isoformat(),
           "status":"UNVERIFIED"}
    stamp = report["monitor"]["latest"]["bar_open_ms"]
    votes = report["monitor"]["forward_votes"]
    if (report["stale"] or votes["status"]!="VERIFIED" or votes["expired"]
            or votes["latest_bar_open_ms"]!=stamp or stamp!=(slot-PERIOD)*1000):
        return row
    return {**row,"status":"VERIFIED","decision":report["monitor"]["decision_id"],
            "checkpoint":encode_checkpoint(prefix.checkpoint())}


def check(database, poll_log, journal, advisory, log, *, session, checkpoint=None, clock=time.time):
    """Verify historical availability and cadence. No archived release verdict is trusted."""
    return _review(database,poll_log,journal,advisory,log,session,checkpoint,clock,None)


def archive(database, poll_log, journal, advisory, log, *, session, log_sha256,
            checkpoint=None, clock=time.time):
    """Reconcile an ended run against an independently retained supervision log digest."""
    if not isinstance(log_sha256,str) or len(log_sha256)!=64:
        raise ValueError("INVALID_SUPERVISION_DIGEST")
    return _review(database,poll_log,journal,advisory,log,session,checkpoint,clock,log_sha256)


def _review(database, poll_log, journal, advisory, log, session, checkpoint, clock, log_sha256):
    validate_session(session)
    clock = _ordered_clock(clock)
    index = ReceiptIndex(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    with watch_inputs(database,poll_log) as market_ok, \
         watch_inputs(journal,log,changed="SUPERVISION_INPUT_CHANGED") as evidence_ok:
        report = snapshot(database,clock=clock,advisory=advisory,poll_log=poll_log,
                          vote_journal=journal,prefix=index)
        votes = report["monitor"]["forward_votes"]
        now,cadence = reconcile(index,journal,votes,log,session,report["source"],clock,
                                log_sha256=log_sha256)
        stamp = report["monitor"]["latest"]["bar_open_ms"]
        elapsed = int(now*1000)-stamp-INTERVAL_MS
        health = report["poll_health"]
        requirements = {"cadence":cadence["supervised_day"],
                        "market":health["uninterrupted_day"],"news":health["news_covered_day"]}
        if log_sha256 is None:
            if cadence["current_slot_verified"]:
                requirements["tail"] = cadence["tail_verified"]
            requirements["current"] = not report["stale"] and elapsed<INTERVAL_MS
        requirements["journal"] = not votes["expired"] and votes["latest_bar_open_ms"]==stamp
        evidence_ok()
        market_ok()
    outstanding = [k for k,v in requirements.items() if not v]
    result = {"source":report["source"],"outstanding":outstanding,"paper_only":True,
              "orders_enabled":False,"strategy_approved":False,"unattended_approved":False}
    if log_sha256 is None:
        return {**cadence,**result,"coverage":"INCOMPLETE" if outstanding else "DAY_RECORDED"}
    # Only expose evidence recomputed from the frozen ledger. Do not present
    # a historical check as current data, even if replayed in the same slot.
    del cadence["current_slot_verified"],cadence["supervised_day"],cadence["tail_verified"]
    return {**result,"scope":"HISTORICAL_ONLY","live_trading_approved":False,
            "archive_coverage":"INCOMPLETE" if outstanding else "DAY_RECORDED",
            "at_close":{**cadence,"decision_id":report["monitor"]["decision_id"],
                        "observations":report["observations"],"backfilled":report["backfilled"],
                        "polls":{key:health[key] for key in (
                            "attempts","failures","duplicates","uninterrupted_bars","uninterrupted_seconds",
                            "news_covered_bars","news_covered_seconds")},
                        "forecast_counts":report["readiness"]["forecast_counts"],
                        "forecast_timing":votes["forecast_timing"],
                        "risk_checks":report["risk_checks"]}}


def main():
    parser = argparse.ArgumentParser(description="Sample or audit private paper supervision receipts")
    parser.add_argument("mode",choices=("sample","check","archive"))
    for key in ("database","poll_log","journal","training_btc"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--session",required=True)
    parser.add_argument("--log",type=Path,help="Existing local supervision JSON Lines file to check")
    parser.add_argument("--expect-log-sha256",help="Previously retained digest of the complete frozen supervision log")
    parser.add_argument("--daily-refit",action="store_true")
    parser.add_argument("--expect-checkpoint")
    args = parser.parse_args()
    if (args.mode!="sample") != (args.log is not None):
        parser.error("--log is required for check and archive and excluded for sample")
    if (args.mode=="archive") != (args.expect_log_sha256 is not None):
        parser.error("--expect-log-sha256 is required only for archive")
    try:
        validate_session(args.session)
    except ValueError:
        parser.error("Invalid session label")
    try:
        return _run(args)
    except (ValueError, KeyError, OSError, sqlite3.Error, ArithmeticError, IndexError,
            TypeError, AttributeError, RecursionError):
        # A failed sample emits no line that could corrupt a redirected log.
        parser.exit(1,"Paper supervision inputs could not be verified.\n")


def _run(args):
    advisory = load_advisory(read_history(args.training_btc),args.daily_refit)
    inputs = (args.database,args.poll_log,args.journal,advisory)
    options = dict(session=args.session,checkpoint=args.expect_checkpoint)
    if args.mode=="sample":
        row = sample(*inputs,**options)
        print(encode(row))
        return 0 if row["status"]=="VERIFIED" else 2
    if args.mode=="archive":
        result = archive(*inputs,args.log,log_sha256=args.expect_log_sha256,**options)
    else:
        result = check(*inputs,args.log,**options)
    print(encode(result))
    return 2 if result["outstanding"] else 0


if __name__=="__main__":
    raise SystemExit(main())
