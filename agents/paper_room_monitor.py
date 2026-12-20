"""Private, loopback-only view of an audited paper observer session."""
import argparse
import csv
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import sqlite3
from threading import Event, Lock
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history
from agents.paper_room_daily import DailyModels, load_advisory
from agents.paper_room_refits import MonitorDaily
from agents.paper_room import LOOKBACK
from agents.paper_room_audit import add_opinion, audit, watch_inputs
from agents.paper_room_workers import isolated
from agents.paper_room_checks import assess
from agents.paper_room_checkpoint import (
    SessionPrefix as _SessionPrefix, encode_checkpoint, parse_checkpoint,
    encode_reference_checkpoint, parse_reference_checkpoint,
    encode_supervision_checkpoint, parse_supervision_checkpoint,
)
from agents.paper_room_storage import recovery_capacity
from agents.paper_room_monitor_state import MonitorState
from agents.paper_room_trial import score
from agents.paper_room_observer import encode, file_identity
from agents.paper_room_peer_read import start_peer_read
from agents.paper_room_receipts import ReceiptIndex, reconcile, validate_session
from agents.paper_room_forward_votes import settle_recording_window, summarize, verified_records
from agents.paper_room_venues import cross_check, recorded_panels, shared_day

ASSETS = Path(__file__).with_name("paper_monitor")
ROUTES = {
    "/": ("index.html", "text/html"),
    "/room.css": ("room.css", "text/css"),
    "/room.js": ("room.js", "text/javascript"),
}


def _validate_supervision(supervision, journal):
    if supervision is not None:
        if journal is None:
            raise ValueError("SUPERVISION_REQUIRES_JOURNAL")
        _,session = supervision
        validate_session(session)


def _supervision_state(supervision, checkpoint):
    if checkpoint is None:
        return {}
    if supervision is None:
        raise ValueError("CHECKPOINT_REQUIRES_SUPERVISION")
    return parse_supervision_checkpoint(checkpoint,supervision[1])


def snapshot(database, clock=time.time, advisory=None, poll_log=None, vote_journal=None, trial=None,
             *, prefix=None, reference=None, reference_prefix=None, isolate_traders=False,
             supervision=None, reference_panel=None, _final_clock=None, _freshness_ms=None):
    if reference_panel is not None and (reference is None or vote_journal is None):
        raise ValueError("REFERENCE_PANEL_REQUIRES_BOTH_BOOKS")
    _validate_supervision(supervision,vote_journal)
    if supervision is not None:
        if prefix is None:
            prefix = ReceiptIndex({})
        elif not isinstance(prefix,ReceiptIndex):
            raise ValueError("SUPERVISION_REQUIRES_RECEIPT_INDEX")
    if isolate_traders and advisory is None:
        raise ValueError("MISSING_TRADER_MODELS")
    if vote_journal is not None and (advisory is None or poll_log is None):
        raise ValueError("MISSING_VOTE_INPUTS")
    if reference is not None and poll_log is None:
        raise ValueError("REFERENCE_REQUIRES_POLL_LOG")
    if type(advisory) is DailyModels:
        advisory = MonitorDaily(advisory.seed)
    with watch_inputs(database,poll_log) as ensure_current, ExitStack() as reads:
        report = _snapshot(database,clock,clock if _final_clock is None else _final_clock,
                           advisory,poll_log,vote_journal,trial,prefix,
                           reference,reference_prefix,reads,isolate_traders,supervision,reference_panel,_freshness_ms)
        ensure_current()
    if prefix is not None and vote_journal is not None:
        votes = report["monitor"]["forward_votes"]
        if votes["status"] == "VERIFIED":
            prefix.vote_head = votes["recorded"], votes["head_sha256"]
    return report


