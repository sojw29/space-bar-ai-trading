"""Opt-in private preview accounts and simulated plan changes. No payment provider."""
from contextlib import closing, contextmanager
from hashlib import sha256
from http.cookies import SimpleCookie
import json
import logging
import re
from secrets import token_urlsafe
import sqlite3
from threading import Event, Thread
from time import time

SESSION_TTL = 8*3600
TRIAL_DAYS = 7
RESEARCH_DAYS = 90
ACCOUNT_TTL = TRIAL_DAYS*86400
SWEEP_INTERVAL = 300
SWEEP_RETRY = 60
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_CREATE = {"create", "create_research"}
ACTIONS = {*_CREATE,"login","view","check_session","save","remove_record","approve_test","decline_test","cancel_test","logout","delete"}


def digest(token):
    return sha256(token.encode("ascii")).hexdigest()


def archive_revision(version, keys):
    # Saved documents are immutable. Removing and re-saving the same close
    # produces a different key, even when the document and rowid are reused.
    return digest(json.dumps([version, list(keys)]))


def snapshot(report):
    market = report["market"]
    bars = market["bars"]
    # The rule meeting contains the averages, volume ratio and volatility.
    # Retain only the additional prices used to explain ECHO and PULSE.
    inputs = None
    if len(bars) >= 21:
        previous = bars[-21:-1]
        inputs = dict(low_20=min(row["low"] for row in previous),
                      high_20=max(row["high"] for row in previous),
                      close_5_ago=bars[-6]["close"])
    document = {
        "asof": report["asof"], "status": report["status"], "symbol": report["symbol"],
        "source": "CSV" if report["status"] == "HISTORY" else report["source"],
        "close_ms": market["close_ms"], "close": bars[-1]["close"], "rule_inputs": inputs,
        "meeting": market["meeting"], "models": market["models"],
        "model_check": market.get("model_check"),
        "evaluation_digest": (report.get("evaluation") or {}).get("input_sha256"),
        "trial_digest": report["trials_path"].split("/")[-1],
        "paper_only": True, "orders_enabled": False,
    }
    # The same replay can come from a different source window after a
    # restart. Pin the scope without copying file paths or raw candles.
    history = report.get("history")
    if history:
        window = {k:history[k] for k in ("bars","first_timestamp_ms","last_timestamp_ms")}
        if "desktop" in history:
            window["desktop"] = {k:history["desktop"][k] for k in
                                 ("input_bars","excluded_bars","timestamp_unit")}
        document["trial_window"] = window
    return document


def snapshot_id(document):
    # Poll time changes independently of the evidence displayed to the user.
    evidence = {key: value for key, value in document.items() if key != "asof"}
    return sha256(json.dumps(evidence, sort_keys=True, allow_nan=False).encode()).hexdigest()


