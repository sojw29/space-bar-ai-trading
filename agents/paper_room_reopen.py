"""Reconcile a stopped startup directory against separately retained cycle results."""
import argparse
from bisect import bisect_right
import csv
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_checkpoint import encode_checkpoint, encode_supervision_checkpoint, parse_checkpoint
from agents.paper_room_daily import DailyModels
from agents.paper_room_observer import encode, file_identity, observe, utc_now
from agents.paper_room_outbox import recovery_candidate
from agents.paper_room_poll_health import _unique_object
from agents.paper_room_receipts import MAX_LINE, VERSION, validate_session
from agents.paper_room_session import _verify, run
from agents.paper_room_supervision import _ordered_clock


def _lines(path, limit):
    with path.open("rb") as stream:
        for _ in range(limit):
            raw = stream.readline(MAX_LINE+1)
            if not raw:
                return
            if len(raw)>MAX_LINE or not raw.endswith(b"\n"):
                raise ValueError("INCOMPLETE_HANDOFF")
            row = json.loads(raw.decode("utf-8"),object_pairs_hook=_unique_object)
            if not isinstance(row,dict):
                raise ValueError("INVALID_HANDOFF")
            yield raw,row
        if stream.read(1):
            raise ValueError("OVERSIZED_HANDOFF")


def _initial(original, local, receipts, seed):
    (raw,start), = _lines(original,1)
    if file_identity(local)[2]!=len(raw) or local.read_bytes()!=raw:
        raise ValueError("STARTUP_RESULT_CHANGED")
    first,receipt = next(_lines(receipts,1),(None,None))
    if not receipt or receipt["version"]!=VERSION or receipt["status"]!="VERIFIED":
        raise ValueError("INVALID_FIRST_RECEIPT")
    session = receipt["session"]
    validate_session(session)
    state = parse_checkpoint(receipt["checkpoint"])
    if any(n!=1 for n,_ in state.values()) or type(receipt["slot"]) is not int:
        raise ValueError("INVALID_STARTUP_PREFIX")
    logs = {"supervision":(1,sha256(first).digest())}
    source = start["training"]["source"]
    provider = next((name for name,value in PROVIDERS.items() if value==source),None)
    rows = read_history(seed)
    cutoff = receipt["slot"]*1000-INTERVAL_MS
    if (not provider or len(rows)!=TRAIN_BARS or rows[-1]["timestamp_ms"]+INTERVAL_MS!=cutoff):
        raise ValueError("INVALID_STARTUP_TRAINING")
    # The checkpoint covers the ASCII digest of each observation, including the first.
    digest = start["training"]["first_observation_sha256"]
    if sha256(digest.encode("ascii")).digest()!=state["observations"][1]:
        raise ValueError("FIRST_OBSERVATION_CHANGED")
    training = {"source":source,"symbol":"BTCUSDT","rows":TRAIN_BARS,"overlap":LOOKBACK-1,
                "first_ms":rows[0]["timestamp_ms"],"end_exclusive_ms":cutoff,
                "csv_sha256":sha256(seed.read_bytes()).hexdigest(),
                "first_observation_sha256":digest,
                "paper_only":True,"orders_enabled":False,"strategy_approved":False}
    expected = {"slot":receipt["slot"],"status":"VERIFIED","checkpoint":encode_checkpoint(state),
                "training":training,"supervision_checkpoint":encode_supervision_checkpoint(logs,session),
                "paper_only":True,"orders_enabled":False,"strategy_approved":False,
                "unattended_approved":False,"live_trading_approved":False}
    if (encode(expected)+"\n").encode()!=raw:
        raise ValueError("STARTUP_RESULT_MISMATCH")
    return provider,session,DailyModels.from_history(rows),state,logs


