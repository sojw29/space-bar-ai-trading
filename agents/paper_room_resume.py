"""Resume an existing paper observer without truncating or replacing its log."""
import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_audit import audit
from agents.paper_room_observer import encode, file_identity, monitor, observe, utc_now, writer_lock
from agents.paper_room_outbox import acknowledge, append_synced, connect, prefix_digest, restore_locked, stage, verify_staged

PERIOD = INTERVAL_MS // 1000


@dataclass(frozen=True)
class _Session:
    fd: int
    identities: tuple
    restored: int | None
    report: dict
    last: datetime
    now: datetime


@contextmanager
def _locked_session(book, log, provider, clock, *, reserve_bars, reserve_attempts):
    """Use the same writer locks and candidate audit for repair and collection."""
    if book.samefile(log):
        raise ValueError("SESSION_PATH_COLLISION")
    expected = file_identity(book), file_identity(log)
    with writer_lock(book,os.O_RDONLY), writer_lock(log,os.O_WRONLY | os.O_APPEND) as fd:
        if (file_identity(book),file_identity(log)) != expected:
            raise RuntimeError("SESSION_FILE_CHANGED")
        def validate(candidate):
            report = audit(book,poll_log=candidate)
            if PROVIDERS.get(provider) != report["source"]:
                raise ValueError("SESSION_CONFIGURATION_CHANGED")
            health = report["poll_health"]
            if (report["bars"]+reserve_bars > MAX_BARS
                    or health["attempts"]+reserve_attempts > MAX_BARS*4):
                raise ValueError("SESSION_CAPACITY_REACHED")
            last = datetime.fromisoformat(health["last_poll_utc"])
            now = clock()
            if now.tzinfo is None or now < last:
                raise ValueError("CLOCK_ROLLBACK")
            return report,last,now

        restored = restore_locked(book,log,fd,validate)
        # Repair may change size and timestamps, never the locked inodes.
        current = file_identity(book),file_identity(log)
        if any(old[:2]!=new[:2] for old,new in zip(expected,current)):
            raise RuntimeError("SESSION_FILE_CHANGED")
        report,last,now = validate(log)
        if (file_identity(book),file_identity(log)) != current:
            raise RuntimeError("SESSION_FILE_CHANGED")
        yield _Session(fd,current,restored,report,last,now)


def recover_only(database, poll_log, *, provider, clock=utc_now):
    """Finish an existing local commit without starting or reserving a new poll."""
    book, log = Path(database), Path(poll_log)
    with _locked_session(book,log,provider,clock,reserve_bars=0,reserve_attempts=0) as session:
        report,restored = session.report,session.restored
        health = report["poll_health"]
        state = "NO_PENDING" if restored is None else "RESTORED" if restored else "ACKNOWLEDGED"
        return {"recovery":state, "restored_bytes":restored, "new_polls":0,
                "source":report["source"], "bars":report["bars"], "observations":report["observations"],
                "attempts":health["attempts"], "failures":health["failures"],
                "last_poll_status":health["market_status"], "last_poll_utc":health["last_poll_utc"],
                "last_failure_code":health["last_failure_code"], "paper_only":True,
                "orders_enabled":False, "strategy_approved":False}


def resume(database, poll_log, *, provider, polls, retry_once=False,
           collect=observe, clock=utc_now, sleep=time.sleep):
    """Append verified attempts. Never synthesize a missing receipt."""
    if type(polls) is not int or not 1 <= polls <= 289:
        raise ValueError("INVALID_POLL_COUNT")
    book, log = Path(database), Path(poll_log)
    with _locked_session(book,log,provider,clock,reserve_bars=polls,
                         reserve_attempts=polls*(2 if retry_once else 1)) as session:
        fd,expected = session.fd,session.identities
        health = session.report["poll_health"]
        last,now = session.last,session.now
        digest = prefix_digest(log)
        # Avoid a duplicate after restarting during a completed poll's slot.
        # A late restart can still capture the currently eligible candle.
        slot = max(last.timestamp()//PERIOD+1,now.timestamp()//PERIOD)
        due = slot*PERIOD + 15
        if now.timestamp()<due:
            sleep(due-now.timestamp())

        def stage_poll(db,item):
            stage(db,expected[1][2],digest,(encode(item)+"\n").encode("utf-8"))

        def checked_collect(path, *, provider, clock):
            if (file_identity(book),file_identity(log)) != expected:
                raise RuntimeError("SESSION_FILE_CHANGED")
            current = clock()
            if current.tzinfo is None or current < last or current.timestamp() < due:
                raise RuntimeError("CLOCK_ROLLBACK")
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
            acknowledge(book,digest.digest())
            expected = file_identity(book), file_identity(log)
            last = stamp
            appended += 1
            failed += int("error" in item)
        final = audit(book,poll_log=log)
        if final["poll_health"]["attempts"] != health["attempts"]+appended:
            raise ValueError("SESSION_ATTEMPTS_MISMATCH")
        return {"source":session.report["source"],"prior_attempts":health["attempts"],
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
    parser.add_argument("--retry-once",action="store_true")
    args = parser.parse_args()
    if args.recover_only:
        if args.polls is not None or args.retry_once:
            parser.error("--recover-only cannot start or retry a poll")
        result = recover_only(args.database,args.poll_log,provider=args.provider)
        print(encode(result))
        return 2 if result["last_poll_status"]=="FAILED" else 0
    result = resume(args.database,args.poll_log,provider=args.provider,
                    polls=1 if args.polls is None else args.polls,retry_once=args.retry_once)
    print(encode(result))
    return int(result["failures"]>0)


if __name__ == "__main__":
    raise SystemExit(main())
