"""Private sandbox meeting journal. Hashes detect damage, not a rewritten database."""
from contextlib import closing
from hashlib import sha256
from http.cookies import CookieError, SimpleCookie
import json
import re
import sqlite3

from agents import analysis_audit as audit
from agents.analysis_accounts import Accounts
from agents.analysis_team import _ms
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


MAX_EVENTS = 1000
MAX_EVENT_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 32 * MAX_EVENT_BYTES
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
KIND = re.compile(r"[A-Z][A-Z_]{0,63}")


def _validate_json(value, depth=0):
    # json.dumps silently converts tuples and non-string keys. Reject lossy
    # conversions so the event returned now agrees with the one read later.
    if depth > 48:
        raise ValueError("TEAM_DATA_DEPTH")
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("TEAM_DATA_KEY")
            _validate_json(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _validate_json(item, depth + 1)
    elif value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("TEAM_DATA_TYPE")


def _payload(request_id, kind, data):
    if (type(request_id) is not str or not REQUEST_ID.fullmatch(request_id)
            or type(kind) is not str or not KIND.fullmatch(kind) or type(data) is not dict):
        raise ValueError("TEAM_EVENT_INVALID")
    return _encode(data)


def _encode(data):
    _validate_json(data)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    size = len(raw.encode("utf-8"))
    if size > MAX_EVENT_BYTES:
        raise OverflowError("TEAM_EVENT_TOO_LARGE")
    return raw, size


def _digest(previous, seq, request_id, kind, created_ms, raw):
    # Every header field uses a restricted alphabet, the arbitrary body is last.
    header = f"{previous}:{seq}:{request_id}:{kind}:{created_ms}:"
    return sha256((header + raw).encode("utf-8")).hexdigest()


def _scheduled_key(owner, close_ms, kind):
    return sha256(f"schedule-v1:{owner}:{close_ms}:{kind}".encode()).hexdigest()[:32]


def scheduled_links(owner, events, *, audits_valid):
    """Only numbers from authenticated, verified events. Never trust a schedule_runs pointer alone."""
    from agents.analysis_review_memory import _completed

    links = {}
    indexed = {e["seq"]: e for e in events}
    for event in reversed(events):
        seq, kind = event["seq"], event["kind"]
        if kind not in ("RESEARCH", "AUDIT"):
            continue
        close = event["data"].get("close_ms")
        stamp = event["created_ms"]
        if (type(close) is not int or not close <= stamp < close + INTERVAL_MS
                or event["request_id"] != _scheduled_key(owner, close, kind)):
            continue
        if kind == "AUDIT":
            if audits_valid:
                links[close] = (None, None, seq)
            continue
        # The UI shows only the latest twelve slots, including non-meetings.
        if len(links) > 12:
            break
        group = events[seq-1:seq+2]
        if (tuple(e["kind"] for e in group) != ("RESEARCH", "REVIEW", "FINISH")
                or any(e["request_id"] != _scheduled_key(owner, close, e["kind"])
                       or e["created_ms"] != stamp or e["data"].get("asof") != event["data"].get("asof")
                       for e in group)):
            continue
        try:
            review = _completed(group, indexed, stamp+1)
        except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
            continue
        if review is None:
            continue
        receipt = links.get(close, (None, None, None))[2]
        if receipt and (receipt != review["finish_seq"]+1 or indexed[receipt]["created_ms"] != stamp):
            receipt = None
        links[close] = (seq, review["seq"], receipt)
    return links


def _invalid():
    return sqlite3.DatabaseError("TEAM_HISTORY_INVALID")


_PROTECTIVE = {"PAPER_CANCEL", "PAPER_SYNC", "PAPER_SELL"}


def _fits(seq, total, kind, raw, previous_kind=None):
    # Existing accounts may already be at the normal cap. Allow exactly one
    # empty emergency latch beyond it, never analysis or a release.
    # One bounded reserve for settling or reducing existing exposure. New
    # entries, extra research and changing limits can never use that space.
    if kind in _PROTECTIVE:
        return seq <= MAX_EVENTS + 16 and total <= MAX_TOTAL_BYTES + MAX_EVENT_BYTES
    reserve = int(kind == "RISK_STOP" and raw == "{}")
    if reserve and previous_kind in _PROTECTIVE:
        return seq <= MAX_EVENTS + 17 and total <= MAX_TOTAL_BYTES + MAX_EVENT_BYTES + 2
    return seq <= MAX_EVENTS + reserve and total <= MAX_TOTAL_BYTES + 2 * reserve


def _over_limit(seq, total):
    return seq > MAX_EVENTS or total > MAX_TOTAL_BYTES


def _terminal_slot(events, used, data):
    """Only the *prior* stopped head can qualify, never the size of the new AUDIT."""
    # _encode has independently bounded the final receipt to one event.
    # The preceding stop may also follow settlement in the protective reserve.
    return (0 < len(events) <= MAX_EVENTS + 17 and used <= MAX_TOTAL_BYTES + MAX_EVENT_BYTES + 2
            and _over_limit(len(events), used)
            and events[-1]["kind"] == "RISK_STOP" and events[-1]["data"] == {}
            and audit.valid_prefix(data.get("prefix")) and audit.final_receipt(data)
            and type(data.get("records")) is list and type(data.get("close_ms")) is int
            and data["prefix"] == audit._prefix_offer(events[-1]["digest"], data, final=True))


def _sealed(events):
    return bool(events and events[-1]["kind"] == "AUDIT" and audit.final_receipt(events[-1]["data"]))


class TeamStore:
    def __init__(self, accounts: Accounts):
        self.accounts = accounts
        with accounts._writer() as (db, _):
            db.execute("""CREATE TABLE IF NOT EXISTS team_events(
                owner TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
                request_id TEXT NOT NULL, created_ms INTEGER NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY(owner,seq), UNIQUE(owner,request_id))""")
            # The separate head must still match even after truncation to a
            # perfectly valid prefix (including deletion of all event rows).
            db.execute("""CREATE TABLE IF NOT EXISTS team_heads(
                owner TEXT PRIMARY KEY NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL, digest TEXT NOT NULL, payload_bytes INTEGER NOT NULL)""")

    def _authorize(self, db, cookie, owner):
        if type(cookie) is not str or type(owner) is not str:
            raise PermissionError()
        try:
            session = self.accounts.session(cookie)
        except CookieError:
            raise PermissionError() from None
        row = db.execute("SELECT id,expires,created,retention_days FROM account_access WHERE session=?", (session,)).fetchone()
        if not row or row[0] != owner:
            raise PermissionError()
        self.accounts.session_window(*row[1:])
        return row[1:], session

    def _check_private(self, owner, cookie, session, raw):
        # An accidental copy of the request or an internal error into the
        # evidence must not become part of downloadable minutes.
        private = (owner, session, str(self.accounts.path), str(self.accounts.path.absolute()))
        if cookie is not None:
            private += (SimpleCookie(cookie)[self.accounts.name].value,)
        if any(json.dumps(s, ensure_ascii=False)[1:-1] in raw for s in private):
            raise ValueError("TEAM_PRIVATE_DATA")

    def _verified(self, db, owner, window):
        previous = sha256(("team-v1:" + owner).encode("utf-8")).hexdigest()
        last_ms = window[1] * 1000
        events = []
        total = 0
        head = db.execute("SELECT seq,digest,payload_bytes FROM team_heads WHERE owner=?",
                          (owner,)).fetchone()
        rows = db.execute("""SELECT seq,kind,data,request_id,created_ms,digest
                            FROM team_events WHERE owner=? ORDER BY seq""", (owner,))
        for seq, kind, raw, request_id, stamp, digest in rows:
            if (type(seq) is not int or seq != len(events) + 1
                    or type(stamp) is not int or stamp < last_ms
                    or type(raw) is not str or len(raw) > MAX_EVENT_BYTES):
                raise _invalid()
            try:
                data = json.loads(raw)
                canonical, size = _payload(request_id, kind, data)
            except (ValueError, OverflowError, RecursionError):
                raise _invalid() from None
            terminal = kind == "AUDIT" and audit.final_receipt(data)
            allowed = (_terminal_slot(events, total, data) if terminal else
                       _fits(seq, total + size, kind, raw, events[-1]["kind"] if events else None))
            total += size
            if (canonical != raw or not allowed or _sealed(events)
                    or digest != _digest(previous, seq, request_id, kind, stamp, raw)):
                raise _invalid()
            events.append(dict(seq=seq, kind=kind, data=data, request_id=request_id,
                               created_ms=stamp, digest=digest))
            previous, last_ms = digest, stamp
        if head != ((len(events), previous, total) if events else None):
            raise _invalid()
        # Recheck after decoding. Never authorize an expired session, accept
        # future observations or move the journal back in time.
        now = int(self.accounts.clock() * 1000)
        if now < last_ms:
            raise sqlite3.DatabaseError("TEAM_CLOCK_ROLLBACK")
        self.accounts.session_window(*window)
        return events, previous, total, now

    def read(self, cookie, owner):
        return self._snapshot(cookie, owner)[0]

    def _snapshot(self, cookie, owner):
        uri = self.accounts.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            window, _ = self._authorize(db, cookie, owner)
            events, _, total, _ = self._verified(db, owner, window)
            return events, total

    def read_for_audit_check(self, cookie, owner):
        """Size one manual AUDIT against the same verified snapshot, without reserving space."""
        events, total = self._snapshot(cookie, owner)
        seq = len(events) + 1

        def can_save(receipt):
            try:
                raw, size = _encode(receipt)
            except OverflowError:
                return False
            if audit.final_receipt(receipt):
                return _terminal_slot(events, total, receipt) and audit.can_finalize(events, receipt)
            return _fits(seq, total + size, "AUDIT", raw)

        return events, can_save

    def watch(self, cookie, owner):
        """Return only a refresh hint. A full read must verify any new scene."""
        uri = self.accounts.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            window, _ = self._authorize(db, cookie, owner)
            head = db.execute("SELECT seq,digest,payload_bytes FROM team_heads WHERE owner=?",
                              (owner,)).fetchone()
            # Never deserialize the journal. Check the head against the same
            # snapshot's tail, including the protective and emergency reserve.
            tail = db.execute("""SELECT seq,kind,created_ms,digest FROM team_events
                                 WHERE owner=? ORDER BY seq DESC LIMIT 2""", (owner,)).fetchall()
            seq, last_ms = 0, window[1]*1000
            if head or tail:
                if not head or not tail:
                    raise _invalid()
                seq, digest, size = head
                number, kind, stamp, token = tail[0]
                if (type(seq) is not int or not 1 <= seq <= MAX_EVENTS+18
                        or type(number) is not int or number != seq
                        or type(digest) is not str or not re.fullmatch("[0-9a-f]{64}", digest)
                        or token != digest or type(kind) is not str or not KIND.fullmatch(kind)
                        or type(stamp) is not int or stamp < last_ms
                        or (len(tail) == 2) != (seq > 1)
                        or (seq > 1 and (tail[1][0] != seq-1 or type(tail[1][2]) is not int
                                         or not last_ms <= tail[1][2] <= stamp))
                        or type(size) is not int or not 2*seq <= size <= MAX_EVENT_BYTES*seq):
                    raise _invalid()
                previous = tail[1][1] if len(tail) == 2 else None
                raw = None
                overflow = _over_limit(seq, size)
                if previous == "AUDIT" and overflow:
                    # A stop or protective row may follow an ordinary audit
                    # at capacity, never an audit already in the reserve.
                    length, = db.execute("SELECT length(CAST(data AS BLOB)) FROM team_events "
                                         "WHERE owner=? AND seq=?", (owner, seq)).fetchone()
                    if not 2 <= length <= MAX_EVENT_BYTES or _over_limit(seq-1, size-length):
                        raise _invalid()
                if kind == "RISK_STOP" and overflow:
                    raw = db.execute("SELECT data FROM team_events WHERE owner=? AND seq=? AND data='{}'",
                                     (owner, seq)).fetchone()
                    if not raw:
                        raise _invalid()
                    raw = raw[0]
                if kind == "AUDIT" and overflow:
                    # Only a version hint. The full read checks canonical JSON,
                    # the confirmation, the journal chain and every score.
                    row = db.execute("""SELECT length(CAST(last.data AS BLOB)), prior.kind
                        FROM team_events last
                        JOIN team_events stop ON stop.owner=last.owner AND stop.seq=last.seq-1
                        LEFT JOIN team_events prior ON prior.owner=last.owner AND prior.seq=last.seq-2
                        WHERE last.owner=? AND last.seq=? AND stop.data='{}'""", (owner, seq)).fetchone()
                    if (previous != "RISK_STOP" or not row
                            or not 2 <= row[0] <= MAX_EVENT_BYTES or size-row[0] < 2*(seq-1)
                            or not _over_limit(seq-1, size-row[0])
                            or not _fits(seq-1, size-row[0], "RISK_STOP", "{}", row[1])):
                        raise _invalid()
                elif not _fits(seq, size, kind, raw, previous):
                    raise _invalid()
                last_ms = stamp
            if int(self.accounts.clock()*1000) < last_ms:
                raise sqlite3.DatabaseError("TEAM_CLOCK_ROLLBACK")
            return dict(version=seq, **self.accounts.session_window(*window))

    def check_snapshot(self, cookie, owner, events, asof_ms):
        """Recheck the login and journal head after a potentially long export.

        The initial read authenticated every event. Do not hold its transaction
        open across replay or block a concurrent stop, logout or deletion.
        """
        # A clock rollback during an already authenticated export is a
        # service failure, even when it crosses the session issue time.
        if int(self.accounts.clock() * 1000) < asof_ms:
            raise sqlite3.DatabaseError("TEAM_CLOCK_ROLLBACK")
        uri = self.accounts.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            window, _ = self._authorize(db, cookie, owner)
            head = db.execute("SELECT seq,digest FROM team_heads WHERE owner=?", (owner,)).fetchone()
            if head != ((len(events), events[-1]["digest"]) if events else None):
                raise OverflowError("TEAM_VERSION_CONFLICT")
            if int(self.accounts.clock() * 1000) < asof_ms:
                raise sqlite3.DatabaseError("TEAM_CLOCK_ROLLBACK")
            self.accounts.session_window(*window)

    def append(self, cookie, owner, *, expected: int, request_id: str, kind: str, data: dict, check=None):
        """Compare against the last observed seq. Exact retries return the original event."""
        with self.accounts._writer() as (db, _):
            window, session = self._authorize(db, cookie, owner)
            if type(expected) is not int or expected < 0:
                raise ValueError("TEAM_EXPECTED_INVALID")
            raw, size = _payload(request_id, kind, data)
            self._check_private(owner, cookie, session, raw)
            events, previous, total, now = self._verified(db, owner, window)
            for event in events:
                if event["request_id"] == request_id:
                    if event["kind"] != kind or _payload(request_id, kind, event["data"])[0] != raw:
                        raise OverflowError("TEAM_REQUEST_CONFLICT")
                    return event
            if expected != len(events):
                raise OverflowError("TEAM_VERSION_CONFLICT")
            prior_kind = events[-1]["kind"] if events else None
            terminal = kind == "AUDIT" and audit.final_receipt(data)
            if terminal:
                if type(check) is not audit.CheckedAudit or not _terminal_slot(events, total, data):
                    raise OverflowError("TEAM_CAPACITY")
            elif _sealed(events) or not _fits(expected + 1, total + size, kind, raw, prior_kind):
                raise OverflowError("TEAM_CAPACITY")
            # A blocked SQLite writer can cross a close while waiting. Never
            # release the latch using a clearance that has since expired.
            if kind == "RISK_RESUME" and not (
                    type(data.get("asof_ms")) is int and type(data.get("close_ms")) is int
                    and data["close_ms"] <= data["asof_ms"] <= now < data["close_ms"] + INTERVAL_MS):
                raise ValueError("RISK_RESUME_BLOCKED")
            seq = expected + 1
            if check is not None:
                if terminal:
                    check.confirm(events, json.loads(raw), now)
                else:
                    check(dict(seq=seq, kind=kind, data=json.loads(raw), created_ms=now))
                # A large catch-up can cross a boundary even after the
                # writer acquired its lock. Do not backdate a new intent.
                finished = int(self.accounts.clock() * 1000)
                if finished < now or finished // INTERVAL_MS != now // INTERVAL_MS:
                    raise ValueError("AUDIT_STALE" if kind == "AUDIT" else "PAPER_STALE")
            digest = self._insert(db, owner, seq, previous, request_id, kind, now, raw, total + size)
            self.accounts.session_window(*window)
            return dict(seq=seq, kind=kind, data=json.loads(raw), request_id=request_id,
                        created_ms=now, digest=digest)

    @staticmethod
    def _insert(db, owner, seq, previous, request_id, kind, now, raw, total):
        digest = _digest(previous, seq, request_id, kind, now, raw)
        db.execute("""INSERT INTO team_events(owner,seq,kind,data,request_id,created_ms,digest)
                      VALUES(?,?,?,?,?,?,?)""", (owner, seq, kind, raw, request_id, now, digest))
        db.execute("""INSERT INTO team_heads(owner,seq,digest,payload_bytes) VALUES(?,?,?,?)
                      ON CONFLICT(owner) DO UPDATE SET seq=excluded.seq,digest=excluded.digest,
                      payload_bytes=excluded.payload_bytes""", (owner, seq, digest, total))
        return digest

    def _append_scheduled(self, db, owner, window, session, expected, close_ms, batch, *,
                          audit_only=False, checked=None):
        """Inside the scheduler's authenticated claim transaction, with no raw cookie.

        Only a complete research round with optional prior grading, or one
        explicitly enabled grading job. Never spend the protective reserve.
        """
        kinds = tuple(kind for kind, _ in batch)
        meeting = ("RESEARCH", "REVIEW", "FINISH")
        permitted = (("AUDIT",),) if audit_only else (meeting, meeting + ("AUDIT",))
        # Partial and final receipts require the owner's explicit confirmation.
        # Reject both before writing even the first event of a scheduled round.
        if kinds not in permitted or any(kind == "AUDIT" and "prefix" in data for kind, data in batch):
            raise ValueError("SCHEDULE_SCOPE")
        events, previous, total, now = self._verified(db, owner, window)
        if expected != (len(events), previous):
            raise OverflowError("TEAM_VERSION_CONFLICT")
        if _sealed(events):
            raise OverflowError("TEAM_CAPACITY")
        asof = batch[0][1].get("asof_ms") if audit_only else batch[0][1]["frame"]["asof_ms"]
        if (type(asof) is not int or not close_ms <= asof <= now < close_ms + INTERVAL_MS
                or (not audit_only and any(_ms(data["asof"]) != asof for _, data in batch[:3]))):
            raise ValueError("SCHEDULE_STALE")
        seq = len(events)
        for kind, data in batch:
            seq += 1
            if kind == "AUDIT":
                # Check only this bounded receipt against the authorized
                # prefix. A meeting in this batch cannot grade itself.
                if checked is None:
                    audit.verify_pending(events, data, now)
                elif type(checked) is audit.CheckedAudit:
                    checked.confirm(events, data, now)
                else:
                    raise ValueError("AUDIT_MISMATCH")
            if (data["source"] != "BYBIT" or data["close_ms"] != close_ms
                    or (kind in ("REVIEW", "FINISH") and data["initial_seq"] != len(events)+1)
                    or (kind == "AUDIT" and data["asof_ms"] != asof)):
                raise ValueError("SCHEDULE_SCOPE")
            key = _scheduled_key(owner, close_ms, kind)
            raw, size = _payload(key, kind, data)
            self._check_private(owner, None, session, raw)
            total += size
            if not _fits(seq, total, kind, raw) or seq > MAX_EVENTS-16 or total > MAX_TOTAL_BYTES-MAX_EVENT_BYTES:
                raise OverflowError("TEAM_CAPACITY")
            previous = self._insert(db, owner, seq, previous, key, kind, now, raw, total)
        return len(events) + 1, now