def _verify_batch(path, batch, session, index):
    """Bind each retained pair to the same receipt, including unsuccessful checks."""
    count = index.receipts.checkpoint()["supervision"][0]
    digest = sha256()
    p = n = previous = 0
    remaining = iter(batch)
    event = next(remaining,None)
    for i,(raw,row) in enumerate(_lines(path,count),1):
        digest.update(raw)
        if row["session"]!=session:
            raise ValueError("FOREIGN_ROOM_RECEIPT")
        if event is None or row["slot"]!=event["slot"]:
            continue
        if i==1 or (previous and previous!=i-1):
            raise ValueError("INVALID_CYCLE_ORDER")
        previous = i
        checked = datetime.fromisoformat(row["checked"])
        while p<len(index.poll_times) and index.poll_times[p]<=checked:
            if index.latest[p] is not None:
                n = index.latest[p][1]
            p += 1
        v = bisect_right(index.vote_times,checked)
        state = {"observations":index.roots["observations"][n-1],"polls":index.roots["polls"][p-1],
                 "votes":(v,index.votes[v-1][1])}
        logs = {"supervision":(i,digest.digest())}
        if (type(event["slot"]) is not int or event["status"]!=row["status"]
                or event["paper_only"] is not True or event["orders_enabled"] is not False
                or event["strategy_approved"] is not False or event["unattended_approved"] is not False
                or event["checkpoint"]!=encode_checkpoint(state)
                or event["supervision_checkpoint"]!=encode_supervision_checkpoint(logs,session)):
            raise ValueError("CYCLE_PREFIX_MISMATCH")
        event = next(remaining,None)
    if event is not None or digest.digest()!=index.receipts.checkpoint()["supervision"][1]:
        raise ValueError("CYCLE_HISTORY_CHANGED")


def reopen(destination, initial, *, latest=None, cycles=0, retry_once=False, bridge_gap=False,
           clock=utc_now, sleep=time.sleep, collect=observe):
    """Check locally by default. A positive cycle count explicitly requests continuation."""
    if type(cycles) is not int or not 0<=cycles<=289 or (retry_once and not cycles):
        raise ValueError("INVALID_SESSION_OPTIONS")
    if bridge_gap and (retry_once or cycles!=1):
        raise ValueError("INVALID_GAP_RECOVERY_OPTIONS")
    root = Path(destination).resolve()
    room = root/"room"
    original = Path(initial)
    retained = [original] if latest is None else [original,Path(latest)]
    if room.is_symlink() or any(p.resolve().is_relative_to(root) for p in retained):
        raise ValueError("REQUIRE_SEPARATE_HANDOFF")
    book,polls,seed,votes,checks,local = (room/name for name in
        ("room.sqlite","polls.jsonl","training.csv","votes.sqlite","checks.jsonl","initial.json"))
    identities = {p:file_identity(p) for p in (book,polls,seed,votes,checks,local,*retained)}
    clock = _ordered_clock(clock)
    provider,session,model,state,logs = _initial(original,local,checks,seed)
    batch = []
    if latest is not None:
        batch = [row for _,row in _lines(retained[-1],289)]
        if not batch:
            raise ValueError("EMPTY_CYCLE_RESULTS")
    inputs = book,polls,votes,model
    # Pin the prospective complete history, including an interrupted append.
    # The writer must reproduce it under its own locks before any repair.
    with recovery_candidate(book,polls) as (candidate,tail,_):
        report,index = _verify((book,candidate,votes,model),checks,session,provider,state,logs,clock)
        _verify_batch(checks,batch,session,index)
    if any(file_identity(p)!=old for p,old in identities.items()):
        raise ValueError("HANDOFF_INPUT_CHANGED")
    pins = {"checkpoint":encode_checkpoint(index.checkpoint()),
            "supervision_checkpoint":encode_supervision_checkpoint(index.receipts.checkpoint(),session)}
    if not cycles:
        readiness = report["readiness"]
        yield {"source":report["source"],"observations":report["observations"],
               "checks":readiness["checks"],"forecast_counts":readiness["forecast_counts"],
               "supervision":readiness["supervision"],"evidence_screen":"BLOCKED" if tail is not None else readiness["evidence_screen"],
               "recovery_capacity":readiness["recovery_capacity"],
               "pending_poll_bytes":None if tail is None else len(tail),
               "verified_cycle_results":len(batch),"paper_only":True,"orders_enabled":False,
               "strategy_approved":False,"unattended_approved":False,"live_trading_approved":False}
        return
    yield from run(*inputs,checks,provider=provider,session=session,cycles=cycles,
                   retry_once=retry_once,bridge_gap=bridge_gap,clock=clock,sleep=sleep,collect=collect,**pins)


