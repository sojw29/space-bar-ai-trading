"""Record current advisory votes separately from the observer and score them later."""
import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS, read_history
from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, label
from agents.paper_room_audit import audit
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, parse_checkpoint
from agents.paper_room_daily import DAY_MS, DailyModels, load_advisory
from agents.paper_room_delayed import compare
from agents.paper_room_observer import encode, file_identity, utc_now
from agents.paper_room_minutes import minutes, verify_discussion

MAX_AGE_MS = DAY_MS
MAX_RECORDS = MAX_AGE_MS // INTERVAL_MS
VERSION = "PAPER_FORWARD_VOTES_1"


def _opinion(advisory, evidence, i):
    history, steps, receipts = evidence
    if i not in receipts:
        raise ValueError("NO_DIRECT_OBSERVATION")
    meeting = steps[i-LOOKBACK+1]["meeting"]
    try:
        opinion = advisory.review(history[:i+1], meeting)
        if opinion["status"] == "OBSERVATION_ONLY":
            verify_discussion(history[i-LOOKBACK+1:i+1],meeting,opinion["discussion"])
    except (RuntimeError, ArithmeticError, AttributeError, IndexError, KeyError, TypeError, OSError) as exc:
        raise ValueError("INVALID_MODEL_REVIEW") from exc
    if opinion["status"] != "OBSERVATION_ONLY" or opinion["used_for_book"] is not False:
        raise ValueError("ADVISORY_NOT_CURRENT")
    return opinion["discussion"]


def _payload(evidence, i, source, recorded, discussion, previous):
    history, _, receipts = evidence
    observed, digest = receipts[i]
    stamp = history[i]["timestamp_ms"]
    if (recorded.tzinfo is None or recorded < observed
            or recorded.timestamp()*1000 >= stamp + 2*INTERVAL_MS):
        raise ValueError("OUTSIDE_FORECAST_WINDOW")
    return encode({"version":VERSION, "source":source, "symbol":"BTCUSDT", "bar_open_ms":stamp,
                   "observation_sha256":digest,"recorded_utc":recorded.astimezone(timezone.utc).isoformat(),
                   "previous_sha256":previous,"discussion":discussion,"paper_only":True,
                   "orders_enabled":False,"used_for_book":False})


def _verify(db, report, advisory, now, prior_head=None, *, capacity=MAX_RECORDS):
    if now.tzinfo is None or now < datetime.fromisoformat(report["poll_health"]["last_poll_utc"]):
        raise ValueError("FORECAST_CLOCK_ROLLBACK")
    evidence = report["_evidence"]
    history, _, receipts = evidence
    head = db.execute("SELECT n,digest FROM vote_head WHERE id=1").fetchone()
    if head is None or not 0 <= head[0] <= capacity:
        raise ValueError("INVALID_VOTE_HEAD")
    if prior_head is not None and head[0] < prior_head[0]:
        raise ValueError("VOTE_HISTORY_SHORTENED")
    votes = {}
    previous = ""
    for stamp, recorded, payload in db.execute("SELECT stamp,recorded,payload FROM votes ORDER BY stamp"):
        i, remainder = divmod(stamp-history[0]["timestamp_ms"], INTERVAL_MS)
        issued = datetime.fromisoformat(recorded)
        if (len(votes) >= capacity or remainder or i not in receipts
                or issued.tzinfo is None or issued > now):
            raise ValueError("INVALID_VOTE_RECORD")
        # A later same-bar retry must not legitimize a forecast issued while
        # the latest poll was a failure. Break equal times by log order.
        timeline = report["_poll_timeline"]
        active = bisect_right(timeline,issued,key=lambda poll:poll[0]) - 1
        if active < 0 or not timeline[active][1]:
            raise ValueError("FAILED_POLL_AT_ISSUANCE")
        discussion = _opinion(advisory, evidence, i)
        expected = _payload(evidence,i,report["source"],issued,discussion,previous)
        if expected != payload:
            raise ValueError("VOTE_MISMATCH")
        previous = sha256(payload.encode()).hexdigest()
        votes[i] = (issued,json.loads(payload)["discussion"])
        if prior_head is not None and len(votes) == prior_head[0] and previous != prior_head[1]:
            raise ValueError("VOTE_HISTORY_CHANGED")
    if head != (len(votes),previous):
        raise ValueError("INCOMPLETE_VOTE_JOURNAL")
    return votes, previous


