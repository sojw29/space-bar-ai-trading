"""Resume an existing paper observer without truncating or replacing its log."""
import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
import os
from pathlib import Path
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_audit import audit
from agents.paper_room_backfill import missing_prefix
from agents.paper_room_checkpoint import SessionPrefix, encode_reference_checkpoint, parse_reference_checkpoint
from agents.paper_room_http import pending_cooldown
from agents.paper_room_observer import POLL_OFFSET, encode, file_identity, monitor, observe, utc_now, writer_lock
from agents.paper_room_outbox import acknowledge, append_synced, connect, prefix_digest, restore_locked, stage, verify_staged
from agents.paper_room_storage import recovery_capacity
from agents.paper_room_timing import slot_ms, wait_for_slot


@dataclass(frozen=True)
class _Session:
    fd: int
    identities: tuple
    restored: int | None
    report: dict
    last: datetime
    now: datetime
    state: dict


@contextmanager
def _locked_session(book, log, provider, clock, *, reserve_bars, reserve_attempts, observer_checkpoint):
    """Use the same writer locks and candidate audit for repair and collection."""
    prior = parse_reference_checkpoint(observer_checkpoint) if observer_checkpoint is not None else {}
    if book.samefile(log):
        raise ValueError("SESSION_PATH_COLLISION")
    expected = file_identity(book), file_identity(log)
    with writer_lock(book,os.O_RDONLY), writer_lock(log,os.O_WRONLY | os.O_APPEND) as fd:
        if (file_identity(book),file_identity(log)) != expected:
            raise RuntimeError("SESSION_FILE_CHANGED")
        def validate(candidate):
            # Check a reconstructed candidate before the repair writes even
            # one byte or acknowledges a previously completed append.
            prefix = SessionPrefix(prior)
            report = audit(book,poll_log=candidate,prefix=prefix)
            state = prefix.checkpoint()
            if PROVIDERS.get(provider) != report["source"]:
                raise ValueError("SESSION_CONFIGURATION_CHANGED")
            health = report["poll_health"]
            last = datetime.fromisoformat(health["last_poll_utc"])
            now = clock()
            if now.tzinfo is None or now < last:
                raise ValueError("CLOCK_ROLLBACK")
            if reserve_bars:
                capacity = recovery_capacity(report,now,limit=MAX_BARS)
                if reserve_bars>capacity["poll_slots"] or reserve_attempts>capacity["remaining_attempts"]:
                    raise ValueError("SESSION_CAPACITY_REACHED")
            return report,last,now,state

        restored = restore_locked(book,log,fd,validate)
        # Repair may change size and timestamps, never the locked inodes.
        current = file_identity(book),file_identity(log)
        if any(old[:2]!=new[:2] for old,new in zip(expected,current)):
            raise RuntimeError("SESSION_FILE_CHANGED")
        report,last,now,state = validate(log)
        if (file_identity(book),file_identity(log)) != current:
            raise RuntimeError("SESSION_FILE_CHANGED")
        yield _Session(fd,current,restored,report,last,now,state)


def recover_only(database, poll_log, *, provider, clock=utc_now, observer_checkpoint=None, emit_checkpoint=False):
    """Finish an existing local commit without starting or reserving a new poll."""
    book, log = Path(database), Path(poll_log)
    with _locked_session(book,log,provider,clock,reserve_bars=0,reserve_attempts=0,
                         observer_checkpoint=observer_checkpoint) as session:
        report,restored = session.report,session.restored
        health = report["poll_health"]
        state = "NO_PENDING" if restored is None else "RESTORED" if restored else "ACKNOWLEDGED"
        return {"recovery":state, "restored_bytes":restored, "new_polls":0,
                **({"observer_checkpoint":encode_reference_checkpoint(session.state)} if emit_checkpoint else {}),
                "source":report["source"], "bars":report["bars"], "observations":report["observations"],
                "attempts":health["attempts"], "failures":health["failures"],
                "last_poll_status":health["market_status"], "last_poll_utc":health["last_poll_utc"],
                "last_failure_code":health["last_failure_code"], "paper_only":True,
                "orders_enabled":False, "strategy_approved":False}