def _snapshot(database, clock, final_clock, advisory, poll_log, vote_journal, trial, prefix,
              reference, reference_prefix, reads, isolate_traders, supervision, reference_panel, freshness_ms):
    identity = None
    if supervision is not None:
        path,session = supervision
        log = Path(path)
        try:
            identity = file_identity(log)
        except (OSError,ValueError):
            pass
    news_window = {} if reference is not None else None
    job = start_peer_read(reads,poll_log,reference) if reference is not None else None
    report = audit(database, with_monitor=True, advisory=None if isolate_traders else advisory,
                   poll_log=poll_log, prefix=prefix, news_window=news_window,
                   with_evidence=isolate_traders or vote_journal is not None or reference is not None)
    if isolate_traders:
        history, steps, receipts = report["_evidence"]
        try:
            advisory = isolated(advisory,history)
        except (ValueError, ArithmeticError, TypeError, IndexError, KeyError, RuntimeError, AttributeError, OSError):
            advisory = None
            report["monitor"]["advisory"] = {"status":"MODEL_UNAVAILABLE","used_for_book":False}
        else:
            add_opinion(report["monitor"],history,steps,{i-LOOKBACK+1 for i in receipts},advisory)
    now = clock() if "_evidence" in report else final_clock()
    close_ms = report["monitor"]["latest"]["bar_open_ms"] + INTERVAL_MS
    health = report.get("poll_health", {})
    if now < datetime.fromisoformat(health.get("last_poll_utc",report["latest_utc"])).timestamp():
        raise ValueError("CLOCK_ROLLBACK")
    recorded = {} if reference_panel is not None else None
    if vote_journal is not None:
        try:
            if advisory is None:
                raise ValueError("MODEL_UNAVAILABLE")
            check_votes = reads.enter_context(watch_inputs(vote_journal,changed="VOTE_INPUT_CHANGED"))
            votes = summarize(report, vote_journal, advisory, datetime.fromtimestamp(now,timezone.utc),
                              prior_head=prefix.vote_head if prefix else None,records=recorded)
        except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                ArithmeticError, AttributeError, OSError, RecursionError):
            votes = {"status":"UNVERIFIED"}
        report["monitor"]["forward_votes"] = votes
    panel_result = None
    if reference is not None:
        peer = {} if reference_panel is not None else None
        try:
            check_peer = reads.enter_context(watch_inputs(*reference))
            comparison = cross_check(report,reference,now,reference_prefix,news_window,peer,job)
        except (sqlite3.Error, ValueError, OSError):
            comparison = {"status":"UNVERIFIED","used_for_decisions":False,"orders_enabled":False}
        if reference_panel is not None and comparison["status"]=="PAIRED" and votes["status"]=="VERIFIED":
            journal,model = reference_panel
            try:
                check_panel = reads.enter_context(watch_inputs(journal,changed="REFERENCE_VOTES_CHANGED"))
                if type(model) is DailyModels:
                    model = MonitorDaily(model.seed)
                if isolate_traders:
                    model = isolated(model,peer["_evidence"][0])
                _,peer_votes,head = verified_records(peer,journal,model,datetime.fromtimestamp(now,timezone.utc),
                                                    reference_prefix.vote_head if reference_prefix else None)
                day = shared_day(report,recorded,peer,peer_votes)
                panel_result = recorded_panels(comparison,report,recorded,peer,peer_votes)
                panel_result["shared_day"] = day
            except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                    ArithmeticError, AttributeError, OSError, RuntimeError):
                panel_result = None
    cadence = None
    finished = None
    if identity is not None and votes["status"]=="VERIFIED":
        def finish_clock():
            # A receipt later than this reading can invalidate cadence.
            # Keep the reading so a second clock call cannot mask rollback.
            nonlocal finished
            finished = final_clock()
            return finished

        try:
            _,cadence = reconcile(prefix,vote_journal,votes,log,session,report["source"],
                                  finish_clock,prefix=prefix.receipts)
        except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                ArithmeticError, AttributeError, OSError, RecursionError):
            cadence = None
    if "_evidence" in report:
        del report["_evidence"]
        report.pop("_poll_timeline",None)
        # Journal replay or a second audit may span a bar boundary.
        if finished is None:
            finished = final_clock()
        if finished < now:
            raise ValueError("CLOCK_ROLLBACK")
        now = finished
    report["age_ms"] = int(now*1000) - close_ms
    # Elapsed time may expire a decision. Only wall time can validate
    # observations, votes or supervision receipts and close issuance slots.
    age = report["age_ms"]
    if freshness_ms is not None:
        age = freshness_ms(int(now*1000)) - close_ms
        report["freshness_age_ms"] = age
    report["stale"] = age >= INTERVAL_MS or health.get("market_status") == "FAILED"
    if vote_journal is not None and votes["status"]=="VERIFIED":
        settle_recording_window(votes,report["monitor"]["latest"]["bar_open_ms"],int(now*1000))
    report["readiness"] = assess(report,trial)
    # A long reference replay can overlap a new forecast, and either
    # optional input can change after its own audit. Keep these read-only
    # watches through assessment, without holding a transaction open.
    if vote_journal is not None and votes["status"] == "VERIFIED":
        try:
            check_votes()
        except (sqlite3.Error, ValueError, OSError):
            report["monitor"]["forward_votes"] = {"status":"UNVERIFIED"}
            report["readiness"] = assess(report,trial)
    if trial and trial.get("version")=="PAPER_DELAY_RESULT_1":
        report["readiness"]["trial"]["delay"] = _delay_summary(trial,report["source"])
    if supervision is not None:
        # A receipt can only attest to the same verified vote history.
        if report["monitor"]["forward_votes"]["status"]!="VERIFIED":
            cadence = None
        if cadence is not None:
            try:
                if file_identity(log)!=identity:
                    cadence = None
            except (ValueError,OSError):
                cadence = None
        _apply_supervision(report,cadence)
    if reference is not None:
        if comparison["status"] != "UNVERIFIED":
            try:
                check_peer()
            except (sqlite3.Error, ValueError, OSError):
                comparison = {"status":"UNVERIFIED","used_for_decisions":False,"orders_enabled":False}
        if report["stale"] and comparison["status"] != "UNVERIFIED":
            comparison = {"status":"PRIMARY_STALE","used_for_decisions":False,"orders_enabled":False}
        if reference_panel is not None and comparison["status"]=="PAIRED":
            if panel_result is not None and report["monitor"]["forward_votes"]["status"]=="VERIFIED":
                try:
                    check_panel()
                except (sqlite3.Error,ValueError,OSError):
                    panel_result = None
            else:
                panel_result = None
            if panel_result is not None and reference_prefix is not None:
                reference_prefix.vote_head = len(peer_votes),head
            comparison["recorded_panels"] = panel_result or {
                "status":"UNVERIFIED","orders_enabled":False,"used_for_decisions":False}
        report["readiness"]["venue_comparison"] = comparison
    if health:
        # Count the entire shared log, including other sessions, only
        # after both its input watch and its verified prefix have passed.
        rows = prefix.receipts.checkpoint()["supervision"][0] if cadence is not None else None
        report["readiness"]["recovery_capacity"] = recovery_capacity(
            report,datetime.fromtimestamp(now,timezone.utc),supervision_rows=rows)
    return report


