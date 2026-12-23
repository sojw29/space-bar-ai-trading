"""Bounded continuation of an existing local paper book and forecast journal."""
import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from agents.historical_ohlcv_quality_v244 import MAX_BARS, read_history
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_audit import watch_inputs
from agents.paper_room_checkpoint import (
    SessionPrefix, encode_checkpoint, encode_reference_checkpoint, encode_supervision_checkpoint,
    parse_checkpoint, parse_reference_checkpoint, parse_supervision_checkpoint,
)
from agents.paper_room_daily import DailyModels
from agents.paper_room_forward_votes import RECORD_OFFSET, record
from agents.paper_room_http import pending_cooldown
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import POLL_OFFSET, encode, file_identity, observe, utc_now, writer_lock
from agents.paper_room_outbox import restore_locked
from agents.paper_room_receipts import PERIOD, ReceiptIndex, validate_session
from agents.paper_room_resume import resume
from agents.paper_room_supervision import _ordered_clock, sample
from agents.paper_room_timing import slot_ms, wait_for_slot

CHECK_OFFSET = 120


def _verify(inputs, log, session, provider, state, receipts, clock):
    book, polls, journal, model = inputs
    index = ReceiptIndex(state,receipts)
    empty = file_identity(log)[2]==0
    if empty and receipts:
        raise ValueError("SESSION_HISTORY_SHORTENED")
    report = snapshot(book,clock=lambda:clock().timestamp(),advisory=model,poll_log=polls,
                      vote_journal=journal,prefix=index,supervision=None if empty else (log,session))
    if report["source"]!=PROVIDERS[provider]:
        raise ValueError("SESSION_CONFIGURATION_CHANGED")
    if report["monitor"]["forward_votes"]["status"]!="VERIFIED":
        raise ValueError("UNVERIFIED_VOTE_JOURNAL")
    if not empty and report["readiness"]["supervision"] is None:
        raise ValueError("UNVERIFIED_SUPERVISION")
    return report,index


def _unchanged(path, expected):
    if file_identity(path)!=expected:
        raise RuntimeError("SESSION_FILE_CHANGED")


def _repair(inputs, log, session, provider, state, receipts, clock):
    """Verify both pinned histories on a candidate before restoring an interrupted poll."""
    book,polls,journal,model = inputs
    expected = file_identity(log)
    with writer_lock(book,os.O_RDONLY),writer_lock(polls,os.O_WRONLY|os.O_APPEND) as fd:
        def validate(candidate):
            with watch_inputs(journal) as votes_ok:
                _verify((book,candidate,journal,model),log,session,provider,state,receipts,clock)
                votes_ok()
                _unchanged(log,expected)
        return restore_locked(book,polls,fd,validate)


