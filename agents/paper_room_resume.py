"""Resume an existing paper observer without truncating or replacing its log."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_audit import audit
from agents.paper_room_observer import encode, file_identity, monitor, observe, utc_now, writer_lock
from agents.paper_room_poll_health import MAX_LINE

PERIOD = INTERVAL_MS // 1000


def resume(database, poll_log, *, provider, polls, retry_once=False,
           collect=observe, clock=utc_now, sleep=time.sleep):
    """Append verified attempts. Never synthesize a missing receipt."""
    if type(polls) is not int or not 1 <= polls <= 289:
        raise ValueError("INVALID_POLL_COUNT")
    book, log = Path(database), Path(poll_log)
    if book.samefile(log):
        raise ValueError("SESSION_PATH_COLLISION")
    expected = file_identity(book), file_identity(log)
    with writer_lock(book,os.O_RDONLY), writer_lock(log,os.O_WRONLY | os.O_APPEND) as fd:
        if (file_identity(book),file_identity(log)) != expected:
            raise RuntimeError("SESSION_FILE_CHANGED")
        report = audit(book,poll_log=log)
        if PROVIDERS.get(provider) != report["source"]:
            raise ValueError("SESSION_CONFIGURATION_CHANGED")
        health = report["poll_health"]
        if report["bars"]+polls > MAX_BARS or health["attempts"]+polls*(2 if retry_once else 1) > MAX_BARS*4:
            raise ValueError("SESSION_CAPACITY_REACHED")
        last = datetime.fromisoformat(health["last_poll_utc"])
        now = clock()
        if now.tzinfo is None or now < last:
            raise ValueError("CLOCK_ROLLBACK")
        # Avoid a duplicate after restarting during a completed poll's slot.
        # A late restart can still capture the currently eligible candle.
        slot = max(last.timestamp()//PERIOD+1,now.timestamp()//PERIOD)
        due = slot*PERIOD + 15
        if now.timestamp()<due:
            sleep(due-now.timestamp())

        def checked_collect(path, *, provider, clock):
            if (file_identity(book),file_identity(log)) != expected:
                raise RuntimeError("SESSION_FILE_CHANGED")
            current = clock()
            if current.tzinfo is None or current < last or current.timestamp() < due:
                raise RuntimeError("CLOCK_ROLLBACK")
            return collect(path,provider=provider,clock=clock)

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
            if len(data)>MAX_LINE or os.write(fd,data)!=len(data):
                raise OSError("INCOMPLETE_POLL_WRITE")
            os.fsync(fd)
            expected = file_identity(book), file_identity(log)
            last = stamp
            appended += 1
            failed += int("error" in item)
        final = audit(book,poll_log=log)
        if final["poll_health"]["attempts"] != health["attempts"]+appended:
            raise ValueError("SESSION_ATTEMPTS_MISMATCH")
        return {"source":report["source"],"prior_attempts":health["attempts"],
                "appended":appended,"failures":failed,"observations":final["observations"],
                "last_poll_utc":last.isoformat(),"paper_only":True,"orders_enabled":False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Resume a stopped paper observer on a local Unix filesystem")
    parser.add_argument("database",type=Path)
    parser.add_argument("poll_log",type=Path)
    parser.add_argument("--provider",choices=PROVIDERS,required=True)
    parser.add_argument("--polls",type=int,default=1)
    parser.add_argument("--retry-once",action="store_true")
    parser.add_argument("--public",required=True,action="store_true",help="Read public prices and RSS")
    args = parser.parse_args()
    result = resume(args.database,args.poll_log,provider=args.provider,polls=args.polls,
                    retry_once=args.retry_once)
    print(encode(result))
    raise SystemExit(int(result["failures"]>0))
