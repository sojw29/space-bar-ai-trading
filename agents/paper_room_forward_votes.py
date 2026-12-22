"""Record current advisory votes separately from the observer and score them later."""
import argparse
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS, read_history
from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, label
from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_checkpoint import SessionPrefix, encode_checkpoint, parse_checkpoint
from agents.paper_room_contributions import Contributions
from agents.paper_room_daily import DAY_MS, DailyModels, _DailyReview, load_advisory
from agents.paper_room_workers import isolated
from agents.paper_room_delayed import compare
from agents.paper_room_observer import encode, utc_now
from agents.paper_room_proposal import explain_proposal
from agents.paper_room_scoring import PairedScores, vote_limits
from agents.paper_room_signal_skill import signal_skill
from agents.paper_room_minutes import checked_review, minutes
from agents.paper_room_timing import WindowTiming, slot_ms, wait_for_slot
from agents.paper_room_uncertainty import gain_uncertainty
from agents.paper_room_vote_bounds import joint_vote_limits

MAX_AGE_MS = DAY_MS
MAX_RECORDS = MAX_AGE_MS // INTERVAL_MS
VERSION = "PAPER_FORWARD_VOTES_1"
RECORD_OFFSET = 60
POLL_WAIT = timedelta(seconds=10)
LOCK_TIMEOUT = 3


class _AwaitingPoll(ValueError):
    """The verified book still ends exactly one slot before the requested signal."""


def _opinion(advisory, evidence, i):
    history, steps, receipts = evidence
    if i not in receipts:
        raise ValueError("NO_DIRECT_OBSERVATION")
    meeting = steps[i-LOOKBACK+1]["meeting"]
    try:
        opinion = checked_review(advisory,history,i,meeting)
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


def record(database, poll_log, journal, advisory, *, clock=utc_now, prefix=None,
           isolate_traders=False, expected_signal_ms=None):
    """Only the latest successfully observed bar may receive one forecast."""
    if Path(journal).exists() and any(Path(journal).samefile(path) for path in (database,poll_log)):
        raise ValueError("JOURNAL_PATH_COLLISION")
    book, log = Path(database), Path(poll_log)
    with watch_inputs(book,log,changed="FORECAST_INPUT_CHANGED") as ensure_current:
        return _record(book,log,journal,advisory,clock,prefix,ensure_current,isolate_traders,expected_signal_ms)


def _record(database,poll_log,journal,advisory,clock,prefix,ensure_current,isolate_traders,expected_signal_ms):
    report = audit(database, poll_log=poll_log, with_evidence=True, prefix=prefix)
    prior = prefix.checkpoint().get("votes") if prefix is not None else None
    health = report["poll_health"]
    if health["market_status"] != "OK":
        raise ValueError("FAILED_MARKET_POLL")
    evidence = report["_evidence"]
    history, _, _ = evidence
    i = len(history)-1
    stamp = history[i]["timestamp_ms"]
    if expected_signal_ms is not None and stamp != expected_signal_ms:
        if stamp == expected_signal_ms-INTERVAL_MS:
            ensure_current()
            raise _AwaitingPoll("OUTSIDE_FORECAST_WINDOW")
        raise ValueError("OUTSIDE_FORECAST_WINDOW")
    daily = isinstance(advisory, DailyModels)
    if isolate_traders:
        advisory = isolated(advisory,history)
    elif daily:
        advisory = advisory.bind(history)
    discussion = _opinion(advisory, evidence, i)
    ensure_current()
    if Path(journal).is_symlink():
        raise ValueError("INVALID_JOURNAL_PATH")
    # A missing pinned journal must never be replaced with a fresh empty file.
    target = Path(journal).resolve().as_uri()+"?mode=rw" if prior else journal
    with closing(sqlite3.connect(target,timeout=LOCK_TIMEOUT,uri=bool(prior))) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            db.execute("CREATE TABLE votes (stamp INTEGER PRIMARY KEY, recorded TEXT NOT NULL, payload TEXT NOT NULL)")
            db.execute("CREATE TABLE vote_head (id INTEGER PRIMARY KEY, n INTEGER NOT NULL, digest TEXT NOT NULL)")
            db.execute("INSERT INTO vote_head VALUES (1,0,'')")
        capacity = MAX_BARS - LOOKBACK + 1 if daily else MAX_RECORDS
        verified = clock()
        votes, previous = _verify(db,report,advisory,verified,prior,capacity=capacity)
        issued = clock()
        if issued.tzinfo is None or issued < verified:
            raise ValueError("FORECAST_CLOCK_ROLLBACK")
        payload = _payload(evidence,i,report["source"],issued,discussion,previous)
        inserted = i not in votes
        deadline = stamp + 2*INTERVAL_MS
        if inserted:
            if len(votes) >= capacity:
                raise ValueError("VOTE_JOURNAL_FULL")
            db.execute("INSERT INTO votes VALUES (?,?,?)", (stamp,issued.isoformat(),payload))
            head = len(votes)+1,sha256(payload.encode()).hexdigest()
            db.execute("UPDATE vote_head SET n=?, digest=? WHERE id=1",head)
            finished = _write_time(clock,issued,deadline)
        else:
            head = len(votes),previous
            finished = issued
        _commit_vote(db,ensure_current,clock,finished,deadline)
    if prefix is not None:
        prefix.vote_head = head
    return inserted


