"""Local supervision receipts and independent checks of their historical input prefixes."""
import argparse
from bisect import bisect_right
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS, read_history
from agents.paper_room_audit import watch_inputs
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, parse_checkpoint
from agents.paper_room_daily import load_advisory
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import encode
from agents.paper_room_poll_health import _unique_object

PERIOD = INTERVAL_MS // 1000
DAY = 86400
VERSION = "PAPER_SUPERVISION_1"
MAX_LINE = 16384


def sample(database, poll_log, journal, advisory, *, session, checkpoint=None, clock=time.time):
    """Produce one private receipt. Never turn an old snapshot into a new check."""
    prefix = SessionPrefix(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    report = snapshot(database,clock=clock,advisory=advisory,poll_log=poll_log,
                      vote_journal=journal,prefix=prefix)
    checked = datetime.fromtimestamp(clock(),timezone.utc)
    slot = int(checked.timestamp())//PERIOD*PERIOD
    row = {"session":session,"version":VERSION,"slot":slot,"checked":checked.isoformat(),
           "status":"UNVERIFIED"}
    stamp = report["monitor"]["latest"]["bar_open_ms"]
    votes = report["monitor"]["forward_votes"]
    if (report["stale"] or votes["status"]!="VERIFIED" or votes["expired"]
            or votes["latest_bar_open_ms"]!=stamp or stamp!=(slot-PERIOD)*1000
            or int(checked.timestamp()*1000)<stamp+INTERVAL_MS+report["age_ms"]):
        return row
    return {**row,"status":"VERIFIED","decision":report["monitor"]["decision_id"],
            "checkpoint":encode_checkpoint(prefix.checkpoint())}


class _Index(SessionPrefix):
    """Keep just the rolling roots and times from a single monitor reconciliation."""

    def __init__(self, previous):
        super().__init__(previous)
        self.roots = {"polls":[],"observations":[]}
        self.poll_times = []
        self.latest = []
        self.inserted = 0

    def append(self, name, content):
        super().append(name,content)
        count,digest = self.streams[name]
        self.roots[name].append((count,digest.digest()))
        if name=="polls":
            row = json.loads(content)
            self.poll_times.append(datetime.fromisoformat(row["poll_utc"]))
            if "error" in row:
                self.latest.append(None)
            else:
                self.inserted += int(row["inserted"])
                self.latest.append((row["snapshot"]["bar_open_ms"],self.inserted))

    def finish(self, journal):
        self.vote_times = []
        self.votes = []
        # The monitor has verified the entire ordered journal and chain.
        # Both reads are covered by the same outer change detector.
        with closing(sqlite3.connect(Path(journal).resolve().as_uri()+"?mode=ro",uri=True)) as db:
            query = "SELECT stamp,recorded,payload FROM votes ORDER BY stamp LIMIT ?"
            for stamp,issued,payload in db.execute(query,(MAX_BARS+1,)):
                self.vote_times.append(datetime.fromisoformat(issued))
                self.votes.append((stamp,sha256(payload.encode()).hexdigest()))
        if not self.votes or self.vote_head!=(len(self.votes),self.votes[-1][1]):
            raise ValueError("VOTE_INPUT_CHANGED")

    def verify(self, row, checked, source):
        stamp = (row["slot"]-PERIOD)*1000
        # Check exact availability at receipt time, including intervening
        # failed polls. A later retry or a late vote cannot fill this slot.
        p = bisect_right(self.poll_times,checked)
        v = bisect_right(self.vote_times,checked)
        if not p or not v or not self.latest[p-1]:
            raise ValueError("NO_CURRENT_INPUTS")
        observed,n = self.latest[p-1]
        voted,digest = self.votes[v-1]
        if (observed!=stamp or voted!=stamp or row["decision"]!=f"{source}-BTCUSDT-{stamp}"):
            raise ValueError("WRONG_SUPERVISION_BAR")
        expected = {"observations":self.roots["observations"][n-1],
                    "polls":self.roots["polls"][p-1],"votes":(v,digest)}
        if parse_checkpoint(row["checkpoint"])!=expected:
            raise ValueError("SUPERVISION_PREFIX_MISMATCH")
        if row["version"]=="5050d09":
            if (row["observations"]!=n or row["attempts"]!=p or row["forecast_counts"]["recorded"]!=v):
                raise ValueError("SUPERVISION_COUNT_MISMATCH")


def _receipts(path, session, expected_digest=None):
    # Field logs can interleave several venues. Reject torn lines and
    # duplicate keys before filtering, including on the last append.
    digest = sha256()
    with Path(path).open("rb") as stream:
        for _ in range(MAX_BARS*4):
            line = stream.readline(MAX_LINE+1)
            if not line:
                break
            if len(line)>MAX_LINE or not line.endswith(b"\n"):
                raise ValueError("INCOMPLETE_SUPERVISION_LOG")
            if expected_digest is not None:
                digest.update(line)
            row = json.loads(line.decode("utf-8"),object_pairs_hook=_unique_object)
            if not isinstance(row,dict) or not isinstance(row.get("session"),str):
                raise ValueError("INVALID_SUPERVISION_ROW")
            if row["session"]==session:
                yield row
        if stream.read(1):
            raise ValueError("TOO_MANY_SUPERVISION_ROWS")
    if expected_digest is not None and digest.hexdigest()!=expected_digest:
        raise ValueError("SUPERVISION_LOG_MISMATCH")


def _cadence(rows, index, source, clock, terminal=False):
    first = last = previous = None
    total = verified = missing = streak = 0
    for row in rows:
        slot = row["slot"]
        checked = datetime.fromisoformat(row["checked"])
        if (type(slot) is not int or slot%PERIOD or checked.utcoffset()!=timedelta(0)
                or not slot<=checked.timestamp()<slot+PERIOD
                or (previous is not None and slot<=previous)):
            raise ValueError("INVALID_SUPERVISION_CLOCK")
        if row["version"] not in (VERSION,"5050d09") or row["status"] not in ("VERIFIED","UNVERIFIED"):
            raise ValueError("INVALID_SUPERVISION_ROW")
        if previous is not None and slot>previous+PERIOD:
            missing += (slot-previous)//PERIOD-1
            first,streak = None,0
        previous = slot
        total += 1
        current = row["status"]=="VERIFIED"
        if current and row["version"]=="5050d09":
            current = row["bar_current"] is True and row["journal_current"] is True and row["stale"] is False
        if not current:
            first,streak = None,0
            continue
        index.verify(row,checked,source)
        verified += 1
        streak += 1
        first = first or checked
        last = checked
    if not total:
        raise ValueError("NO_SUPERVISION_RECEIPTS")
    now = clock()
    if checked.timestamp()>now:
        raise ValueError("INVALID_SUPERVISION_CLOCK")
    if terminal:
        # Require the last row for this session to bind the complete replay.
        # Even a successful same-slot retry after this receipt changes the tail.
        if not current or parse_checkpoint(row["checkpoint"])!=index.checkpoint():
            raise ValueError("UNVERIFIED_SUPERVISION_TAIL")
        age = 0
    else:
        age = (int(now)//PERIOD*PERIOD-previous)//PERIOD
    # The current five-minute slot is still open. Never count it before
    # the matching successful check, or silently carry a pass forward.
    if age>1:
        missing += age-1
        first,streak = None,0
    current = age==0 and streak>0
    seconds = int((last-first).total_seconds()) if first else 0
    day = current and streak>=DAY//PERIOD+1 and seconds>=DAY
    return now, {"checks":total,"verified":verified,"unsuccessful":total-verified,
            "missing_slots":missing,"consecutive_checks":streak,"elapsed_seconds":seconds,
            "last_verified_utc":last.isoformat() if last else None,"current_slot_verified":current,
            "supervised_day":day}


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
    index = _Index(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    with watch_inputs(database,poll_log) as market_ok, \
         watch_inputs(journal,log,changed="SUPERVISION_INPUT_CHANGED") as evidence_ok:
        report = snapshot(database,clock=clock,advisory=advisory,poll_log=poll_log,
                          vote_journal=journal,prefix=index)
        votes = report["monitor"]["forward_votes"]
        if votes["status"]!="VERIFIED":
            raise ValueError("UNVERIFIED_VOTE_JOURNAL")
        index.checkpoint()
        index.finish(journal)
        rows = _receipts(log,session,log_sha256)
        now,cadence = _cadence(rows,index,report["source"],clock,log_sha256 is not None)
        stamp = report["monitor"]["latest"]["bar_open_ms"]
        elapsed = int(now*1000)-stamp-INTERVAL_MS
        if elapsed<report["age_ms"]:
            raise ValueError("CLOCK_ROLLBACK")
        health = report["poll_health"]
        requirements = {"cadence":cadence["supervised_day"],
                        "market":health["uninterrupted_day"],"news":health["news_covered_day"]}
        if log_sha256 is None:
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
    del cadence["current_slot_verified"],cadence["supervised_day"]
    return {**result,"scope":"HISTORICAL_ONLY","live_trading_approved":False,
            "archive_coverage":"INCOMPLETE" if outstanding else "DAY_RECORDED",
            "at_close":{**cadence,"decision_id":report["monitor"]["decision_id"],
                        "observations":report["observations"],"backfilled":report["backfilled"],
                        "polls":{key:health[key] for key in (
                            "attempts","failures","duplicates","uninterrupted_bars","uninterrupted_seconds",
                            "news_covered_bars","news_covered_seconds")},
                        "forecast_counts":report["readiness"]["forecast_counts"],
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
    if not args.session.strip() or len(args.session)>128 or not args.session.isprintable():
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
