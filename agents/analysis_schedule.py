"""Session-bound KST research. One server worker, no client timer or order path."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import logging
import sqlite3
from threading import Event, Lock, Thread

from agents import analysis_audit as audit
from agents import analysis_schedule_timing as timing
from agents.analysis_accounts import SESSION_TTL
from agents.analysis_sources import EARLY_START_MS, EARLY_END_MS
from agents.analysis_desk_store import EXPORTS, _market
from agents.analysis_schedule_reports import prepare
from agents.analysis_team_store import scheduled_links
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


ATTEMPTS = 3
RETRY_MS = 40_000
LEASE_MS = 90_000
POLL_SECONDS = 5
_FIELDS = {"action", "owner", "expected", "enabled", "config"}
_READY = """FROM schedules s JOIN account_access a ON a.id=s.owner AND a.session=s.session
            WHERE s.enabled=1 AND s.ready_ms<=? AND a.expires*1000>?"""
_MESSAGES = {
    "TEAM_CAPACITY": "저장 여유가 부족해 예약을 중지했습니다. 개인 기록 한도를 확인하세요.",
    "TEAM_VERSION_CONFLICT": "다른 작업이 기록을 변경했습니다. 최신 회의 상태를 다시 확인합니다.",
    "RESEARCH_BUSY": "다른 분석이 진행 중입니다.",
    "RESEARCH_REPLAY_MISMATCH": "최초 의견을 재계산한 값이 일치하지 않아 회의를 저장하지 않았습니다. 분석 서버와 작업자의 버전을 확인하세요.",
    "RESEARCH_LEDGER_CHANGED": "분석 도중 모의 원장이 변경됐습니다. 같은 마감의 위험 자료를 확인하세요.",
    "RISK_RESEARCH_STALE": "최초 의견을 받은 뒤 위험 정책이 변경됐습니다. 최신 한도로 다시 검토하세요.",
    "DESK_MARKET_CHANGED": "분석 기준과 현재 마감봉이 다릅니다. 시세의 출처와 마감 시각을 확인하세요.",
    "SCHEDULE_STALE": "확정봉 마감이 지나 저장하지 않았습니다.",
    "SCHEDULE_WAIT": "Bybit 최신 확정봉을 기다리고 있습니다. 시세와 연결 상태를 확인하세요.",
    "AUDIT_MISMATCH": "기록과 시세가 일치하지 않습니다. 기존 평가와 차트를 대조하세요.",
    "AUDIT_STALE": "검증 가능한 최신 확정봉이 부족합니다. 시세를 확인하세요.",
}


def _history_row(close, attempts, state, raw, message, seq, *, links):
    topics = json.loads(raw)
    row = dict(close_ms=close, attempts=attempts, state=state, topics=topics, message=message,
               seq=None, review_seq=None)
    if state == "DONE" and close in links:
        initial, review, receipt = links[close]
        # An audit in the same batch grades earlier work, never this review.
        # Legacy batches can contain a receipt without the newer audit topic.
        if ((initial is None) == (topics == ["audit"]) and seq == (initial or receipt)):
            row.update(seq=initial, review_seq=review)
            if receipt:
                row["audit_seq"] = receipt
    return row


@dataclass(frozen=True)
class _Claim:
    owner: str
    revision: int
    close: int
    attempt: int
    start: int
    config: dict
    candidates: list


def _deferrals(counts):
    labels = (("missing", "과거 시세 누락", "보류"), ("conflicts", "시세 불일치", "보류"),
              ("remaining", "처리 한도에 따라", "대기"))
    return " · ".join(f"{label} {counts[key]}건 {state}" for key, label, state in labels if counts[key])


class Scheduler:
    def __init__(self, desk, research):
        self.desk, self.research = desk, research
        self.accounts = desk.accounts
        self._lock = Lock()
        self._worker = None
        self._primary_close = None
        self._primary_remaining = 0
        self._awaited_peers = None
        self._stop = Event()
        with self.accounts._writer() as (db, _):
            db.execute("""CREATE TABLE IF NOT EXISTS schedules(
                owner TEXT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, config TEXT NOT NULL, enabled INTEGER NOT NULL,
                session TEXT, due_ms INTEGER, ready_ms INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS schedule_runs(
                owner TEXT REFERENCES schedules(owner) ON DELETE CASCADE,
                close_ms INTEGER NOT NULL, attempts INTEGER NOT NULL,
                state TEXT NOT NULL, topics TEXT NOT NULL, message TEXT NOT NULL,
                seq INTEGER, PRIMARY KEY(owner,close_ms))""")
            # Invalidate even an in-flight claim on logout, login from another
            # device, or expiry. Retain the preferences, never the old token.
            db.execute("""CREATE TRIGGER IF NOT EXISTS revoke_schedule
                AFTER UPDATE OF session ON accounts WHEN NEW.session IS NOT OLD.session
                BEGIN
                    UPDATE schedules SET session=NULL,due_ms=NULL,ready_ms=NULL WHERE owner=NEW.id;
                    UPDATE schedule_runs SET state='CANCELLED',message='로그인 세션이 변경되었습니다.'
                      WHERE owner=NEW.id AND state IN ('RUNNING','RETRY');
                END""")

    def _now(self):
        return int(self.accounts.clock()*1000)

    @contextmanager
    def _reader(self):
        uri = self.accounts.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            yield db

    @property
    def available(self):
        return self._worker is not None and self._worker.is_alive() and not self._stop.is_set()

    def _configure(self, cookie, body):
        if (body.keys() != _FIELDS or type(body["enabled"]) is not bool
                or type(body["expected"]) is not int or body["expected"] < 0):
            raise ValueError("SCHEDULE_INVALID")
        owner, enabled = body["owner"], body["enabled"]
        if self.desk._session(cookie)[0] != owner:
            raise PermissionError()
        config = timing.validate(body["config"])
        with self.accounts._writer() as (db, _):
            window, session = self.desk.journal._authorize(db, cookie, owner)
            row = db.execute("SELECT revision,config FROM schedules WHERE owner=?", (owner,)).fetchone()
            if body["expected"] != (row[0] if row else 0):
                raise OverflowError("SCHEDULE_CONFLICT")
            if enabled and not self.available:
                raise ValueError("SCHEDULE_OFFLINE")
            if enabled:
                self.desk.journal._verified(db, owner, window)
            if not enabled and (not row or config != json.loads(row[1])):
                raise ValueError("SCHEDULE_INVALID")
            ready = timing.next_ms(config, self._now()) if enabled else None
            due = ready-timing.LAG_MS if enabled else None
            db.execute("""UPDATE schedule_runs SET state='CANCELLED',message='예약을 변경하거나 정지했습니다.'
                          WHERE owner=? AND state IN ('RUNNING','RETRY')""", (owner,))
            db.execute("""INSERT INTO schedules(owner,revision,config,enabled,session,due_ms,ready_ms)
                          VALUES(?,?,?,?,?,?,?) ON CONFLICT(owner) DO UPDATE SET
                          revision=excluded.revision,config=excluded.config,enabled=excluded.enabled,
                          session=excluded.session,due_ms=excluded.due_ms,ready_ms=excluded.ready_ms""",
                       (owner, body["expected"]+1, json.dumps(config), enabled,
                        session if enabled else None, due, ready))
            self.accounts.session_window(*window)

    def view(self, cookie, owner, *, version=None, links=None):
        with self._reader() as db:
            window, session = self.desk.journal._authorize(db, cookie, owner)
            if version is not None:
                head = db.execute("SELECT seq FROM team_heads WHERE owner=?", (owner,)).fetchone()
                if version != (head[0] if head else 0):
                    raise OverflowError("TEAM_VERSION_CONFLICT")
            row = db.execute("SELECT revision,config,enabled,session,ready_ms FROM schedules WHERE owner=?",
                             (owner,)).fetchone()
            revision, config, enabled, grant, ready = row or (0, None, False, None, None)
            status = ("OFFLINE" if not self.available else "OFF" if not revision else
                      "PAUSED" if not enabled else "REAUTHORIZE" if grant != session else "ACTIVE")
            rows = db.execute("""SELECT close_ms,attempts,state,topics,message,seq FROM schedule_runs
                                 WHERE owner=? ORDER BY close_ms DESC LIMIT 12""", (owner,)).fetchall()
            if links is None:
                # Direct scheduler readers lack DeskStore's verified snapshot.
                links = {}
                if any(entry[2] == "DONE" for entry in rows):
                    events = self.desk.journal._verified(db, owner, window)[0]
                    try:
                        audit.recorded(events)
                    except ValueError:
                        links = scheduled_links(owner, events, audits_valid=False)
                    else:
                        links = scheduled_links(owner, events, audits_valid=True)
            history = [_history_row(*entry, links=links) for entry in rows]
            expires = self.accounts.session_window(*window)["session_expires"]*1000
            return dict(available=self.available, status=status, revision=revision, expires_ms=expires,
                        config=timing.validate(json.loads(config)) if config else dict(timing.DEFAULTS),
                        next_ms=ready if status == "ACTIVE" and ready < expires else None, history=history)

    def handle(self, cookie, body):
        if type(body) is dict and body.get("action") == "schedule":
            self._configure(cookie, body)
            body = {"action": "view"}
        links = {}
        result = self.desk.handle(cookie, body, self.research.report, links)
        if body["action"] not in ("assist", "watch", *EXPORTS):
            owner = result["owner"]
            try:
                status = self.view(cookie, owner, version=result["version"], links=links)
            except OverflowError as exc:
                if str(exc) != "TEAM_VERSION_CONFLICT":
                    raise
                # A worker committed between the two snapshots. Refresh only
                # the projection, never the command or the public market.
                links = {}
                result = self.desk.handle(cookie, {"action": "view"}, None, links)
                status = self.view(cookie, owner, version=result["version"], links=links)
            result["schedule"] = status
        return result

    @staticmethod
    def _advance(db, owner, config, now):
        ready = timing.next_ms(config, now)
        db.execute("UPDATE schedules SET ready_ms=?,due_ms=? WHERE owner=?",
                   (ready, ready-timing.LAG_MS, owner))

    def _claim(self, owner):
        with self.accounts._writer() as (db, _):
            now = self._now()
            row = db.execute("SELECT s.revision,s.config,s.due_ms,a.expires,a.created,a.retention_days " + _READY +
                             " AND s.owner=?", (now, now, owner)).fetchone()
            if not row:
                return
            revision, raw, close, *window = row
            self.accounts.session_window(*window)
            config = timing.validate(json.loads(raw))
            topics = timing.due(config, close)
            if not topics or now < close + timing.LAG_MS:
                raise ValueError("SCHEDULE_INVALID")
            db.execute("""INSERT OR IGNORE INTO schedule_runs VALUES(?,?,0,'RETRY',?,'',NULL)""",
                       (owner, close, json.dumps(topics)))
            attempts, state = db.execute("SELECT attempts,state FROM schedule_runs WHERE owner=? AND close_ms=?",
                                         (owner, close)).fetchone()
            if state not in ("RUNNING", "RETRY"):
                self._advance(db, owner, config, now)
                return
            if now >= close+INTERVAL_MS or attempts >= ATTEMPTS:
                late = now >= close+INTERVAL_MS
                message = ("실행 시간이 지났습니다. 누락 구간은 소급 실행하지 않습니다." if late else
                           "서버 응답 제한을 넘었습니다. 다음 예약을 확인하세요.")
                db.execute("UPDATE schedule_runs SET state=?,message=? WHERE owner=? AND close_ms=?",
                           ("SKIPPED" if late else "FAILED", message, owner, close))
                # A long outage occupies one row. Allow only the current close
                # on the next pass, even after a restart spanning many slots.
                self._advance(db, owner, config, now-now%INTERVAL_MS if late else now)
                return
            db.execute("""UPDATE schedule_runs SET state='RUNNING',attempts=attempts+1,
                          message='서버가 시세와 회의 기록을 확인하고 있습니다.' WHERE owner=? AND close_ms=?""",
                       (owner, close))
            db.execute("UPDATE schedules SET ready_ms=? WHERE owner=?", (min(now+LEASE_MS, close+INTERVAL_MS), owner))
            return _Claim(owner, revision, close, attempts+1, now, config, topics)

    def _authority(self, db, job):
        row = db.execute("""SELECT a.expires,a.created,a.retention_days,a.session,s.ready_ms,s.config
                            FROM schedules s JOIN account_access a ON a.id=s.owner AND a.session=s.session
                            JOIN schedule_runs r ON r.owner=s.owner AND r.close_ms=s.due_ms
                            WHERE s.owner=? AND s.enabled=1 AND s.revision=? AND s.due_ms=?
                              AND r.attempts=? AND r.state='RUNNING'""",
                         (job.owner, job.revision, job.close, job.attempt)).fetchone()
        if not row:
            raise PermissionError()
        *window, session, ready, config = row
        if (self._stop.is_set() or not job.start <= self._now() < ready
                or timing.validate(json.loads(config)) != job.config):
            raise PermissionError()
        self.accounts.session_window(*window)
        return window, session

    def _save(self, job, topics, message, *, batch=None, expected=None, failure=None, checked=None):
        with self.accounts._writer() as (db, _):
            window, session = self._authority(db, job)
            seq, earliest = None, job.start
            if batch:
                only = topics == ["audit"]
                due = timing.due(job.config, job.close)
                if (not topics or topics != [k for k in due if k in topics]
                        or ("audit" in topics and batch[-1][0] != "AUDIT")):
                    raise ValueError("SCHEDULE_SCOPE")
                seq, earliest = self.desk.journal._append_scheduled(
                    db, job.owner, window, session, expected, job.close, batch, audit_only=only, checked=checked)
            elif expected is not None:
                events, previous, _, _ = self.desk.journal._verified(db, job.owner, window)
                if expected != (len(events), previous):
                    raise OverflowError("TEAM_VERSION_CONFLICT")
            self._authority(db, job)
            now = self._now()
            if failure:
                state = "FAILED"
                if failure == "TEAM_CAPACITY":
                    db.execute("UPDATE schedules SET enabled=0,session=NULL,revision=revision+1 WHERE owner=?",
                               (job.owner,))
                elif job.attempt < ATTEMPTS and now + RETRY_MS < job.close+INTERVAL_MS:
                    state = "RETRY"
                else:
                    message += " 이번 마감의 추가 시도는 종료했습니다."
            else:
                state = "DONE" if batch else "SKIPPED"
            db.execute("""UPDATE schedule_runs SET state=?,topics=?,message=?,seq=?
                          WHERE owner=? AND close_ms=?""",
                       (state, json.dumps(topics), message, seq, job.owner, job.close))
            if state == "RETRY":
                db.execute("UPDATE schedules SET ready_ms=? WHERE owner=?", (now+RETRY_MS, job.owner))
            else:
                self._advance(db, job.owner, job.config, now)
            self.accounts.session_window(*window)
            if not job.start <= earliest <= now <= self._now() < min(job.start+LEASE_MS, job.close+INTERVAL_MS):
                raise ValueError("SCHEDULE_STALE")

    def _refresh(self, job):
        if self._stop.wait(1):
            raise PermissionError()
        with self._reader() as db:
            self._authority(db, job)
        return self.research.report()

    def _primary(self, job, events, catchup):
        """Share the chart and in-flight observer's eight refreshes per close."""
        report = self.research.report()
        # tick() serializes claims. A chart-only job may finish before an
        # older evaluation can use the observer, so carry spare reads over
        # to that job. Never share events, reports or authority between jobs.
        if self._primary_close != job.close:
            self._primary_close = job.close
            self._primary_remaining = 8
        oldest = None
        while self._primary_remaining:
            pending = report.get("pending", ())
            if report.get("status") == "CURRENT":
                # A chart can arrive before the journal check. Only a due
                # window outside that chart needs a matched observer to
                # recover older evidence. Never wait for a new observation.
                if not catchup or "bybit" not in pending or "bybit" in report.get("market_waits", {}):
                    break
                # A retry keeps the previous read error or poll incident
                # visible until it finishes. Wait only for this active worker.
                # A future-dated observation is also UNVERIFIED, but has no
                # corresponding read error and must not consume the budget.
                observer = report.get("observations", {}).get("bybit", {})
                status = observer.get("status")
                if not (status in ("PENDING", "DELAYED")
                        or (status == "UNVERIFIED" and "bybit" in report.get("failed", ()))
                        or (status == "FAILED" and (observer.get("incident") or {}).get("recovery") == "PENDING")):
                    break
                now = self._now()
                close, _, bars = audit.validated_market(report, now)
                if close != job.close:
                    break
                if oldest is None:
                    items = audit.audit_history(events, now)["audit"]["items"]
                    oldest = min((r["close_ms"] for r in items if r["status"] == "READY"), default=close)
                if (oldest >= bars[0]["timestamp_ms"]
                        or self._now()+1000 >= min(job.close+INTERVAL_MS, job.start+LEASE_MS)):
                    break
            elif not {"bybit", "market"}.intersection(pending):
                break
            self._primary_remaining -= 1
            report = self._refresh(job)
        return report

    def _run(self, job):
        with self._reader() as db:
            window, _ = self._authority(db, job)
            events, previous, _, _ = self.desk.journal._verified(db, job.owner, window)
        meetings = [k for k in job.candidates if k != "audit"]
        catchup = "audit" in job.candidates
        expected = (len(events), previous)
        if not meetings and not audit.has_due(events, job.close):
            # No extra market request, new meeting, or empty journal receipt.
            self._save(job, ["audit"], "평가 시점에 도달한 미평가 기록이 없습니다.", expected=expected)
            return
        # Never keep a SQLite writer open across a fetch or a specialist process.
        report = self._primary(job, events, catchup)
        # Optional research reads start only after BTC arrives, possibly at
        # the last poll. Give them a separate, equally bounded opportunity.
        # RSS also runs without peer or trade collection. It shares the same
        # eight refreshes per close and cannot cause a retry on its own.
        supplements = "peer_coverage" in report or "source_coverage" in report
        if (meetings and report.get("status") == "CURRENT" and self._awaited_peers != job.close
                and (supplements or "news" in report.get("pending", ()))):
            self._awaited_peers = job.close
            for _ in range(8):
                coverage = report.get("peer_coverage", {})
                sources = report.get("source_coverage", {})
                pending = report.get("pending", ())
                waiting = supplements and ("reference" in pending or
                    report.get("observations", {}).get("bybit", {}).get("status") == "PENDING")
                if (coverage.get("close_ms", job.close) != job.close
                        or sources.get("close_ms", job.close) != job.close
                        or not (coverage.get("collecting") or sources.get("collecting") or waiting
                                or "news" in pending)):
                    break
                report = self._refresh(job)
        if report.get("status") != "CURRENT" or report["market"]["close_ms"] != job.close:
            raise ValueError("SCHEDULE_WAIT")
        _market(report, dict(source="BYBIT", close_ms=job.close), clock=self.accounts.clock)
        now = self._now()
        topics, message, batch = [], "", []
        if meetings:
            # Both worker phases belong to one unpublished atomic batch.
            task = dict(action="research", expected=len(events), source="BYBIT", close_ms=job.close)
            with self.desk.activity.track(job.owner, task, scheduled=True):
                topics, message, batch = prepare(job.config, meetings, report, events, now)
        if batch or catchup:
            # Only prior matured observations. Today's results never enter the
            # independently frozen opinions of this meeting.
            try:
                assessment = audit.plan(events, report, now, **self.desk.audit_sources)
            except audit.AuditConflict as exc:
                notice = _deferrals(exc.counts) + " · 저장된 기록과 Bybit 확정봉을 대조하세요."
            except ValueError as exc:
                if str(exc) == "AUDIT_GAP":
                    notice = "과거 시세 누락으로 평가를 보류했습니다."
                elif str(exc) != "AUDIT_NOT_DUE":
                    raise
                else:
                    notice = "평가 시점에 도달한 미평가 기록이 없습니다." if catchup and not batch else ""
            else:
                if catchup:
                    topics = [*topics, "audit"] if batch else ["audit"]
                batch.append(("AUDIT", assessment.receipt))
                counts = assessment.counts()
                notice = " · ".join(filter(None, (f"이전 의견 {counts['scored']}건 사후 평가", _deferrals(counts))))
            if notice:
                message = " · ".join(filter(None, (message, notice)))
            if catchup and not batch:
                topics = [*topics, "audit"]
        checked = None
        if batch and batch[-1][0] == "AUDIT":
            checked = audit.CheckedAudit(events, batch[-1][1], self._now())
        self._save(job, topics, message, batch=batch, expected=expected, checked=checked)

    def _upcoming(self, db, now):
        # One public page per market close, regardless of the number of
        # accounts. No private payload, claim, session renewal or early run.
        age = now % INTERVAL_MS
        if not EARLY_START_MS <= age < EARLY_END_MS or getattr(self.research, "sources", None) is None:
            return None
        close = now - age
        ready = close + timing.LAG_MS
        rows = db.execute("""SELECT DISTINCT s.config FROM schedules s JOIN account_access a ON a.id=s.owner AND a.session=s.session
                            WHERE s.enabled=1 AND s.due_ms=? AND s.ready_ms=?
                            AND a.expires*1000>? AND (a.created+a.retention_days*86400)*1000>?
                            AND (a.expires-?)*1000<=?""",
                          (close, ready, ready, ready, SESSION_TTL, now))
        for raw, in rows:
            try:
                if any(k != "audit" for k in timing.due(json.loads(raw), close)):
                    return close
            except (ValueError, TypeError):
                continue
        return None

    def tick(self):
        if not self.available or not self._lock.acquire(blocking=False):
            return
        try:
            with self._reader() as db:
                now = self._now()
                upcoming = self._upcoming(db, now)
                owners = list(db.execute("SELECT s.owner " + _READY + " ORDER BY s.ready_ms LIMIT 32", (now, now)))
            if upcoming is not None and not self._stop.is_set():
                try:
                    self.research.prime_sources(upcoming)
                except Exception:
                    logging.warning("Early public trade sample unavailable")
            for owner, in owners:
                if self._stop.is_set():
                    break
                try:
                    job = self._claim(owner)
                    if job:
                        try:
                            self._run(job)
                        except PermissionError:
                            raise
                        except Exception as exc:
                            # Upstream details, paths, account IDs and credentials
                            # never belong in the execution log or HTTP response.
                            reason = str(exc) if str(exc) in _MESSAGES else "SCHEDULE_ERROR"
                            message = _MESSAGES.get(reason, "서버 분석을 완료하지 못했습니다. 기록과 자료를 확인하세요.")
                            self._save(job, job.candidates, message, failure=reason)
                except PermissionError:
                    pass  # Superseded, paused, signed out, or lease expired.
                except Exception:
                    logging.warning("Scheduled research deferred for one account")
        finally:
            self._lock.release()

    def _loop(self):
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.tick()
            except Exception:
                logging.warning("Scheduled research unavailable, retrying at next poll")

    @contextmanager
    def running(self):
        if not getattr(self.research, "public", False):
            yield
            return
        if self.available:
            raise RuntimeError("SCHEDULE_RUNNING")
        self._stop.clear()
        self._worker = Thread(target=self._loop, daemon=True, name="private-research")
        self._worker.start()
        try:
            yield
        finally:
            self._stop.set()
            self._worker.join()