class Accounts:
    def __init__(self, folder, origin, *, clock=time, offer_research=False):
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_mode & 0o077:
            raise ValueError("PRIVATE_DIRECTORY_REQUIRED")
        self.path = folder / "sandbox.sqlite"
        if self.path.is_symlink():
            raise ValueError("INVALID_STORE")
        self.origin = origin
        self.clock = clock
        # Only controls issuance. Disabling the offer cannot change an
        # existing owner's retention deadline or block deletion.
        self.offer_research = offer_research is True
        self.secure = origin.startswith("https://")
        self.name = "__Host-sb_demo" if self.secure else "sb_local_demo"
        with closing(sqlite3.connect(self.path)) as db, db:
            # Membership is immutable until deletion. RESTRICT also stops
            # a legacy seven-day cleanup transaction from erasing research
            # records if an operator starts the old server on this store.
            db.executescript(f"""
                PRAGMA foreign_keys=ON;
                PRAGMA secure_delete=ON;
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS accounts(
                    id TEXT PRIMARY KEY, login TEXT UNIQUE NOT NULL, session TEXT UNIQUE,
                    expires INTEGER NOT NULL, created INTEGER NOT NULL,
                    premium INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS records(
                    id INTEGER PRIMARY KEY, owner TEXT REFERENCES accounts(id) ON DELETE CASCADE,
                    stamp INTEGER NOT NULL, document TEXT NOT NULL, record_key TEXT, UNIQUE(owner,stamp));
                CREATE TABLE IF NOT EXISTS receipts(
                    id INTEGER PRIMARY KEY, owner TEXT REFERENCES accounts(id) ON DELETE CASCADE,
                    stamp INTEGER NOT NULL, result TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS research_profiles(
                    owner TEXT PRIMARY KEY NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT);
                CREATE VIEW IF NOT EXISTS account_access AS
                    SELECT a.id,a.session,a.created,a.expires,a.version,a.premium,
                           CASE WHEN r.owner IS NULL THEN {TRIAL_DAYS} ELSE {RESEARCH_DAYS} END AS retention_days
                    FROM accounts a LEFT JOIN research_profiles r ON r.owner=a.id;
            """)
            # Keep keys separate from immutable documents, including pre-upgrade saves.
            if "record_key" not in {row[1] for row in db.execute("PRAGMA table_info(records)")}:
                db.execute("ALTER TABLE records ADD COLUMN record_key TEXT")
            self._expire(db)
            db.execute("UPDATE records SET record_key=lower(hex(randomblob(16))) WHERE record_key IS NULL")

    def _expire(self, db):
        # Sample after acquiring the writer lock. A refreshed session must
        # survive cleanup even if the previous token would have expired.
        now = int(self.clock())
        db.execute("DELETE FROM research_profiles WHERE owner IN (SELECT id FROM accounts WHERE created<=?)",
                   (now-RESEARCH_DAYS*86400,))
        db.execute("DELETE FROM accounts WHERE created<=? AND id NOT IN (SELECT owner FROM research_profiles)",
                   (now-ACCOUNT_TTL,))
        db.execute("UPDATE accounts SET session=NULL,expires=0 WHERE session IS NOT NULL AND expires<=?",(now,))
        return now

    @contextmanager
    def _writer(self, timeout=2):
        # Never recreate a missing store during a sweep or request.
        uri = self.path.absolute().as_uri()+"?mode=rw"
        with closing(sqlite3.connect(uri,uri=True,timeout=timeout)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db,self._expire(db)

    def _maintain(self, stop):
        delay = SWEEP_INTERVAL
        while not stop.wait(delay):
            try:
                # Let a busy foreground request finish. The next pass retries.
                with self._writer(timeout=0):
                    pass
            except sqlite3.Error:
                logging.warning("Trial cleanup deferred, retrying in %s seconds",SWEEP_RETRY)
                delay = SWEEP_RETRY
            else:
                delay = SWEEP_INTERVAL

    @contextmanager
    def maintenance(self):
        stop = Event()
        worker = Thread(target=self._maintain,args=(stop,),name="trial-cleanup",daemon=True)
        worker.start()
        try:
            yield
        finally:
            stop.set()
            worker.join()

    def cookie(self, token):
        age = SESSION_TTL if token else 0
        return (f"{self.name}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}"
                + ("; Secure" if self.secure else ""))

    def session(self, header):
        if type(header) is not str or len(re.findall(rf"(?:^|[;\s]){re.escape(self.name)}\s*=",header)) > 1:
            raise PermissionError()
        jar = SimpleCookie()
        jar.load(header)
        if self.name in jar and TOKEN.fullmatch(jar[self.name].value):
            return digest(jar[self.name].value)
        return None

    def session_window(self, expires, created, retention_days):
        if retention_days not in (TRIAL_DAYS, RESEARCH_DAYS):
            raise PermissionError()
        # Keep the raw session deadline in storage to recover the issue
        # time, even if only one second of profile lifetime remains.
        now = self.clock()
        if not created <= expires-SESSION_TTL <= now:
            raise PermissionError()
        end = min(expires, created + retention_days*86400)
        remaining = int(1000*(end-now))
        if remaining<=0:
            raise PermissionError()
        return dict(session_expires=end,session_remaining_ms=min(SESSION_TTL*1000,remaining))

    def handle(self, payload, cookie, report):
        if type(payload) is not dict or type(payload.get("action")) is not str:
            raise ValueError()
        action = payload["action"]
        fields = {"login":{"code"}, "save":{"close_ms","snapshot_id"}, "approve_test":{"version"},
                  "remove_record":{"close_ms","record_key"},
                  "decline_test":{"version"},"cancel_test":{"version"}}
        required = {"action"} | fields.get(action,set())
        if action not in _CREATE and action not in ("login","view"):
            required.add("account")
        if action not in ACTIONS or set(payload) != required:
            raise ValueError()
        if action == "create_research" and not self.offer_research:
            raise PermissionError()
        if action=="check_session":
            # No renewal, cleanup, Set-Cookie or access to stored documents.
            with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
                # Read the plan version and save identities at the same instant.
                db.execute("BEGIN")
                row = db.execute("SELECT id,expires,created,retention_days,version FROM account_access WHERE session=?",
                                 (self.session(cookie),)).fetchone()
                if not row or row[0]!=payload["account"]:
                    raise PermissionError()
                keys = db.execute("SELECT record_key FROM records WHERE owner=? ORDER BY id DESC",(row[0],))
                revision = archive_revision(row[4], (key for key, in keys))
            return dict(sandbox=True,charged=False,signed_in=True,
                        archive_revision=revision,
                        **self.session_window(*row[1:4])),None
        with self._writer() as (db,now):
            row = db.execute("SELECT id,created,expires FROM accounts WHERE session=? AND expires>?",
                             (self.session(cookie),now)).fetchone()
            if row and not row[1] <= row[2]-SESSION_TTL <= now:
                raise PermissionError()
            result = {"sandbox":True, "charged":False, "signed_in":False}
            header = None
            if action in _CREATE or action == "login":
                if row:
                    raise PermissionError()
                if action in _CREATE:
                    if db.execute("SELECT count(*) FROM accounts").fetchone()[0]>=32:
                        raise OverflowError()
                    code = token_urlsafe(32)
                    result["code"] = code
                    owner = token_urlsafe(9)
                    db.execute("INSERT INTO accounts(id,login,created,expires) VALUES(?,?,?,0)",
                               (owner,digest(code),now))
                    if action == "create_research":
                        db.execute("INSERT INTO research_profiles(owner) VALUES(?)",(owner,))
                else:
                    code = payload["code"]
                    if type(code) is not str or not TOKEN.fullmatch(code):
                        raise PermissionError()
                token = token_urlsafe(32)
                db.execute("""UPDATE accounts SET session=?,expires=?
                              WHERE login=? AND created<=? AND expires<=?""",
                           (digest(token),now+SESSION_TTL,digest(code),now,now+SESSION_TTL))
                row = db.execute("SELECT id FROM accounts WHERE session=?",(digest(token),)).fetchone()
                header = self.cookie(token)
            if not row:
                if action=="view":
                    # A delayed view must not clear another tab's newer login.
                    if self.offer_research:
                        result["research_days"] = RESEARCH_DAYS
                    return result,None
                raise PermissionError()
            owner = row[0]
            if action not in _CREATE and action not in ("login","view") and owner!=payload["account"]:
                raise PermissionError()
            if action in ("logout","delete"):
                if action=="delete":
                    db.execute("DELETE FROM research_profiles WHERE owner=?",(owner,))
                    db.execute("DELETE FROM accounts WHERE id=?",(owner,))
                else:
                    db.execute("UPDATE accounts SET session=NULL,expires=0 WHERE id=?",(owner,))
                if self.offer_research:
                    result["research_days"] = RESEARCH_DAYS
                return result,self.cookie("")
            premium,version,created,expires,days = db.execute(
                "SELECT premium,version,created,expires,retention_days FROM account_access WHERE id=?",(owner,)).fetchone()
            if days == RESEARCH_DAYS:
                result["retention_days"] = days
            if action=="save":
                current = snapshot(report())
                if (type(payload["close_ms"]) is not int or current["close_ms"]!=payload["close_ms"]
                        or snapshot_id(current)!=payload["snapshot_id"]):
                    raise ValueError()
                inserted = db.execute(
                    """INSERT INTO records(owner,stamp,document,record_key)
                       VALUES(?,?,?,lower(hex(randomblob(16)))) ON CONFLICT(owner,stamp) DO NOTHING""",
                    (owner,current["close_ms"],json.dumps(current,allow_nan=False))).rowcount
                count = db.execute("SELECT count(*) FROM records WHERE owner=?",(owner,)).fetchone()[0]
                if inserted and count > (30 if premium else 5):
                    raise OverflowError()
            elif action=="remove_record":
                stamp,key = payload["close_ms"],payload["record_key"]
                if (type(stamp) is not int or not 0 < stamp < 2**53
                        or type(key) is not str or not re.fullmatch("[0-9a-f]{32}",key)):
                    raise ValueError()
                # A re-save at the same close can reuse a SQLite rowid. Match this save only.
                removed = db.execute("DELETE FROM records WHERE owner=? AND stamp=? AND record_key=?",
                                     (owner,stamp,key))
                if removed.rowcount!=1:
                    raise ValueError()
            elif action.endswith("_test"):
                if (type(payload["version"]) is not int or payload["version"]!=version
                        or bool(premium)!=(action=="cancel_test")):
                    raise ValueError()
                premium = int(action=="approve_test")
                version += 1
                db.execute("UPDATE accounts SET premium=?, version=? WHERE id=?",(premium,version,owner))
                db.execute("INSERT INTO receipts(owner,stamp,result) VALUES(?,?,?)",(owner,now,action))
                db.execute("""DELETE FROM receipts WHERE owner=? AND id NOT IN
                           (SELECT id FROM receipts WHERE owner=? ORDER BY id DESC LIMIT 20)""",
                           (owner,owner))
            entries = db.execute("SELECT stamp,record_key,document FROM records WHERE owner=? ORDER BY id DESC",
                                 (owner,)).fetchall()
            receipts = db.execute("SELECT stamp,result FROM receipts WHERE owner=? ORDER BY id DESC",(owner,))
            history = [json.loads(doc) for _,_,doc in entries]
            # Compare the persisted evidence, including a concurrent first save.
            # Keep comparison IDs outside downloadable documents and deletion keys.
            snapshots = {str(doc["close_ms"]):snapshot_id(doc) for doc in history}
            if action=="save" and snapshots[str(payload["close_ms"])]!=payload["snapshot_id"]:
                result["save_conflict"] = True
            result.update(signed_in=True,id=owner,premium=bool(premium),version=version,
                          archive_revision=archive_revision(version, (key for _,key,_ in entries)),
                          expires=created+days*86400,history=history,record_snapshots=snapshots,
                          record_keys={str(stamp):key for stamp,key,_ in entries},
                          receipts=[dict(stamp=t,result=r) for t,r in receipts])
            result.update(self.session_window(expires,created,days))
            return result,header