def _write_time(clock, previous, deadline):
    checked = clock()
    if checked.tzinfo is None or checked < previous or checked.timestamp()*1000 >= deadline:
        raise ValueError("LATE_FORECAST_WRITE")
    return checked


def _commit_vote(db, ensure_current, clock, previous, deadline):
    # BEGIN IMMEDIATE allows readers. Never let SQLite wait for them after
    # our last check without revalidating the same transaction and issue time.
    db.execute("PRAGMA busy_timeout=0")
    limit = time.monotonic() + LOCK_TIMEOUT
    while True:
        ensure_current()
        previous = _write_time(clock,previous,deadline)
        try:
            db.commit()
            return
        except sqlite3.OperationalError as exc:
            if getattr(exc,"sqlite_errorcode",None) != sqlite3.SQLITE_BUSY or not db.in_transaction:
                raise
            remaining = limit - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.025,remaining))


def _window(history, i, record):
    issued, discussion = record
    stamp = history[i]["timestamp_ms"]
    return {"signal_ms":stamp, "recorded_utc":issued.isoformat(),
            "start_ms":stamp+2*INTERVAL_MS, "end_ms":stamp+(1+EXIT_OFFSET)*INTERVAL_MS,
            "available_after_ms":stamp+(2+EXIT_OFFSET)*INTERVAL_MS,
            "training_sha256":discussion["training_sha256"]}


def settle_recording_window(summary, bar_open_ms, finished_ms):
    """Close a still-empty final slot at the same instant used for market freshness."""
    if finished_ms < bar_open_ms + 2*INTERVAL_MS:
        return
    # Only the latest bar can be awaiting a record. It belongs to the
    # every-bar comparison but may fall outside the seven-bar score grid.
    # Pending outcomes already have votes and still require actual prices.
    for scope in (summary,*summary["fit_scores"]):
        scope["missing"] += scope["awaiting_record"]
        scope["awaiting_record"] = 0
    delayed = summary["delayed"]
    delayed["missing_records"] += delayed["awaiting_record"]
    delayed["awaiting_record"] = 0


def summarize(report, journal, advisory, now, *, prior_head=None, finish_clock=None, records=None):
    """Read only. Never generate records for missed bars or modify a stored vote."""
    if not Path(journal).exists():
        raise sqlite3.OperationalError("MISSING_VOTE_JOURNAL")
    with watch_inputs(journal,changed="VOTE_INPUT_CHANGED") as ensure_current:
        result = _summarize(report,journal,advisory,now,prior_head,records)
        if finish_clock is not None:
            finished = finish_clock()
            if finished.tzinfo is None or finished < now:
                raise ValueError("FORECAST_CLOCK_ROLLBACK")
            last_bar = report["_evidence"][0][-1]
            settle_recording_window(result,last_bar["timestamp_ms"],finished.timestamp()*1000)
        ensure_current()
        return result