def _commit(inputs, log, expected, row, provider, state, receipts, clock, guards):
    """Replay the proposed full log before publishing a single synced replacement."""
    candidate = None
    try:
        line = (encode(row)+"\n").encode()
        with tempfile.NamedTemporaryFile(dir=log.parent,delete=False) as out:
            candidate = Path(out.name)
            _unchanged(log,expected)
            with log.open("rb") as source:
                shutil.copyfileobj(source,out)
            out.write(line)
            out.flush()
            os.fsync(out.fileno())
        identity = file_identity(candidate)
        report,index = _verify(inputs,candidate,row["session"],provider,state,receipts,clock)
        if index.checkpoint()!=state or index.last_checked.isoformat()!=row["checked"]:
            raise ValueError("SESSION_HISTORY_CHANGED")
        with candidate.open("rb") as stream:
            stream.seek(expected[2])
            if stream.read(len(line)+1)!=line:
                raise ValueError("SUPERVISION_WRITE_MISMATCH")
        for ensure_current in guards:
            ensure_current()
        _unchanged(candidate,identity)
        _unchanged(log,expected)
        os.replace(candidate,log)
        candidate = None
        parent = os.open(log.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        return report,index.receipts.checkpoint()
    finally:
        if candidate is not None:
            candidate.unlink(missing_ok=True)


def _phase(target, seconds, clock, sleep):
    due = target+timedelta(seconds=seconds)
    now = clock()
    if now<due:
        sleep((due-now).total_seconds())
        now = clock()
    if not due<=now<target+timedelta(seconds=PERIOD):
        raise RuntimeError("MISSED_SESSION_PHASE")


def _cycle(inputs, log, session, provider, previous, receipts, clock, sleep, collect, retry_once, bridge_gap):
    book,polls,journal,_ = inputs
    expected = file_identity(log)
    with watch_inputs(book,polls) as market_ok, watch_inputs(journal) as votes_ok:
        report,index = _verify(inputs,log,session,provider,previous,receipts,clock)
        state = index.checkpoint()
        receipts = index.receipts.checkpoint()
        if receipts and receipts["supervision"][0]>=MAX_BARS*4:
            raise ValueError("SESSION_CAPACITY_REACHED")
        last = index.last_checked or clock()-timedelta(seconds=PERIOD)
        now = wait_for_slot(last,POLL_OFFSET,clock,sleep,cooldown=pending_cooldown(report["poll_health"]))
        target = datetime.fromtimestamp(slot_ms(now)//1000,timezone.utc)
        market_ok()
        votes_ok()
        _unchanged(log,expected)

    health = report["poll_health"]
    failures = attempts = 0
    available = health["market_status"]=="OK"
    if datetime.fromisoformat(health["last_poll_utc"])<target:
        def fetch(*args,**kwargs):
            _phase(target,POLL_OFFSET,clock,sleep)
            _unchanged(log,expected)
            return collect(*args,**kwargs)

        result = resume(book,polls,provider=provider,polls=1,clock=clock,sleep=sleep,
                        collect=fetch,retry_once=retry_once,bridge_gap=bridge_gap,emit_checkpoint=True,
                        observer_checkpoint=encode_reference_checkpoint(state))
        state.update(parse_reference_checkpoint(result["observer_checkpoint"]))
        failures,attempts = result["failures"],result["appended"]
        available = attempts>failures

    with watch_inputs(book,polls) as market_ok:
        inserted = False
        if available:
            _phase(target,RECORD_OFFSET,clock,sleep)
            _unchanged(log,expected)
            market_ok()
            prefix = SessionPrefix(state)
            inserted = record(*inputs,clock=clock,prefix=prefix,isolate_traders=True,
                              expected_signal_ms=slot_ms(target)-PERIOD*1000)
            state = prefix.checkpoint()
        with watch_inputs(journal) as votes_ok:
            _phase(target,CHECK_OFFSET,clock,sleep)
            row = sample(*inputs,session=session,checkpoint=encode_checkpoint(state),
                         clock=lambda:clock().timestamp())
            if row["slot"]!=int(target.timestamp()):
                raise RuntimeError("MISSED_SESSION_PHASE")
            if (row["status"]=="VERIFIED")!=available:
                raise ValueError("UNVERIFIED_SESSION_VOTE")
            market_ok()
            votes_ok()
            report,receipts = _commit(inputs,log,expected,row,provider,state,receipts,clock,
                                      (market_ok,votes_ok))
    cadence = report["readiness"]["supervision"]
    event = {"slot":row["slot"],"status":row["status"],"new_polls":attempts,"poll_failures":failures,
             "new_forecast":inserted,"consecutive_checks":cadence["consecutive_checks"],
             "missing_slots":cadence["missing_slots"],"checkpoint":encode_checkpoint(state),
             "supervision_checkpoint":encode_supervision_checkpoint(receipts,session),
             "paper_only":True,"orders_enabled":False,"strategy_approved":False,"unattended_approved":False}
    return event,state,receipts


def run(database, poll_log, journal, advisory, log, *, provider, session, cycles=1,
        checkpoint=None, supervision_checkpoint=None, retry_once=False, bridge_gap=False,
        clock=utc_now, sleep=time.sleep, collect=observe):
    """Use one writer per stopped session. All checkpoints in the output are private."""
    validate_session(session)
    if provider not in PROVIDERS or type(cycles) is not int or not 1<=cycles<=289:
        raise ValueError("INVALID_SESSION_OPTIONS")
    if bridge_gap and (retry_once or cycles!=1):
        raise ValueError("INVALID_GAP_RECOVERY_OPTIONS")
    state = parse_checkpoint(checkpoint) if checkpoint is not None else {}
    receipts = parse_supervision_checkpoint(supervision_checkpoint,session) if supervision_checkpoint is not None else {}
    paths = tuple(map(Path,(database,poll_log,journal,log)))
    if len({file_identity(path)[:2] for path in paths})!=len(paths):
        raise ValueError("SESSION_PATH_COLLISION")
    book,polls,votes,checks = paths
    clock = _ordered_clock(clock)
    # The journal inode remains stable across atomic receipt replacements.
    with writer_lock(votes,os.O_RDONLY) as fd:
        pinned = os.fstat(fd)
        inputs = book,polls,votes,advisory
        for i in range(cycles):
            if file_identity(votes)[:2]!=(pinned.st_dev,pinned.st_ino):
                raise RuntimeError("SESSION_FILE_CHANGED")
            with writer_lock(checks,os.O_RDONLY):
                restored = _repair(inputs,checks,session,provider,state,receipts,clock) if i==0 else None
                event,state,receipts = _cycle(inputs,checks,session,provider,state,receipts,
                                              clock,sleep,collect,retry_once,bridge_gap)
                event["restored_poll_bytes"] = restored
            yield event


def main():
    parser = argparse.ArgumentParser(description="Continue a stopped daily-refit paper observer and journal")
    for key in ("database","poll_log","journal","training_btc"):
        parser.add_argument(key,type=Path)
    parser.add_argument("--public",required=True,action="store_true",help="Read public prices and headlines")
    parser.add_argument("--provider",required=True,choices=PROVIDERS)
    parser.add_argument("--session",required=True)
    parser.add_argument("--log",required=True,type=Path)
    parser.add_argument("--cycles",type=int,default=1)
    parser.add_argument("--retry-once",action="store_true")
    parser.add_argument("--expect-checkpoint")
    parser.add_argument("--expect-supervision-checkpoint")
    parser.add_argument("--bridge-gap",action="store_true",help="Allow two older public candle pages on one cycle")
    args = parser.parse_args()
    if args.bridge_gap and (args.retry_once or args.cycles!=1):
        parser.error("--bridge-gap requires one public cycle without retry")
    failed = False
    try:
        model = DailyModels.from_history(read_history(args.training_btc))
        for event in run(args.database,args.poll_log,args.journal,model,args.log,provider=args.provider,
                         session=args.session,cycles=args.cycles,retry_once=args.retry_once,bridge_gap=args.bridge_gap,
                         checkpoint=args.expect_checkpoint,supervision_checkpoint=args.expect_supervision_checkpoint):
            print(encode(event),flush=True)
            failed |= event["status"]!="VERIFIED" or bool(event["poll_failures"])
    except (ValueError,KeyError,TypeError,RuntimeError,ArithmeticError,IndexError,sqlite3.Error,OSError):
        parser.exit(1,"Paper cycle stopped. Verify the local logs before resuming.\n")
    return 2 if failed else 0


if __name__=="__main__":
    raise SystemExit(main())