def _delay_summary(result,source):
    # The strategy check consumes the combined screen. Retain the parent
    # separately and never present a different venue's returns as local.
    if (result["paper_only"] is not True or any(result[k] is not False for k in (
            "orders_enabled","live_trading_approved","strategy_approved","unattended_approved",
            "observed_forecasts","validated_edge","independent_oos_verified"))
            or (result["screen"]=="REVIEW_REQUIRED" and (
                result["failures"] or result["original_screen"]!="REVIEW_REQUIRED"
                or result["timing"]!="FUTURE_TEST_WINDOW"))):
        raise ValueError("UNSAFE_DELAY_TRIAL")
    summary = {key:result[key] for key in ("supplement_sha256","original_screen","failures")}
    periods = summary["periods"] = []
    if result["source"]==source:
        for period in result["weeks"]+[result["continuous"]]:
            cases = {}
            for key in ("base","double_cost"):
                row = period["scenarios"][key]
                cases[key] = {"passive_pct":row["passive"]["return_pct"],
                              "rules_pct":row["rules"]["return_pct"],
                              "reviewed_pct":row["reviewed"]["return_pct"],
                              "closed":row["reviewed"]["closed_trades"]}
            periods.append({"first_ms":period["test_first_ms"],"last_ms":period["test_last_ms"],
                            "failed_offsets":{name:len(stats["failed_offsets"])
                                              for name,stats in period["forecasts"].items()},
                            "scenarios":cases,"failures":period["failures"]})
    return summary