def resume(database, poll_log, *, provider, polls, retry_once=False, bridge_gap=False,
           collect=observe, clock=utc_now, sleep=time.sleep, observer_checkpoint=None, emit_checkpoint=False):
    """Append verified attempts. Never synthesize a missing receipt."""
    if type(polls) is not int or not 1 <= polls <= 289:
        raise ValueError("INVALID_POLL_COUNT")
    if bridge_gap and (retry_once or polls!=1):
        raise ValueError("INVALID_GAP_RECOVERY_OPTIONS")
    book, log = Path(database), Path(poll_log)
    with _locked_session(book,log,provider,clock,reserve_bars=polls,
                         reserve_attempts=polls*(2 if retry_once else 1),
                         observer_checkpoint=observer_checkpoint) as session:
        fd,expected = session.fd,session.identities
        health = session.report["poll_health"]
        last = session.last
        digest = prefix_digest(log)
        if digest.digest()!=session.state["polls"][1]:
            raise RuntimeError("SESSION_HISTORY_CHANGED")
        # Avoid a duplicate after restarting during a completed poll's slot.
        # A late restart can still capture the currently eligible candle.
        due = wait_for_slot(last,POLL_OFFSET,clock,sleep,not_before=session.now,
                            cooldown=pending_cooldown(health))

        def stage_poll(db,item):
            stage(db,expected[1][2],digest,(encode(item)+"\n").encode("utf-8"))

        # Backfill consumes the same budget even when a process sleeps
        # through an extra slot after the initial audit. A same-slot retry
        # consumes one more log row but no additional candle.
        close = slot_ms(datetime.fromisoformat(session.report["latest_utc"]))
        final_slot = close + (MAX_BARS-session.report["bars"])*INTERVAL_MS
        remaining, active_slot = polls, None
        if bridge_gap:
            collect = partial(collect,history_prefix=partial(missing_prefix,anchor_ms=close-INTERVAL_MS))

        def checked_collect(path, *, provider, clock):
            nonlocal remaining, active_slot
            if (file_identity(book),file_identity(log)) != expected:
                raise RuntimeError("SESSION_FILE_CHANGED")
            current = clock()
            if current.tzinfo is None or current < last or current < due:
                raise RuntimeError("CLOCK_ROLLBACK")
            slot = slot_ms(current)
            if slot!=active_slot:
                active_slot = slot
                remaining -= 1
            if remaining<0 or slot+remaining*INTERVAL_MS>final_slot:
                # A local reservation failure must escape monitor's feed
                # error handler without appending a fictitious attempt.
                raise RuntimeError("SESSION_CAPACITY_REACHED")
            return collect(path,provider=provider,clock=clock,stage_poll=stage_poll)

        failed = 0
        appended = 0
        for item in monitor(book, provider=provider, polls=polls, collect=checked_collect,
                            clock=clock, sleep=sleep, retry_once=retry_once):
            stamp = datetime.fromisoformat(item["poll_utc"])
            if stamp < last:
                raise ValueError("CLOCK_ROLLBACK")
            if file_identity(book)[:2] != expected[0][:2] or file_identity(log) != expected[1]:
                raise RuntimeError("SESSION_FILE_CHANGED")
            data = (encode(item)+"\n").encode("utf-8")
            if "error" in item:
                # The market request failed outside the observer transaction.
                with closing(connect(book)) as db, db:
                    stage_poll(db,item)
            digest = verify_staged(book,expected[1][2],digest,data)
            append_synced(fd,data)
            # Check the actual suffix while SQLite still holds the original.
            # A silent truncation must leave a recoverable pending record.
            info = file_identity(log)
            if info[:2]!=expected[1][:2] or file_identity(book)[:2]!=expected[0][:2]:
                raise RuntimeError("SESSION_FILE_CHANGED")
            with log.open("rb") as stream:
                stream.seek(expected[1][2])
                if stream.read(len(data)+1)!=data or file_identity(log)!=info:
                    raise RuntimeError("PENDING_LOG_CONFLICT")
            acknowledge(book,digest.digest())
            expected = file_identity(book), file_identity(log)
            last = stamp
            appended += 1
            failed += int("error" in item)
        prefix = SessionPrefix(session.state)
        final = audit(book,poll_log=log,prefix=prefix)
        state = prefix.checkpoint()
        if (file_identity(book),file_identity(log))!=expected:
            raise RuntimeError("SESSION_FILE_CHANGED")
        if state["polls"][1]!=digest.digest():
            raise RuntimeError("SESSION_HISTORY_CHANGED")
        if final["poll_health"]["attempts"] != health["attempts"]+appended:
            raise ValueError("SESSION_ATTEMPTS_MISMATCH")
        return {"source":session.report["source"],"prior_attempts":health["attempts"],
                **({"observer_checkpoint":encode_reference_checkpoint(state)} if emit_checkpoint else {}),
                "restored_bytes":session.restored,"appended":appended,"failures":failed,"observations":final["observations"],
                "last_poll_utc":last.isoformat(),"paper_only":True,"orders_enabled":False}


def main():
    parser = argparse.ArgumentParser(description="Repair or continue a local BTC paper session")
    parser.add_argument("database",type=Path)
    parser.add_argument("poll_log",type=Path)
    parser.add_argument("--provider",choices=PROVIDERS,required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--public",action="store_true",help="Continue public market and news collection")
    mode.add_argument("--recover-only",action="store_true",help="Reconcile local files without fetching new data")
    parser.add_argument("--polls",type=int)
    parser.add_argument("--bridge-gap",action="store_true",help="Allow up to two older public candle pages on one poll")
    parser.add_argument("--retry-once",action="store_true")
    parser.add_argument("--expect-observer-checkpoint",help="Require a saved ref1 book and poll history")
    parser.add_argument("--emit-observer-checkpoint",action="store_true",help="Include the verified ref1 checkpoint")
    args = parser.parse_args()
    options = dict(provider=args.provider,observer_checkpoint=args.expect_observer_checkpoint,
                   emit_checkpoint=args.emit_observer_checkpoint)
    if args.bridge_gap and (not args.public or args.retry_once or args.polls not in (None,1)):
        parser.error("--bridge-gap requires one public poll without retry")
    if args.recover_only and (args.polls is not None or args.retry_once):
        parser.error("--recover-only cannot start or retry a poll")
    try:
        if args.recover_only:
            result = recover_only(args.database,args.poll_log,**options)
        else:
            result = resume(args.database,args.poll_log,polls=1 if args.polls is None else args.polls,
                            retry_once=args.retry_once,bridge_gap=args.bridge_gap,**options)
    except (ValueError,RuntimeError) as exc:
        if str(exc) not in {"SESSION_HISTORY_CHANGED","SESSION_HISTORY_SHORTENED",
                            "INVALID_REFERENCE_CHECKPOINT","PENDING_LOG_CONFLICT","SESSION_CAPACITY_REACHED"}:
            raise
        parser.exit(1,f"Observer verification failed ({exc}).\n")
    print(encode(result))
    if args.recover_only:
        return 2 if result["last_poll_status"]=="FAILED" else 0
    return int(result["failures"]>0)


if __name__ == "__main__":
    raise SystemExit(main())