class _FitScores:
    """Partition the fixed journal grid by signal fit, including empty periods."""

    def __init__(self, panel, cutoff, references):
        self.digest = panel.training_sha256
        self.cutoff = cutoff
        self.limits = vote_limits(panel)
        self.counts = Counter()
        self.classes = Counter()
        self.scores = PairedScores(references)
        self.contributions = Contributions()
        self.latest_directional = None

    def mature(self, discussion, target):
        if discussion["training_sha256"] != self.digest:
            raise ValueError("FORECAST_FIT_MISMATCH")
        self.counts["matured"] += 1
        self.classes[target] += 1
        self.scores.add(discussion,target)

    def report(self, panel):
        last = explain_proposal(panel,*self.latest_directional) if self.latest_directional else None
        return {"last_proposal":last, "training_sha256":self.digest, "trained_through_ms":self.cutoff,
                "vote_limits":self.limits, "joint_vote_limits":joint_vote_limits(panel),
                **{k:self.counts[k] for k in ("recorded","matured","pending","gap","missing","awaiting_record")},
                "class_counts":{k:self.classes[k] for k in CLASSES}, "agents":self.scores.report(),
                "contributions":self.contributions.report()}


def verified_records(report, journal, advisory, now, prior_head):
    """Return only recorded votes after full model replay. The caller watches the journal."""
    history = report["_evidence"][0]
    daily = isinstance(advisory, (DailyModels,_DailyReview))
    if isinstance(advisory, DailyModels):
        advisory = advisory.bind(history)
    capacity = MAX_BARS - LOOKBACK + 1 if daily else MAX_RECORDS
    uri = Path(journal).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri,uri=True)) as db:
        db.execute("BEGIN")
        votes, head = _verify(db,report,advisory,now,prior_head,capacity=capacity)
    if not votes:
        raise ValueError("EMPTY_VOTE_JOURNAL")
    return advisory,votes,head


