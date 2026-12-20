"""Private, loopback-only view of an audited paper observer session."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import sqlite3
from threading import Lock
import time

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history
from agents.paper_room_daily import load_advisory
from agents.paper_room_audit import audit
from agents.paper_room_checks import assess
from agents.paper_room_trial import score
from agents.paper_room_observer import encode
from agents.paper_room_forward_votes import summarize

ASSETS = Path(__file__).with_name("paper_monitor")
ROUTES = {
    "/": ("index.html", "text/html"),
    "/room.css": ("room.css", "text/css"),
    "/room.js": ("room.js", "text/javascript"),
}


class _SessionPrefix:
    """Check a fresh read against the last verified, process-local log prefixes."""

    def __init__(self, previous):
        self.previous = previous
        self.vote_head = previous.get("votes")
        self.streams = {}

    def append(self, name, content):
        # Observation digests have fixed width. Poll lines include the newline.
        if name not in self.streams:
            self.streams[name] = (0, sha256())
        count, digest = self.streams[name]
        digest.update(content)
        count += 1
        if name in self.previous:
            size, expected = self.previous[name]
            if count == size and digest.digest() != expected:
                raise ValueError("SESSION_HISTORY_CHANGED")
        self.streams[name] = count, digest

    def checkpoint(self):
        for name, (size, _) in self.previous.items():
            if name == "votes":
                continue
            if name not in self.streams or self.streams[name][0] < size:
                raise ValueError("SESSION_HISTORY_SHORTENED")
        result = {name: (size, digest.digest()) for name, (size, digest) in self.streams.items()}
        if self.vote_head is not None:
            result["votes"] = self.vote_head
        return result


def snapshot(database, clock=time.time, advisory=None, poll_log=None, vote_journal=None, trial=None,
             *, prefix=None):
    if vote_journal is not None and (advisory is None or poll_log is None):
        raise ValueError("MISSING_VOTE_INPUTS")
    report = audit(database, with_monitor=True, advisory=advisory, poll_log=poll_log,
                   with_evidence=vote_journal is not None, prefix=prefix)
    now = clock()
    now_ms = int(now*1000)
    close_ms = report["monitor"]["latest"]["bar_open_ms"] + INTERVAL_MS
    health = report.get("poll_health", {})
    if now < datetime.fromisoformat(health.get("last_poll_utc",report["latest_utc"])).timestamp():
        raise ValueError("CLOCK_ROLLBACK")
    report["age_ms"] = now_ms - close_ms
    report["stale"] = report["age_ms"] >= INTERVAL_MS or health.get("market_status") == "FAILED"
    if vote_journal is not None:
        try:
            votes = summarize(report, vote_journal, advisory, datetime.fromtimestamp(now,timezone.utc),
                              prior_head=prefix.vote_head if prefix else None)
            if prefix is not None:
                prefix.vote_head = votes["recorded"], votes["head_sha256"]
        except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                ArithmeticError, AttributeError, OSError, RecursionError):
            votes = {"status":"UNVERIFIED"}
        del report["_evidence"]
        report["monitor"]["forward_votes"] = votes
    report["readiness"] = assess(report,trial)
    return report


def server(database, *, port=0, clock=time.time, advisory=None, poll_log=None, vote_journal=None, trial=None):
    token = secrets.token_urlsafe(32)
    reading = Lock()
    previous = {}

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
            nonlocal previous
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
            if not reading.acquire(blocking=False):
                return self.respond(503)
            try:
                prefix = _SessionPrefix(previous)
                report = snapshot(database, clock, advisory, poll_log, vote_journal, trial,
                                  prefix=prefix)
                body = encode(report).encode()
                # Only advance when the full read and serialization succeed.
                previous = prefix.checkpoint()
            except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
                    OverflowError, AttributeError, OSError, RecursionError):
                body = None
            finally:
                # Network I/O must never own the checkpoint lock. A client may
                # retry as soon as it receives an error, before this thread exits.
                reading.release()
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
    parser.add_argument("--vote-journal", type=Path, help="Read-only prospective advisory journal")
    parser.add_argument("--trial", nargs=4, metavar=("PLAN","PLAN_SHA","ARCHIVE","ARCHIVE_SHA"),
                        help="Recompute a registered trial offline once at startup")
    parser.add_argument("--check", action="store_true", help="Print session evidence and exit without serving")
    parser.add_argument("--daily-refit",action="store_true",help="Replay daily advisory fits from the original training CSV")
    args = parser.parse_args()
    if args.daily_refit and not args.training_btc:
        parser.error("--daily-refit requires --training-btc")
    if args.vote_journal and not (args.poll_log and args.training_btc):
        parser.error("--vote-journal requires --poll-log and --training-btc")
    advisory = load_advisory(read_history(args.training_btc),args.daily_refit) if args.training_btc else None
    trial = None
    if args.trial:
        plan, digest, archive, archive_digest = args.trial
        trial = score(Path(plan),digest,Path(archive),archive_digest)
    if args.check:
        report = snapshot(args.database,advisory=advisory,poll_log=args.poll_log,
                          vote_journal=args.vote_journal,trial=trial)
        print(encode(report["readiness"]))
        return 2 if report["readiness"]["outstanding"] else 0
    httpd, token = server(args.database,port=args.port,advisory=advisory,poll_log=args.poll_log,
                          vote_journal=args.vote_journal,trial=trial)
    with httpd:
        print(f"Private session URL http://127.0.0.1:{httpd.server_port}/#{token}", flush=True)
        httpd.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