def _apply_supervision(report, cadence):
    readiness = report["readiness"]
    if cadence is None:
        status = "UNVERIFIED"
    elif report["stale"]:
        status = "STALE"
    elif not cadence["current_slot_verified"]:
        status = "AWAITING_CHECK" if cadence["consecutive_checks"] else "INTERRUPTED"
    elif not cadence["tail_verified"]:
        status = "TAIL_CHANGED"
    else:
        status = "DAY_RECORDED" if cadence["supervised_day"] else "IN_PROGRESS"
    readiness["checks"]["supervision"] = status
    readiness["supervision"] = cadence
    if status!="DAY_RECORDED":
        readiness["outstanding"].append("supervision")
        readiness["evidence_screen"] = "BLOCKED"


def _reference_state(reference, checkpoint, reference_panel=None):
    if checkpoint is None:
        return {}
    if reference is None:
        raise ValueError("REFERENCE_CHECKPOINT_REQUIRES_REFERENCE")
    return parse_checkpoint(checkpoint) if reference_panel is not None else parse_reference_checkpoint(checkpoint)


def _verified_reference(report):
    # A verified failure still advances the poll history. A failed audit must
    # never replace a previously trusted prefix, even after a partial read.
    comparison = report["readiness"].get("venue_comparison")
    return comparison is not None and comparison["status"] in (
        "PAIRED","REFERENCE_FAILED","DIFFERENT_BARS","PRIMARY_STALE")


def _elapsed_ns():
    # On Linux include time spent suspended. Never switch clock domains
    # midway through a session if the selected clock fails.
    if hasattr(time,"CLOCK_BOOTTIME"):
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    return time.monotonic_ns()


@dataclass(frozen=True)
class _VerifiedTime:
    wall_ms: int
    tick_ns: int
    estimate_ns: int

    @classmethod
    def sample(cls, wall_ms, previous):
        tick = _elapsed_ns()
        if type(tick) is not int or tick < 0:
            raise ValueError("INVALID_ELAPSED_CLOCK")
        estimate = wall_ms * 1_000_000
        if previous is not None:
            if wall_ms < previous.wall_ms or tick < previous.tick_ns:
                raise ValueError("MONITOR_CLOCK_ROLLBACK")
            # Carry sub-millisecond changes through arbitrarily many reads.
            estimate = max(estimate, previous.estimate_ns + (tick - previous.tick_ns))
        return cls(wall_ms,tick,estimate)


class _SharedAudit:
    """Only authenticated requests arriving before the freshness sample can join."""

    MAX_VIEWERS = 4
    WAIT_SECONDS = 60

    def __init__(self):
        self.viewers = 1
        self.sealed = False
        self.body = None
        self.done = Event()

    def wait(self):
        return self.body if self.done.wait(self.WAIT_SECONDS) else None