def _stop_message(error, public):
    """Keep stdout replayable and expose only known internal codes on stderr."""
    # Neither arbitrary exception text (including uppercase strings) nor
    # paths, checkpoint values, provider payloads or SQL belong in the log.
    code, hint = "UNCLASSIFIED", "저장한 실행 결과와 로컬 원장의 무결성을 확인하세요."
    if isinstance(error, sqlite3.Error):
        code, hint = "LOCAL_DB", "원장 파일의 잠금 상태와 읽기·쓰기 권한을 확인하세요."
    elif isinstance(error, OSError):
        code, hint = "LOCAL_IO", "보관 파일의 위치와 접근 권한, 남은 저장 공간을 확인하세요."
    elif type(error) in (RuntimeError, ValueError) and len(error.args) == 1 and type(error.args[0]) is str:
        reason = error.args[0]
        if reason in ("INCOMPLETE_HANDOFF", "INVALID_HANDOFF", "EMPTY_CYCLE_RESULTS", "OVERSIZED_HANDOFF",
                      "CYCLE_PREFIX_MISMATCH", "CYCLE_HISTORY_CHANGED", "STARTUP_RESULT_CHANGED",
                      "STARTUP_RESULT_MISMATCH", "INVALID_CYCLE_ORDER", "FOREIGN_ROOM_RECEIPT"):
            code, hint = reason, "동일한 관측기의 초기 결과와 마지막 실행 결과 원본을 대조하세요."
        elif reason in ("MISSED_SESSION_PHASE", "MISSED_POLL_SLOT", "OUTSIDE_FORECAST_WINDOW",
                        "LATE_FORECAST_WRITE", "FORECAST_CLOCK_ROLLBACK", "CLOCK_ROLLBACK"):
            code, hint = reason, "서버 시각과 마지막 관측·예측 시각을 대조하세요. 지난 시각의 예측은 추가하지 마세요."
        elif reason in ("NO_DIRECT_OBSERVATION", "TRADER_WORKERS_UNAVAILABLE", "ADVISORY_NOT_CURRENT",
                        "INVALID_MODEL_REVIEW", "UNVERIFIED_SESSION_VOTE"):
            code, hint = reason, "마지막 시세와 모델 검산 상태를 확인하세요. 이전 예측으로 대체하지 마세요."
        elif reason in ("SESSION_FILE_CHANGED", "HANDOFF_INPUT_CHANGED", "SESSION_HISTORY_CHANGED",
                        "VOTE_MISMATCH", "UNVERIFIED_VOTE_JOURNAL", "UNVERIFIED_SUPERVISION"):
            code, hint = reason, "동시 기록 여부를 확인하고 변경 전 백업과 원장을 비교하세요."
        elif reason in ("SESSION_CAPACITY_REACHED", "VOTE_JOURNAL_FULL"):
            code, hint = reason, "보관 한도에 도달했습니다. 기존 원장과 실행 결과를 별도로 보존하세요."
    check = " 재개하기 전에 --public 없이 로컬 검증을 실행하세요." if public else ""
    return f"Reopen stopped. [{code}] {hint}{check}\n"


def main():
    cli = argparse.ArgumentParser(description="Verify a stopped private paper room before resuming")
    cli.add_argument("destination",type=Path)
    cli.add_argument("--initial",type=Path,required=True,help="Separately saved startup output")
    history = cli.add_mutually_exclusive_group(required=True)
    history.add_argument("--first",action="store_true",help="Trust only the initial cycle as an external prefix")
    history.add_argument("--latest",type=Path,help="Retained JSON Lines from the most recent continuation")
    cli.add_argument("--public",action="store_true",help="Continue with public prices and headlines")
    cli.add_argument("--cycles",type=int)
    cli.add_argument("--retry-once",action="store_true")
    cli.add_argument("--bridge-gap",action="store_true",help="Allow two older public candle pages on one cycle")
    args = cli.parse_args()
    if args.bridge_gap and (not args.public or args.retry_once or args.cycles not in (None,1)):
        cli.error("--bridge-gap requires one public cycle without retry")
    if not args.public and (args.cycles is not None or args.retry_once):
        cli.error("--cycles and --retry-once require --public")
    if args.public and args.cycles is not None and not 1<=args.cycles<=289:
        cli.error("Use 1 to 289 cycles")
    failed = False
    try:
        cycles = (args.cycles or 1) if args.public else 0
        for row in reopen(args.destination,args.initial,latest=args.latest,cycles=cycles,retry_once=args.retry_once,
                          bridge_gap=args.bridge_gap):
            print(encode(row),flush=True)
            if args.public:
                failed |= row["status"]!="VERIFIED" or bool(row["poll_failures"])
            else:
                failed = row["evidence_screen"]=="BLOCKED"
    except (ValueError,KeyError,TypeError,RuntimeError,ArithmeticError,IndexError,AttributeError,
            sqlite3.Error,OSError,csv.Error) as error:
        cli.exit(1, _stop_message(error, args.public))
    return 2 if failed else 0


if __name__=="__main__":
    raise SystemExit(main())