def record(database, poll_log, journal, advisory, *, clock=utc_now, prefix=None):
    """Only the latest successfully observed bar may receive one forecast."""
    if Path(journal).exists() and any(Path(journal).samefile(path) for path in (database,poll_log)):
        raise ValueError("JOURNAL_PATH_COLLISION")
    book, log = Path(database), Path(poll_log)
    identities = file_identity(book), file_identity(log)
    uri = book.resolve().as_uri()+"?mode=ro"
    # Keep this connection outside a transaction. Public data collection
    # must remain free to commit during model inference and journal replay.
    with closing(sqlite3.connect(uri,uri=True,timeout=0)) as observer:
        version = observer.execute("PRAGMA data_version").fetchone()

        def ensure_current():
            if (observer.execute("PRAGMA data_version").fetchone() != version
                    or (file_identity(book),file_identity(log)) != identities):
                raise ValueError("FORECAST_INPUT_CHANGED")

        return _record(book,log,journal,advisory,clock,prefix,ensure_current)


def _record(database,poll_log,journal,advisory,clock,prefix,ensure_current):
    report = audit(database, poll_log=poll_log, with_evidence=True, prefix=prefix)
    prior = prefix.checkpoint().get("votes") if prefix is not None else None
    health = report["poll_health"]
    if health["market_status"] != "OK":
        raise ValueError("FAILED_MARKET_POLL")
    evidence = report["_evidence"]
    history, _, _ = evidence
    i = len(history)-1
    stamp = history[i]["timestamp_ms"]
    daily = isinstance(advisory, DailyModels)
    if daily:
        advisory = advisory.bind(history)
    discussion = _opinion(advisory, evidence, i)
    ensure_current()
    if Path(journal).is_symlink():
        raise ValueError("INVALID_JOURNAL_PATH")
    # A missing pinned journal must never be replaced with a fresh empty file.
    target = Path(journal).resolve().as_uri()+"?mode=rw" if prior else journal
    with closing(sqlite3.connect(target,timeout=3,uri=bool(prior))) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            db.execute("CREATE TABLE votes (stamp INTEGER PRIMARY KEY, recorded TEXT NOT NULL, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE vote_head (id INTEGER PRIMARY KEY, n INTEGER NOT NULL, digest TEXT NOT NULL)")
            db.execute("INSERT INTO vote_head VALUES (1,0,'')")
        capacity = MAX_BARS - LOOKBACK + 1 if daily else MAX_RECORDS
        votes, previous = _verify(db,report,advisory,clock(),prior,capacity=capacity)
        issued = clock()
        if issued.tzinfo is None or issued < datetime.fromisoformat(health["last_poll_utc"]):
            raise ValueError("FORECAST_CLOCK_ROLLBACK")
        payload = _payload(evidence,i,report["source"],issued,discussion,previous)
        if i in votes:
            ensure_current()
            if prefix is not None:
                prefix.vote_head = len(votes),previous
            return False
        if len(votes) >= capacity:
            raise ValueError("VOTE_JOURNAL_FULL")
        db.execute("INSERT INTO votes VALUES (?,?,?)", (stamp,issued.isoformat(),payload))
        head = len(votes)+1,sha256(payload.encode()).hexdigest()
        db.execute("UPDATE vote_head SET n=?, digest=? WHERE id=1",head)
        # Abort if acquiring the lock, inference or writing crossed the entry open.
        finished = clock()
        if finished < issued or finished.timestamp()*1000 >= stamp+2*INTERVAL_MS:
            raise ValueError("LATE_FORECAST_WRITE")
        ensure_current()
        # File checks can themselves span a boundary, even with zero busy timeout.
        checked = clock()
        if checked < finished or checked.timestamp()*1000 >= stamp+2*INTERVAL_MS:
            raise ValueError("LATE_FORECAST_WRITE")
    if prefix is not None:
        prefix.vote_head = head
    return True