def server(database, *, port=0, clock=time.time, advisory=None, poll_log=None, vote_journal=None, trial=None,
           checkpoint=None, reference=None, reference_checkpoint=None, isolate_traders=False,
           supervision=None, supervision_checkpoint=None, reference_panel=None,
           monitor_state=None, init_monitor_state=False):
    if reference_panel is not None and (reference is None or vote_journal is None):
        raise ValueError("REFERENCE_PANEL_REQUIRES_BOTH_BOOKS")
    _validate_supervision(supervision,vote_journal)
    token = secrets.token_urlsafe(32)
    guard = Lock()
    active = None
    if checkpoint is not None and vote_journal is None:
        raise ValueError("CHECKPOINT_REQUIRES_JOURNAL")
    previous = parse_checkpoint(checkpoint) if checkpoint is not None else {}
    previous_reference = _reference_state(reference,reference_checkpoint,reference_panel)
    previous_receipts = _supervision_state(supervision,supervision_checkpoint)
    last_verified = None
    store = None
    if init_monitor_state and monitor_state is None:
        raise ValueError("MISSING_MONITOR_STATE_DIRECTORY")
    if monitor_state is not None:
        paths = (database,poll_log,vote_journal,*(reference or (None,None)),
                 reference_panel[0] if reference_panel else None,supervision[0] if supervision else None)
        store = MonitorState(monitor_state,init_monitor_state,paths,supervision[1] if supervision else None)
        if not init_monitor_state:
            saved,pins = store.restore((previous,previous_reference,previous_receipts))
            previous,previous_reference,previous_receipts = pins
            last_verified = _VerifiedTime(*saved)

    def verified_body(final_clock):
        nonlocal previous, previous_reference, previous_receipts, last_verified
        candidate = None

        def freshness_ms(wall_ms):
            nonlocal candidate
            candidate = _VerifiedTime.sample(wall_ms,last_verified)
            return candidate.estimate_ns // 1_000_000

        prefix = (ReceiptIndex(previous,previous_receipts) if supervision is not None
                  else _SessionPrefix(previous))
        peer = _SessionPrefix(previous_reference)
        report = snapshot(database, clock, advisory, poll_log, vote_journal, trial,
                          prefix=prefix, reference=reference, reference_prefix=peer,
                          isolate_traders=isolate_traders,supervision=supervision,
                          reference_panel=reference_panel,_final_clock=final_clock,
                          _freshness_ms=freshness_ms)
        if candidate is None:
            raise ValueError("MISSING_CLOCK_SAMPLE")
        body = encode(report).encode()
        # Commit all checkpoints together, including any verified failed polls.
        primary = prefix.checkpoint()
        other = peer.checkpoint() if _verified_reference(report) else previous_reference
        receipts = (prefix.receipts.checkpoint() if report["readiness"].get("supervision") is not None
                    else previous_receipts)
        if store is not None:
            store.save(candidate,primary,other,receipts)
        previous, previous_reference, previous_receipts = primary, other, receipts
        last_verified = candidate
        return body

    def read():
        nonlocal active
        with guard:
            owner = active is None
            if owner:
                active = _SharedAudit()
            elif active.sealed or active.viewers >= _SharedAudit.MAX_VIEWERS:
                return None
            else:
                active.viewers += 1
            batch = active
        if not owner:
            return batch.wait()

        def final_clock():
            # The shared sample must postdate admission of every reader.
            with guard:
                batch.sealed = True
            return clock()

        try:
            batch.body = verified_body(final_clock)
        except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                OverflowError, AttributeError, OSError, RecursionError):
            return None
        finally:
            # No cache across requests. Release all readers even on unexpected
            # exceptions, before any socket writes or client disconnects.
            with guard:
                active = None
                batch.done.set()
        return batch.body

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body=b"", mime="text/plain"):
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            host = self.headers.get("Host")
            allowed = {f"{addr}:{self.server.server_port}" for addr in ("localhost", "127.0.0.1")}
            if host not in allowed or self.headers.get("Origin") not in (None, "http://"+host):
                return self.respond(403)
            if self.path in ROUTES:
                name, mime = ROUTES[self.path]
                return self.respond(200, (ASSETS/name).read_bytes(), mime)
            if self.path != "/api/room":
                return self.respond(404)
            supplied = self.headers.get("Authorization", "").encode()
            if not secrets.compare_digest(supplied, ("Bearer "+token).encode()):
                return self.respond(401)
            body = read()
            if body is None:
                return self.respond(503)
            self.respond(200,body,"application/json")

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return httpd, token


