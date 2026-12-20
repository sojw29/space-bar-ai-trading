"""Create the first verified cycle of a private, supervised paper session."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.client import HTTPException
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from agents.historical_ohlcv_quality_v244 import read_history
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, encode_supervision_checkpoint
from agents.paper_room_daily import DailyModels
from agents.paper_room_forward_votes import RECORD_OFFSET, record
from agents.paper_room_observer import POLL_OFFSET, encode, file_identity, observe, utc_now
from agents.paper_room_receipts import PERIOD, validate_session
from agents.paper_room_seed import _fetch, capture
from agents.paper_room_session import CHECK_OFFSET, _phase, _verify
from agents.paper_room_supervision import _ordered_clock, sample
from agents.paper_room_timing import PollClock, slot_ms


def _sync(folder):
    fd = os.open(folder,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path, data):
    with path.open("x",encoding="utf-8") as out:
        os.fchmod(out.fileno(),0o600)
        out.write(encode(data)+"\n")
        out.flush()
        os.fsync(out.fileno())


def _build(folder, provider, session, clock, sleep, collect, fetch):
    book,polls,seed,votes,checks = (folder/name for name in
                                   ("room.sqlite","polls.jsonl","training.csv","votes.sqlite","checks.jsonl"))
    # Reserve the full first interval for the nine history pages and inference.
    now = clock()
    target = datetime.fromtimestamp(slot_ms(now)//1000,timezone.utc)
    if now>target+timedelta(seconds=POLL_OFFSET):
        target += timedelta(seconds=PERIOD)
    _phase(target,POLL_OFFSET,clock,sleep)
    slot = int(target.timestamp())
    signal = (slot-PERIOD)*1000
    book.touch(mode=0o600,exist_ok=False)
    poll = collect(book,provider=provider,clock=PollClock(clock, target))
    if (not poll["inserted"] or poll["snapshot"]["source"]!=PROVIDERS[provider]
            or poll["snapshot"]["bar_open_ms"]!=signal):
        raise ValueError("INVALID_FIRST_OBSERVATION")
    _write(polls,poll)

    def page(url):
        _phase(target,POLL_OFFSET,clock,sleep)
        return fetch(url)

    training = capture(book,polls,seed,fetch=page)
    if training["source"]!=PROVIDERS[provider] or training["end_exclusive_ms"]!=signal:
        raise ValueError("INVALID_INITIAL_TRAINING")
    model = DailyModels.from_history(read_history(seed))
    _phase(target,RECORD_OFFSET,clock,sleep)
    votes.touch(mode=0o600,exist_ok=False)
    inputs = book,polls,votes,model
    prefix = SessionPrefix({})
    if not record(*inputs,clock=clock,prefix=prefix,isolate_traders=True,expected_signal_ms=signal):
        raise ValueError("MISSING_INITIAL_FORECAST")
    state = prefix.checkpoint()
    checkpoint = encode_checkpoint(state)
    _phase(target,CHECK_OFFSET,clock,sleep)
    row = sample(*inputs,session=session,checkpoint=checkpoint,clock=lambda:clock().timestamp())
    if row["slot"]!=slot or row["status"]!="VERIFIED" or row["checkpoint"]!=checkpoint:
        raise ValueError("UNVERIFIED_FIRST_RECEIPT")
    _write(checks,row)
    pinned = {path:file_identity(path) for path in (book,polls,seed,votes,checks)}
    report,index = _verify(inputs,checks,session,provider,state,{},clock)
    cadence = report["readiness"]["supervision"]
    if (report["stale"] or not cadence["current_slot_verified"] or cadence["checks"]!=1
            or index.checkpoint()!=state or any(size!=1 for size,_ in state.values())
            or sha256(seed.read_bytes()).hexdigest()!=training["csv_sha256"]):
        raise ValueError("INVALID_INITIAL_SESSION")
    result = {"slot":slot,"status":"VERIFIED","checkpoint":checkpoint,"training":training,
              "supervision_checkpoint":encode_supervision_checkpoint(index.receipts.checkpoint(),session),
              "paper_only":True,"orders_enabled":False,"strategy_approved":False,
              "unattended_approved":False,"live_trading_approved":False}
    return result,pinned


def start(destination, *, provider, session, clock=utc_now, sleep=time.sleep, collect=observe, fetch=_fetch):
    """Reserve a new root before any request. Publish its room only after a full replay."""
    validate_session(session)
    if provider not in PROVIDERS or os.name!="posix":
        raise ValueError("INVALID_SESSION_OPTIONS")
    root = Path(destination)
    root.mkdir(mode=0o700)
    _sync(root.parent)
    clock = _ordered_clock(clock)
    with tempfile.TemporaryDirectory(dir=root) as staging:
        folder = Path(staging)/"room"
        folder.mkdir(mode=0o700)
        result,pinned = _build(folder,provider,session,clock,sleep,collect,fetch)
        initial = folder/"initial.json"
        _write(initial,result)
        pinned[initial] = file_identity(initial)
        for path in pinned:
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        _sync(folder)
        if slot_ms(clock())!=result["slot"]*1000:
            raise RuntimeError("MISSED_SESSION_PHASE")
        if ({path:file_identity(path) for path in folder.iterdir()}!=pinned
                or initial.read_bytes()!=(encode(result)+"\n").encode()):
            raise RuntimeError("SESSION_FILE_CHANGED")
        ready = root/"room"
        if ready.exists() or ready.is_symlink():
            raise FileExistsError(ready)
        folder.rename(ready)
        _sync(root)
    return result


def main():
    cli = argparse.ArgumentParser(description="Start a private paper room in a new local directory")
    cli.add_argument("destination",type=Path)
    cli.add_argument("--public",action="store_true",required=True,help="Read public candles and RSS")
    cli.add_argument("--provider",required=True,choices=PROVIDERS)
    cli.add_argument("--session",required=True)
    args = cli.parse_args()
    try:
        result = start(args.destination,provider=args.provider,session=args.session)
    except (ValueError,KeyError,TypeError,RuntimeError,ArithmeticError,IndexError,RecursionError,sqlite3.Error,OSError,HTTPException):
        cli.exit(1,"Paper startup failed. Check for a published room before starting a new session.\n")
    print(encode(result))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