def _window(history, i, record):
    issued, discussion = record
    stamp = history[i]["timestamp_ms"]
    return {"signal_ms":stamp, "recorded_utc":issued.isoformat(),
            "start_ms":stamp+2*INTERVAL_MS, "end_ms":stamp+(1+EXIT_OFFSET)*INTERVAL_MS,
            "available_after_ms":stamp+(2+EXIT_OFFSET)*INTERVAL_MS,
            "training_sha256":discussion["training_sha256"]}


def _scores(stats):
    count = stats["scored"]
    paired = count and stats["paired"] == count
    return {"scored":count, "directional":stats["directional"],
            "correct_direction":stats["correct_direction"],
            "brier":stats["loss"]/count if count else None,
            "frequency_brier":stats["frequency_loss"]/count if paired else None,
            "frequency_minus_model":(stats["frequency_loss"]-stats["loss"])/count if paired else None}


def summarize(report, journal, advisory, now, *, prior_head=None):
    """Read only. Never generate records for missed bars or modify a stored vote."""
    history, _, receipts = report["_evidence"]
    daily = isinstance(advisory, DailyModels)
    if daily:
        advisory = advisory.bind(history)
    capacity = MAX_BARS - LOOKBACK + 1 if daily else MAX_RECORDS
    uri = Path(journal).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        votes, head = _verify(db,report,advisory,now,prior_head,capacity=capacity)
    if not votes:
        raise ValueError("EMPTY_VOTE_JOURNAL")
    first, last = min(votes), max(votes)
    active = advisory.active if daily else advisory.panel
    cutoff = (advisory.cutoff + len(advisory.panels)*DAY_MS if daily
              else advisory.tail[-1]["timestamp_ms"]+MAX_AGE_MS)
    active_records = sum(v[1]["training_sha256"] == active.training_sha256 for v in votes.values())
    limit = min(len(history)-1,(cutoff-history[0]["timestamp_ms"])//INTERVAL_MS)
    outcomes = Counter()
    totals = {name: Counter() for name in FEATURES}
    references = getattr(advisory,"references",None)
    last_outcome = next_outcome = None
    classes = Counter()
    # Anchor once at the first record. Missing records cannot shift the scoring grid.
    for i in range(first,limit+1,EXIT_OFFSET):
        if i not in votes:
            open_ms = history[i]["timestamp_ms"]
            if i == len(history)-1 and now.timestamp()*1000 < open_ms + 2*INTERVAL_MS:
                outcomes["awaiting_record"] += 1
            else:
                outcomes["missing"] += 1
            continue
        # The next open i+1 already passed at issuance. Start at i+2.
        end = i+1+EXIT_OFFSET
        if end >= len(history):
            outcomes["pending"] += 1
            if next_outcome is None:
                next_outcome = _window(history,i,votes[i])
            continue
        if not all(j in receipts for j in range(i,end+1)):
            outcomes["gap"] += 1
            continue
        target = label(history,i+1)
        outcomes["matured"] += 1
        classes[target] += 1
        last_outcome = _window(history,i,votes[i])
        last_outcome.update(target=target, observed_utc=receipts[end][0].isoformat(),
                            move_pct=100*(history[end]["open"]/history[i+2]["open"]-1),
                            decisions={v["agent"]:v["decision"] for v in votes[i][1]["votes"]})
        if references is not None:
            # Select the seed in force when the opinion was recorded. A
            # later refit may include the outcome and cannot serve as a control.
            reference = references[last_outcome["training_sha256"]]
            frequency_loss = sum((p-int(k == target))**2 for k,p in zip(CLASSES,reference,strict=True))
        if votes[i][1]["training_sha256"] == active.training_sha256:
            outcomes["active_matured"] += 1
        for vote in votes[i][1]["votes"]:
            probabilities = vote["probabilities"]
            if probabilities is None:
                continue
            stats = totals[vote["agent"]]
            stats["scored"] += 1
            if references is not None:
                stats["paired"] += 1
                stats["frequency_loss"] += frequency_loss
            stats["loss"] += sum((probabilities[k]-int(k==target))**2 for k in CLASSES)
            if vote["decision"] != "WAIT":
                stats["directional"] += 1
                stats["correct_direction"] += int(vote["decision"] == target)
    agents = {name:_scores(stats) for name,stats in totals.items()}
    return {"status":"VERIFIED","recorded":len(votes),"latest_record_utc":votes[last][0].isoformat(),
            "last_meeting":minutes(report["_evidence"],last,votes[last]),
            "head_sha256":head, "training_sha256":active.training_sha256,
            "daily_fits":len(advisory.panels) if daily else None,
            "delayed":compare(report["_evidence"],votes,now),
            "last_outcome":last_outcome, "next_outcome":next_outcome,
            "class_counts":{k:classes[k] for k in CLASSES},
            "reference":"TRAINING_DELAYED_FREQUENCY" if references is not None else None,
            "active_records":active_records, "active_matured":outcomes["active_matured"],
            "latest_bar_open_ms":history[last]["timestamp_ms"], "expired":limit<len(history)-1,
            "awaiting_record":outcomes["awaiting_record"],
            "matured":outcomes["matured"], "pending":outcomes["pending"], "gap":outcomes["gap"],
            "missing":outcomes["missing"], "agents":agents,
            "orders_enabled":False,"used_for_book":False,"validated_edge":False}


def inspect(database, poll_log, journal, advisory, *, clock=utc_now, checkpoint=None):
    prefix = SessionPrefix(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    report = audit(database, poll_log=poll_log, with_evidence=True, prefix=prefix)
    result = summarize(report,journal,advisory,clock(),prior_head=prefix.vote_head)
    prefix.vote_head = result["recorded"],result["head_sha256"]
    result["checkpoint"] = encode_checkpoint(prefix.checkpoint())
    return result


def main():
    parser = argparse.ArgumentParser(description="Local shadow forecasts, no market requests")
    parser.add_argument("mode",choices=("record","inspect"))
    parser.add_argument("database",type=Path)
    parser.add_argument("poll_log",type=Path)
    parser.add_argument("journal",type=Path)
    parser.add_argument("training_btc",type=Path)
    parser.add_argument("--samples",type=int,default=1)
    parser.add_argument("--daily-refit",action="store_true",help="Refit on the last seven completed days at each expiry")
    parser.add_argument("--expect-checkpoint",help="Require a previously verified paper session prefix")
    args = parser.parse_args()
    if not 1 <= args.samples <= MAX_RECORDS or (args.mode=="inspect" and args.samples!=1):
        parser.error("Invalid sample count")
    advisory = load_advisory(read_history(args.training_btc),args.daily_refit)
    inputs = (args.database,args.poll_log,args.journal,advisory)
    if args.mode == "inspect":
        print(encode(inspect(*inputs,checkpoint=args.expect_checkpoint)))
        return 0
    previous = parse_checkpoint(args.expect_checkpoint) if args.expect_checkpoint is not None else {}
    failed = False
    for index in range(args.samples):
        if index:
            time.sleep(300 - time.time()%300 + 60)
        try:
            prefix = SessionPrefix(previous)
            inserted = record(*inputs,prefix=prefix)
            previous = prefix.checkpoint()
            event = {"inserted":inserted,"status":"RECORDED" if inserted else "DUPLICATE",
                     "checkpoint":encode_checkpoint(previous)}
        except (ValueError,sqlite3.Error,OSError,KeyError,TypeError,IndexError,OverflowError):
            event = {"inserted":False,"status":"UNVERIFIED"}
            failed = True
        print(encode({**event,"checked_utc":utc_now().isoformat(),"orders_enabled":False}),flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