def main():
    parser = argparse.ArgumentParser(description="Local, read-only paper room monitor")
    parser.add_argument("database", type=Path)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--training-btc", type=Path, help="Optional same-source V244 history ending during warm-up")
    parser.add_argument("--poll-log", type=Path, help="Full JSON Lines observer output for this book")
    parser.add_argument("--reference", nargs=2, type=Path, metavar=("DATABASE","POLL_LOG"),
                        help="Compare a different audited local BTC venue without substituting prices")
    parser.add_argument("--reference-panel",nargs=2,type=Path,metavar=("JOURNAL","TRAINING_CSV"),
                        help="Compare two independently recorded advisory journals on paired bars")
    parser.add_argument("--vote-journal", type=Path, help="Read-only prospective advisory journal")
    parser.add_argument("--trial", nargs=4, metavar=("PLAN","PLAN_SHA","ARCHIVE","ARCHIVE_SHA"),
                        help="Recompute a registered trial offline once at startup")
    parser.add_argument("--delay-supplement",nargs=2,metavar=("SUPPLEMENT","SUPPLEMENT_SHA"),
                        help="Include the paired daily delay study on the same --trial capture")
    parser.add_argument("--check", action="store_true", help="Print session evidence and exit without serving")
    parser.add_argument("--isolate-traders",action="store_true",help="Run each local trader prediction batch in a separate process")
    parser.add_argument("--daily-refit",action="store_true",help="Replay daily advisory fits from the original training CSV")
    parser.add_argument("--expect-checkpoint",help="Require a previously verified paper session prefix")
    parser.add_argument("--expect-reference-checkpoint",
                        help="Check the other venue against a saved observation and poll history")
    parser.add_argument("--supervision",nargs=2,metavar=("LOG","SESSION"),
                        help="Verify a private five-minute supervision log for the selected session")
    parser.add_argument("--expect-supervision-checkpoint",
                        help="Require the selected session and a previously verified supervision log prefix")
    state = parser.add_mutually_exclusive_group()
    state.add_argument("--init-monitor-state",type=Path,metavar="NEW_DIR",
                       help="Create private restart state for this monitor on the current Linux boot")
    state.add_argument("--monitor-state",type=Path,metavar="DIR",
                       help="Require saved monitor time and history prefixes from the same boot")
    args = parser.parse_args()
    folder = args.init_monitor_state or args.monitor_state
    if args.check and folder is not None:
        parser.error("Monitor restart state requires server mode")
    try:
        _validate_supervision(args.supervision,args.vote_journal)
    except ValueError:
        parser.error("--supervision requires --vote-journal and a valid session label")
    try:
        receipt_state = _supervision_state(args.supervision,args.expect_supervision_checkpoint)
    except ValueError:
        parser.error("--expect-supervision-checkpoint requires --supervision and a matching session checkpoint")
    if args.reference and not args.poll_log:
        parser.error("--reference requires --poll-log")
    if args.reference_panel and not (args.reference and args.vote_journal):
        parser.error("--reference-panel requires --reference and --vote-journal")
    try:
        peer_state = _reference_state(args.reference,args.expect_reference_checkpoint,args.reference_panel)
    except ValueError:
        parser.error("--expect-reference-checkpoint requires --reference and a valid reference checkpoint")
    if args.expect_checkpoint is not None and not args.vote_journal:
        parser.error("--expect-checkpoint requires --vote-journal")
    if args.isolate_traders and not args.training_btc:
        parser.error("--isolate-traders requires --training-btc")
    if args.daily_refit and not args.training_btc:
        parser.error("--daily-refit requires --training-btc")
    if args.vote_journal and not (args.poll_log and args.training_btc):
        parser.error("--vote-journal requires --poll-log and --training-btc")
    try:
        advisory = load_advisory(read_history(args.training_btc),args.daily_refit) if args.training_btc else None
    except (csv.Error,ValueError,TypeError,ArithmeticError,OSError):
        parser.error("Cannot load primary training history")
    panel = None
    if args.reference_panel:
        journal,training = args.reference_panel
        try:
            panel = journal,load_advisory(read_history(training),args.daily_refit)
        except (csv.Error,ValueError,TypeError,ArithmeticError,OSError):
            parser.error("Cannot load reference training history")
    trial = None
    if args.delay_supplement and not args.trial:
        parser.error("--delay-supplement requires --trial")
    if args.trial:
        plan, digest, archive, archive_digest = args.trial
        if args.delay_supplement:
            from agents.paper_room_delay_trial import score as delay_score
            extra,extra_digest = args.delay_supplement
            try:
                trial = delay_score(Path(plan),digest,Path(extra),extra_digest,Path(archive),archive_digest)
            except (ValueError,KeyError,TypeError,IndexError,OSError,ArithmeticError,RecursionError):
                parser.error("Cannot verify the completed trial and its delay supplement")
        else:
            trial = score(Path(plan),digest,Path(archive),archive_digest)
    if args.check:
        previous = parse_checkpoint(args.expect_checkpoint) if args.expect_checkpoint is not None else {}
        prefix = ReceiptIndex(previous,receipt_state) if args.supervision else _SessionPrefix(previous)
        peer = _SessionPrefix(peer_state)
        report = snapshot(args.database,advisory=advisory,poll_log=args.poll_log,
                          vote_journal=args.vote_journal,trial=trial,prefix=prefix,reference=args.reference,
                          reference_prefix=peer,isolate_traders=args.isolate_traders,supervision=args.supervision,
                          reference_panel=panel)
        state = prefix.checkpoint()
        if report["monitor"].get("forward_votes",{}).get("status") == "VERIFIED":
            report["readiness"]["checkpoint"] = encode_checkpoint(state)
        if _verified_reference(report):
            if panel is None:
                report["readiness"]["reference_checkpoint"] = encode_reference_checkpoint(peer.checkpoint())
            elif report["readiness"]["venue_comparison"].get("recorded_panels",{}).get("status")=="VERIFIED":
                report["readiness"]["reference_checkpoint"] = encode_checkpoint(peer.checkpoint())
        if report["readiness"].get("supervision") is not None:
            report["readiness"]["supervision_checkpoint"] = encode_supervision_checkpoint(
                prefix.receipts.checkpoint(),args.supervision[1])
        print(encode(report["readiness"]))
        return 2 if report["readiness"]["outstanding"] else 0
    try:
        httpd, token = server(args.database,port=args.port,advisory=advisory,poll_log=args.poll_log,
                              vote_journal=args.vote_journal,trial=trial,checkpoint=args.expect_checkpoint,
                              reference=args.reference,reference_checkpoint=args.expect_reference_checkpoint,
                              isolate_traders=args.isolate_traders,supervision=args.supervision,
                              supervision_checkpoint=args.expect_supervision_checkpoint,reference_panel=panel,
                              monitor_state=folder,init_monitor_state=args.init_monitor_state is not None)
    except (OSError,ValueError):
        parser.error("Cannot start private monitor. Check the port, inputs and restart state.")
    with httpd:
        print(f"Private session URL http://127.0.0.1:{httpd.server_port}/#{token}", flush=True)
        httpd.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
