"""Bounded, read-only supervision checks shared by the monitor and standalone audits."""
from bisect import bisect_right
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.paper_room_checkpoint import SessionPrefix, parse_checkpoint
from agents.paper_room_poll_health import _unique_object
from agents.paper_room_timing import WindowTiming

PERIOD = INTERVAL_MS // 1000
DAY = 86400
VERSION = "PAPER_SUPERVISION_1"
MAX_LINE = 16384


def validate_session(session):
    if not isinstance(session,str) or not session.strip() or len(session)>128 or not session.isprintable():
        raise ValueError("INVALID_SUPERVISION_SESSION")


class ReceiptIndex(SessionPrefix):
    """Keep just the rolling roots and times from a single monitor reconciliation."""

    def __init__(self, previous, supervision_state=None):
        super().__init__(previous)
        self.receipts = SessionPrefix(supervision_state or {})
        self.roots = {"polls":[],"observations":[]}
        self.poll_times = []
        self.latest = []
        self.inserted = 0
        self.last_checked = None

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

    def finish(self, journal, head):
        self.vote_times = []
        self.votes = []
        # The monitor has verified the entire ordered journal and chain.
        # Both reads are covered by the same outer change detector.
        with closing(sqlite3.connect(Path(journal).resolve().as_uri()+"?mode=ro",uri=True)) as db:
            query = "SELECT stamp,recorded,payload FROM votes ORDER BY stamp LIMIT ?"
            for stamp,issued,payload in db.execute(query,(MAX_BARS+1,)):
                self.vote_times.append(datetime.fromisoformat(issued))
                self.votes.append((stamp,sha256(payload.encode()).hexdigest()))
        if not self.votes or head!=(len(self.votes),self.votes[-1][1]):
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
        return stamp,self.vote_times[v-1]


def _receipts(path, session, expected_digest=None, prefix=None):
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
            if prefix is not None:
                prefix.append("supervision",line)
            if expected_digest is not None:
                digest.update(line)
            row = json.loads(line.decode("utf-8"),object_pairs_hook=_unique_object)
            if not isinstance(row,dict) or not isinstance(row.get("session"),str):
                raise ValueError("INVALID_SUPERVISION_ROW")
            if row["session"]==session:
                yield row
        if stream.read(1):
            raise ValueError("TOO_MANY_SUPERVISION_ROWS")
    if prefix is not None:
        prefix.checkpoint()
    if expected_digest is not None and digest.hexdigest()!=expected_digest:
        raise ValueError("SUPERVISION_LOG_MISMATCH")


def reconcile(index, journal, votes, log, session, source, clock, *, log_sha256=None, prefix=None):
    """Verify receipts against an audited book and a watched forecast journal."""
    if votes["status"]!="VERIFIED":
        raise ValueError("UNVERIFIED_VOTE_JOURNAL")
    # The live monitor publishes its new vote head only after all file
    # watches pass. Compare against this replay without advancing that pin.
    complete = index.checkpoint()
    complete["votes"] = votes["recorded"],votes["head_sha256"]
    index.finish(journal,complete["votes"])
    rows = _receipts(log,session,log_sha256,prefix)
    return _cadence(rows,index,source,clock,complete,log_sha256 is not None)


def _cadence(rows, index, source, clock, complete, terminal=False):
    first = last = previous = None
    timing = WindowTiming("close_to_issue_us","issue_to_check_us")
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
        stamp,issued = index.verify(row,checked,source)
        timing.add(stamp,issued,checked)
        verified += 1
        streak += 1
        first = first or checked
        last = checked
    if not total:
        raise ValueError("NO_SUPERVISION_RECEIPTS")
    now = clock()
    if checked.timestamp()>now:
        raise ValueError("INVALID_SUPERVISION_CLOCK")
    # A later retry can leave the verified cadence intact while changing
    # the exact inputs an operator would archive. Use one test for both.
    tail_verified = current and parse_checkpoint(row["checkpoint"])==complete
    if terminal:
        if not tail_verified:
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
    # A failed check also consumes its slot when a writer restarts.
    index.last_checked = checked
    return now, {"checks":total,"verified":verified,"unsuccessful":total-verified,
            "check_timing":timing.report(),
            "missing_slots":missing,"consecutive_checks":streak,"elapsed_seconds":seconds,
            "last_verified_utc":last.isoformat() if last else None,"current_slot_verified":current,
            "supervised_day":day,"tail_verified":tail_verified}