def _summarize(report, journal, advisory, now, prior_head, records):
    history, steps, receipts = report["_evidence"]
    advisory,votes,head = verified_records(report,journal,advisory,now,prior_head)
    daily = isinstance(advisory,_DailyReview)
    if records is not None:
        records.update(votes)
    first, last = min(votes), max(votes)
    panels = advisory.panels if daily else (advisory.panel,)
    start = advisory.cutoff if daily else advisory.tail[-1]["timestamp_ms"]
    cutoff = start + len(panels)*DAY_MS
    limit = min(len(history)-1,(cutoff-history[0]["timestamp_ms"])//INTERVAL_MS)
    references = getattr(advisory,"references",None)
    scores = PairedScores(references)
    contributions = Contributions()
    fits = {panel.training_sha256:_FitScores(panel,start+day*DAY_MS,references)
            for day,panel in enumerate(panels)}
    if len(fits) != len(panels):
        raise ValueError("DUPLICATE_FORECAST_FIT")
    timing = WindowTiming("close_to_observation_us","observation_to_issue_us")
    for i,(issued,discussion) in votes.items():
        timing.add(history[i]["timestamp_ms"],receipts[i][0],issued)
        fit = fits[discussion["training_sha256"]]
        fit.counts["recorded"] += 1
        proposal = steps[i-LOOKBACK+1]["meeting"]["verdict"]
        if proposal != "WAIT":
            # Verified votes arrive in bar order. Keep at most one per fit,
            # independent of the delayed scoring schedule and outcome.
            fit.latest_directional = history[i]["timestamp_ms"],issued,proposal,discussion
        fit.contributions.record(proposal,discussion)
        contributions.record(proposal,discussion)
    last_outcome = next_outcome = None
    samples = []
    # Anchor once at the first record. Missing records cannot shift the scoring grid.
    for i in range(first,limit+1,EXIT_OFFSET):
        open_ms = history[i]["timestamp_ms"]
        panel = advisory.panel_for(open_ms) if daily else advisory.panel
        fit = fits[panel.training_sha256]
        if i not in votes:
            if i == len(history)-1 and now.timestamp()*1000 < open_ms + 2*INTERVAL_MS:
                fit.counts["awaiting_record"] += 1
            else:
                fit.counts["missing"] += 1
            continue
        # The next open i+1 already passed at issuance. Start at i+2.
        end = i+1+EXIT_OFFSET
        if end >= len(history):
            fit.counts["pending"] += 1
            if next_outcome is None:
                next_outcome = _window(history,i,votes[i])
            continue
        if not all(j in receipts for j in range(i,end+1)):
            fit.counts["gap"] += 1
            continue
        target = label(history,i+1)
        samples.append((votes[i][0],receipts[end][0],votes[i][1],target))
        fit.mature(votes[i][1],target)
        fit.contributions.score(votes[i][1],target,references)
        contributions.score(votes[i][1],target,references)
        last_outcome = _window(history,i,votes[i])
        last_outcome.update(target=target, observed_utc=receipts[end][0].isoformat(),
                            move_pct=100*(history[end]["open"]/history[i+2]["open"]-1),
                            decisions={v["agent"]:v["decision"] for v in votes[i][1]["votes"]})
        scores.add(votes[i][1],target)
    # Keep pooled scores weighted by individual forecasts. Never average
    # daily means or restart the seven-bar schedule at a fit boundary.
    outcomes = sum((fit.counts for fit in fits.values()),Counter())
    classes = sum((fit.classes for fit in fits.values()),Counter())
    active = fits[panels[-1].training_sha256]
    # Count elapsed targets independently of the number of available votes.
    stop = min(limit+1,len(history)-1-EXIT_OFFSET)
    expected = len(range(first,stop,EXIT_OFFSET))
    fit_scores = [fits[panel.training_sha256].report(panel) for panel in panels]
    latest = next((f["last_proposal"] for f in reversed(fit_scores) if f["last_proposal"]),None)
    return {"status":"VERIFIED","recorded":len(votes),"latest_record_utc":votes[last][0].isoformat(),
            "gain_uncertainty":gain_uncertainty(samples,expected,references),
            "signal_skill":signal_skill(report["_evidence"],votes,limit,references),
            "contributions":contributions.report(),
            "last_meeting":minutes(report["_evidence"],last,votes[last]),
            "forecast_timing":timing.report(),
            "head_sha256":head, "training_sha256":active.digest,
            "last_proposal":latest, "fit_scores":fit_scores,
            "daily_fits":len(advisory.panels) if daily else None,
            "delayed":compare(report["_evidence"],votes,now),
            "last_outcome":last_outcome, "next_outcome":next_outcome,
            "class_counts":{k:classes[k] for k in CLASSES},
            "reference":"TRAINING_DELAYED_FREQUENCY" if references is not None else None,
            "active_records":active.counts["recorded"], "active_matured":active.counts["matured"],
            "latest_bar_open_ms":history[last]["timestamp_ms"], "expired":limit<len(history)-1,
            "awaiting_record":outcomes["awaiting_record"],
            "matured":outcomes["matured"], "pending":outcomes["pending"], "gap":outcomes["gap"],
            "missing":outcomes["missing"], "agents":scores.report(),
            "orders_enabled":False,"used_for_book":False,"validated_edge":False}


def inspect(database, poll_log, journal, advisory, *, clock=utc_now, checkpoint=None, isolate_traders=False):
    prefix = SessionPrefix(parse_checkpoint(checkpoint) if checkpoint is not None else {})
    with watch_inputs(database,poll_log) as ensure_current:
        report = audit(database, poll_log=poll_log, with_evidence=True, prefix=prefix)
        if isolate_traders:
            advisory = isolated(advisory,report["_evidence"][0])
        result = summarize(report,journal,advisory,clock(),prior_head=prefix.vote_head,finish_clock=clock)
        ensure_current()
    prefix.vote_head = result["recorded"],result["head_sha256"]
    result["checkpoint"] = encode_checkpoint(prefix.checkpoint())
    return result


def _sample(inputs, previous, started, *, isolate_traders, wait_for_poll):
    """Bind even a delayed second read to the original candle and trusted prefix."""
    slot = slot_ms(started)
    baseline = previous
    last = started

    def checked_clock():
        nonlocal last
        now = utc_now()
        if now.tzinfo is None or now < last:
            raise ValueError("FORECAST_CLOCK_ROLLBACK")
        last = now
        return now

    event = {"inserted":False,"status":"UNVERIFIED"}
    for attempt in range(2):
        try:
            prefix = SessionPrefix(baseline)
            inserted = record(*inputs,clock=checked_clock,prefix=prefix,isolate_traders=isolate_traders,
                              expected_signal_ms=slot-INTERVAL_MS)
            verified = prefix.checkpoint()
            event.update(inserted=inserted,status="RECORDED" if inserted else "DUPLICATE",
                         checkpoint=encode_checkpoint(verified))
            return event,verified
        except _AwaitingPoll:
            if attempt or not wait_for_poll:
                break
            # Preserve even the previously unpinned observer prefix across the wait.
            baseline = prefix.checkpoint()
            before = utc_now()
            if before.tzinfo is None or before < started or slot_ms(before+POLL_WAIT) != slot:
                break
            time.sleep(POLL_WAIT.total_seconds())
            event["waited_for_poll"] = True
            last = utc_now()
            if last.tzinfo is None or last < before+POLL_WAIT or slot_ms(last) != slot:
                break
        except (ValueError,sqlite3.Error,OSError,KeyError,TypeError,IndexError,OverflowError):
            break
    return event,previous


def main():
    parser = argparse.ArgumentParser(description="Local shadow forecasts, no market requests")
    parser.add_argument("mode",choices=("record","inspect"))
    parser.add_argument("database",type=Path)
    parser.add_argument("poll_log",type=Path)
    parser.add_argument("journal",type=Path)
    parser.add_argument("training_btc",type=Path)
    parser.add_argument("--samples",type=int,default=1)
    parser.add_argument("--wait-for-poll",action="store_true",
                        help="Recheck a one-slot-late local observation once after ten seconds")
    parser.add_argument("--isolate-traders",action="store_true",help="Run each local trader prediction batch in a separate process")
    parser.add_argument("--daily-refit",action="store_true",help="Refit on the last seven completed days at each expiry")
    parser.add_argument("--expect-checkpoint",help="Require a previously verified paper session prefix")
    args = parser.parse_args()
    if not 1 <= args.samples <= MAX_RECORDS or (args.mode=="inspect" and (args.samples!=1 or args.wait_for_poll)):
        parser.error("Invalid recording options")
    advisory = load_advisory(read_history(args.training_btc),args.daily_refit)
    inputs = (args.database,args.poll_log,args.journal,advisory)
    if args.mode == "inspect":
        print(encode(inspect(*inputs,checkpoint=args.expect_checkpoint,isolate_traders=args.isolate_traders)))
        return 0
    previous = parse_checkpoint(args.expect_checkpoint) if args.expect_checkpoint is not None else {}
    failed = False
    started = None
    for _ in range(args.samples):
        started = utc_now() if started is None else wait_for_slot(started,RECORD_OFFSET,utc_now,time.sleep)
        event,previous = _sample(inputs,previous,started,isolate_traders=args.isolate_traders,
                                wait_for_poll=args.wait_for_poll)
        failed |= event["status"]=="UNVERIFIED"
        print(encode({**event,"checked_utc":utc_now().isoformat(),"orders_enabled":False}),flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
