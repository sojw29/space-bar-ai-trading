"""Authenticated, rule-based desk commands for the seven paper-room analysts."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from http.cookies import CookieError
import json
import re
import sqlite3
from threading import Lock

from agents import analysis_audit as audit
from agents import analysis_committee_archive as committees
from agents import analysis_committee_direction as direction
from agents import analysis_paper_session as personal
from agents import analysis_research_evidence as evidence
from agents import analysis_risk_policy as risk
from agents import analysis_team_dialogue as dialogue
from agents import analysis_team_instructions as instructions
from agents import analysis_trade_review as trades
from agents.analysis_accounts import digest
from agents.analysis_desk_evidence import NAMES, discussion, run
from agents.analysis_sources import ledger_report
from agents.analysis_team_activity import Activity
from agents.analysis_team_roles import ROLES
from agents.analysis_team_scene import scene
from agents.analysis_team_store import REQUEST_ID, TeamStore, scheduled_links
from agents.analysis_team_session import project_agenda, research, summary
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK
from agents.paper_room_timing import slot_ms


ACTIONS = ("run", "ask", "convene", "submit")
RESEARCH = ("research", "review", "revise")
RECORDED = ("consult", "pause", "resume", "finish")
KINDS = tuple(action.upper() for action in ACTIONS)
HISTORY_LIMIT = 30
MEETING_PAGE = 10
BASE_FIELDS = {"action", "owner", "expected", "request_id"}
FIELDS = BASE_FIELDS | {"agent", "close_ms", "source"}
EXPORTS = ("archive", "trade_review", "order_review", "audit_history", "audit_check", "submission_evidence",
           "recall", "recall_library", "outcomes", "library", "meeting_entries")


def _validate(body):
    if type(body) is not dict or type(body.get("action")) is not str:
        raise ValueError("DESK_REQUEST_INVALID")
    action = body["action"]
    if action == "view" and set(body) == {"action"}:
        return
    if action == "watch":
        if (body.keys() != {"action", "owner"} or type(body["owner"]) is not str
                or not body["owner"].strip()):
            raise ValueError("DESK_REQUEST_INVALID")
        return
    if action in ("ask", "consult", "brief", "assist") and "question" in body:
        instructions.validate_text(body["question"])
    if action in ("assist", *EXPORTS):
        fields = {"action", "owner", "expected"}
        if action == "audit_history" and body.get("calls") is True:
            fields.add("calls")
            if body.get("anchors") is True:
                fields.add("anchors")
        if action == "meeting_entries":
            fields.update(("opening_seq", "before_seq"))
            if (type(body.get("opening_seq")) is not int or type(body.get("before_seq")) is not int
                    or not 0 < body["opening_seq"] < body["before_seq"] < 2**53):
                raise ValueError("DESK_REQUEST_INVALID")
        if action == "submission_evidence":
            fields.add("submission_seq")
            if body.get("ungraded") is True:
                fields.add("ungraded")
            if type(body.get("submission_seq")) is not int or not 0 < body["submission_seq"] < 2**53:
                raise ValueError("DESK_REQUEST_INVALID")
        if action == "audit_check" and body.get("preview") is True:
            fields.add("preview")
            if audit.valid_preview_page(body.get("preview_page"), body.get("expected")):
                fields.add("preview_page")
            elif body.get("offer_prefix") is True:
                fields.add("offer_prefix")
            elif body.get("offer_final") is True:
                fields.add("offer_final")
        if action == "archive" and body.get("coverage") is True:
            fields.add("coverage")
        if action == "assist":
            fields.add("question")
        if action in ("recall", "recall_library"):
            fields.add("round_seq")
            if type(body.get("round_seq")) is not int or not 0 < body["round_seq"] < 2**53:
                raise ValueError("DESK_REQUEST_INVALID")
        if (body.keys() != fields
                or type(body["owner"]) is not str
                or type(body["expected"]) is not int or body["expected"] < 0):
            raise ValueError("DESK_REQUEST_INVALID")
        return
    if (not BASE_FIELDS <= body.keys()
            or type(body["owner"]) is not str or type(body["request_id"]) is not str
            or not REQUEST_ID.fullmatch(body["request_id"])
            or type(body["expected"]) is not int or body["expected"] < 0):
        raise ValueError("DESK_REQUEST_INVALID")
    if action == "audit":
        if body.keys() == BASE_FIELDS or (body.keys() == BASE_FIELDS | {"prefix"} and audit.valid_prefix(body["prefix"])):
            return
        raise ValueError("DESK_REQUEST_INVALID")
    if action == "brief":
        dialogue.validate(body, BASE_FIELDS)
        return
    if action in personal.ACTIONS:
        personal.validate(body, BASE_FIELDS)
        return
    if action in risk.ACTIONS:
        if body.keys() != (BASE_FIELDS | {"limits"} if action == "risk_set" else BASE_FIELDS):
            raise ValueError("RISK_INVALID")
        if action == "risk_set":
            risk.validate_limits(body["limits"])
        return
    question_action = action in ("ask", "consult")
    fields = FIELDS | {"question"} if question_action else FIELDS
    if action == "research" and "purpose" in body:
        from agents.analysis_meeting_purposes import PURPOSES
        if type(body["purpose"]) is not str or body["purpose"] not in PURPOSES:
            raise ValueError("DESK_REQUEST_INVALID")
        fields = fields | {"purpose"}
    if (action not in (*ACTIONS, *RESEARCH, *RECORDED)
            or set(body) != fields
            or type(body["close_ms"]) is not int or not 0 < body["close_ms"] < 2**53
            or body["source"] not in ("CSV", "BYBIT") or type(body["agent"]) is not str):
        raise ValueError("DESK_REQUEST_INVALID")
    if action == "consult":
        allowed = ROLES
    elif action in ("run", "ask"):
        allowed = (*NAMES, "ALL")
    else:
        allowed = ("ALL",)
    if body["agent"] not in allowed:
        raise ValueError("DESK_REQUEST_INVALID")
    if question_action and body["agent"] == "ALL":
        raise ValueError("DESK_QUESTION_INVALID")


def _active(events):
    for event in reversed(events):
        if event["kind"] == "SUBMIT":
            return None
        if event["kind"] == "CONVENE":
            return {key: event["data"][key] for key in ("meeting_id", "source", "close_ms")}
    return None


def meeting_coverage(events, now):
    """Trace every 7-seat call in a verified owner journal, never infer a missing submission.

    The stored opening opinion is descriptive. Only SUBMIT can get a score or
    paper order. Older journals without provable links can still export audits.
    """
    calls, seen = [], set()
    current = token = None
    for event in events:
        kind = event["kind"]
        if kind not in KINDS:
            continue
        data = event["data"]
        link = data.get("meeting_id")
        source, close = data.get("source"), data.get("close_ms")
        same = current is not None and current["source"] == source and current["close_ms"] == close
        if kind == "CONVENE":
            if (same or type(link) is not str or link != event.get("request_id")
                    or not REQUEST_ID.fullmatch(link) or link in seen or source not in ("CSV", "BYBIT")
                    or type(close) is not int or not 0 < close <= event["created_ms"] or close % INTERVAL_MS):
                return None
            rows = data.get("rows")
            chair = rows.get("COMMANDER") if isinstance(rows, dict) else None
            if (not isinstance(chair, dict) or chair.get("agent") != "COMMANDER"
                    or chair.get("decision") not in ("LONG", "SHORT", "WAIT")):
                return None
            if current is not None:
                current["state"] = "REPLACED"
            token = link
            seen.add(token)
            current = dict(seq=event["seq"], created_ms=event["created_ms"], source=source, close_ms=close,
                           state="OPEN", initial=chair["decision"], submit_seq=None, runs=0, questions=0)
            calls.append(current)
        elif not same:
            if link is not None or kind == "SUBMIT":
                return None
        elif link != token or type(close) is not int:
            return None
        elif kind == "SUBMIT":
            current.update(state="SUBMITTED", submit_seq=event["seq"])
            current = token = None
        else:
            current["runs" if kind == "RUN" else "questions"] += 1
    if current and current["source"] == "BYBIT" and now >= current["close_ms"] + INTERVAL_MS:
        current["state"] = "EXPIRED"
    return calls[::-1]


def _desk_entry(event):
    data = {k: v for k, v in event["data"].items() if k not in ("audit_bars", "audit_quote_id")}
    return dict(event, data=data)


def _meeting(events, start, now):
    """Bind a call to its own opening, even across repeated sessions on the same candle."""
    if not 0 <= start < len(events) or events[start]["kind"] != "CONVENE":
        return None
    group = []
    for i in range(start, len(events)):
        event = events[i]
        if i > start and event["kind"] == "CONVENE":
            break
        if event["kind"] in KINDS:
            group.append(event)
        if event["kind"] == "SUBMIT":
            break
    # Reuse the audit's checks of the opening request, venue, candle and
    # meeting IDs. Standalone requests for a different candle have no link.
    if not meeting_coverage(group, now):
        return None
    opening = group[0]
    final = group[-1] if group[-1]["kind"] == "SUBMIT" else None
    entries = [e for e in group if e["kind"] in ("ASK", "RUN")
               and e["data"].get("meeting_id") == opening["request_id"]]
    return opening, final, entries


def _meeting_entries(events, now, opening_seq, before_seq):
    if before_seq > len(events) + 1:
        raise ValueError("DESK_REQUEST_INVALID")
    group = _meeting(events, opening_seq - 1, now)
    if group is None:
        raise ValueError("DESK_MEETING_REQUIRED")
    earlier = [e for e in reversed(group[2]) if e["seq"] < before_seq]
    items = [_desk_entry(e) for e in earlier[:MEETING_PAGE]]
    return dict(opening_seq=opening_seq, before_seq=before_seq, remaining=len(earlier)-len(items), items=items)


def _meeting_history(desk, now):
    """Keep the last call readable without expanding the recent-events window."""
    if len(desk) <= HISTORY_LIMIT:
        return None
    start = next((i for i in range(len(desk)-1, -1, -1) if desk[i]["kind"] == "CONVENE"), None)
    if start is None or start >= len(desk) - HISTORY_LIMIT:
        return None
    group = _meeting(desk, start, now)
    if not group:
        return None
    opening, final, entries = group
    first_visible = desk[-HISTORY_LIMIT]["seq"]
    return dict(opening=_desk_entry(opening), final=_desk_entry(final) if final else None,
                omitted=sum(e["seq"] < first_visible for e in entries))


def _retry(body, events):
    # Do not rerun research on a transport retry. The clock, market or even
    # the active meeting may have changed since the original commit.
    for event in reversed(events):
        if event["request_id"] == body["request_id"]:
            match = event["kind"] == body["action"].upper() or (
                event["kind"] == "RISK_TRIP" and body["action"] == "risk_resume")
            if (match and event["seq"] == body["expected"] + 1
                    and (body["action"] != "research" or ("purpose" in body) == ("purpose" in event["data"]))
                    and (body["action"] != "audit" or ("prefix" in body) == ("prefix" in event["data"]))
                    and all(event["data"].get(k) == body[k] for k in body.keys() - BASE_FIELDS)):
                return True
            raise OverflowError("TEAM_REQUEST_CONFLICT")
    if len(events) != body["expected"]:
        raise OverflowError("TEAM_VERSION_CONFLICT")
    return False


def _market(report, body, *, clock=None):
    if type(report) is not dict or report.get("status") not in ("CURRENT", "HISTORY", "DELAYED"):
        raise ValueError("DESK_REPORT_INVALID")
    if report["status"] == "DELAYED":
        raise ValueError("DESK_DELAYED")
    market = report.get("market")
    if (report.get("symbol") != "BTCUSDT" or report.get("source") not in ("CSV", "BYBIT")
            or report.get("paper_only") is not True or report.get("orders_enabled") is not False
            or report.get("live_trading_approved", False) is not False
            or type(market) is not dict or type(market.get("bars")) is not list
            or type(market.get("close_ms")) is not int
            or type(report.get("asof")) is not str):
        raise ValueError("DESK_REPORT_INVALID")
    # The public workspace can still be displaying the CSV archive while
    # waiting for its first public close. It must never be labelled live.
    history = report["status"] == "HISTORY"
    source = "CSV" if history else report["source"]
    if source != body["source"] or market["close_ms"] != body["close_ms"]:
        raise ValueError("DESK_MARKET_CHANGED")
    try:
        stamp = datetime.fromisoformat(report["asof"])
        if stamp.utcoffset() is None or (clock is not None and stamp.timestamp() > clock()):
            raise ValueError("DESK_REPORT_INVALID")
        slot = slot_ms(stamp)
    except (ValueError, OverflowError, OSError):
        raise ValueError("DESK_REPORT_INVALID") from None
    if slot < market["close_ms"] or (not history and (source != "BYBIT" or slot != market["close_ms"])):
        raise ValueError("DESK_REPORT_INVALID")
    return market


def _answer(row, question):
    """Match bounded topics to evidence fields, without executing the text."""
    past = direction.query(question)
    if past is not None and past.kind == "REVISIONS":
        return direction.REVISIONS_GUIDE
    if past is not None and past.kind == "REVISION":
        return direction.REVISION_GUIDE
    if past is not None and past.kind == "PATTERNS":
        return direction.PATTERN_GUIDE
    if past is not None and past.kind == "SUBMIT":
        return "연구 탭에서 MEMORY에게 질문하세요. " + direction.SUBMISSION_GUIDE
    if instructions.correlation_question("".join(question.split())):
        return "수익률 상관계수는 연구 탭의 15인 QUANT에게 질문하세요. 기존 7인 예측에는 반영하지 않습니다."
    parts = [f'{row["agent"]} 규칙 기반 답변 · {row["decision"]} · {row["result"]}']
    for words, field in (
        (("근거", "왜", "이유", "판단"), "evidence"),
        (("반대", "반박", "반례", "약점"), "counter"),
        (("위험", "리스크", "거부"), "risk"),
        (("무효", "변경", "조건", "바뀌", "재검토"), "invalid_if"),
        (("역할", "업무", "담당"), "task"),
    ):
        if any(word in question for word in words):
            parts.append(row[field])
    if any(word in question for word in ("계산", "지표", "수치", "값", "데이터")):
        metrics = ", ".join(f"{key} {value}" for key, value in row["metrics"].items())
        parts.append(metrics or "확인 가능한 지표가 없습니다.")
    if len(parts) == 1:
        parts.extend((row["evidence"], "근거, 지표, 반대 의견, 위험, 무효 조건을 질문할 수 있습니다."))
    return " ".join(parts)


def _analyze(body, report, active):
    market = _market(report, body)
    action, agent = body["action"], body["agent"]
    same = active and all(active[k] == body[k] for k in ("close_ms", "source"))
    meeting_id = active["meeting_id"] if same else None
    if action == "convene":
        if same:
            raise ValueError("DESK_MEETING_OPEN")
        meeting_id = body["request_id"]
    if action == "submit" and not same:
        raise ValueError("DESK_MEETING_REQUIRED")

    # A re-run in committee must update the objections and COMMANDER's
    # conclusion from one fresh snapshot, without combining old peer rows.
    committee = action in ("convene", "submit") or (action == "run" and same)
    rows = run(market, "ALL") if committee or agent == "ALL" else {agent: run(market, agent)}
    question = body.get("question")
    return dict(agent=agent, source=body["source"], close_ms=market["close_ms"], symbol=report["symbol"],
                asof=report["asof"], status=report["status"], rows=rows, meeting_id=meeting_id,
                discussion=discussion(rows) if committee else [], question=question,
                answer=_answer(rows[agent], question) if action == "ask" else None)


class DeskStore:
    def __init__(self, accounts, *, history=None, audit_bridge=None, reconcile=None, classifier=None):
        self.classifier = classifier
        self.history = history
        self.audit_bridge = audit_bridge
        self.reconcile = reconcile
        self.accounts = accounts
        self.journal = TeamStore(accounts)
        self.activity = Activity()
        self._export_slot = Lock()

    @property
    def audit_sources(self):
        return dict(history=self.history, audit_bridge=self.audit_bridge, reconcile=self.reconcile)

    def _session(self, cookie):
        # Resolve the owner for a cookie-only view. Never create a session,
        # touch the archive or renew a cookie. TeamStore rechecks authorization
        # inside its read snapshot and again inside the write transaction.
        # SimpleCookie otherwise takes the last of two session tokens in
        # one header. Never resolve an ambiguous request to either account.
        key = rf"(?:^|[;\s]){re.escape(self.accounts.name)}\s*="
        if type(cookie) is not str or len(re.findall(key, cookie)) != 1:
            raise PermissionError()
        try:
            session = self.accounts.session(cookie)
        except CookieError:
            raise PermissionError() from None
        uri = self.accounts.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            row = db.execute("SELECT id,expires,created,retention_days FROM account_access WHERE session=?", (session,)).fetchone()
        if not row:
            raise PermissionError()
        return row

    def handle(self, cookie, body, report, schedule_refs=None):
        _validate(body)
        owner, *window = self._session(cookie)
        if body.get("owner", owner) != owner:
            raise PermissionError()
        # An old job cannot follow an owner across a logout or login change,
        # even if the account, version and expiry second are unchanged.
        scope = None
        if body["action"] in ("watch", "brief", "consult", *RESEARCH):
            session = self.accounts.session(cookie)
            scope = digest("answering-v1:" + session)
        if body["action"] == "watch":
            head = self.journal.watch(cookie, owner)
            head.update(self.activity.hints(owner, head["version"], scope))
            return dict(owner=owner, paper_only=True, orders_enabled=False, **head)
        if body["action"] in EXPORTS:
            # Limit full-journal scans without occupying the research worker,
            # a write transaction, or the protective actions' execution path.
            self.accounts.session_window(*window)
            if not self._export_slot.acquire(blocking=False):
                raise OverflowError("RESEARCH_BUSY")
            try:
                key = body["action"]
                if key == "audit_check":
                    events, can_save = self.journal.read_for_audit_check(cookie, owner)
                else:
                    events = self.journal.read(cookie, owner)
                if body["expected"] != len(events):
                    raise OverflowError("TEAM_VERSION_CONFLICT")
                now = int(self.accounts.clock() * 1000)
                extra = {}
                render = {"archive": committees.archive, "library": committees.library, "trade_review": trades.review,
                          "outcomes": trades.outcomes,
                          "order_review": trades.order_review, "audit_history": audit.audit_history,
                          "meeting_entries": lambda rows, stamp: _meeting_entries(
                              rows, stamp, body["opening_seq"], body["before_seq"]),
                          "submission_evidence": lambda rows, stamp: audit.submission_evidence(
                              rows, stamp, body["submission_seq"]),
                          "recall": lambda rows, stamp: committees.recall(rows, stamp, body["round_seq"]),
                          "recall_library": lambda rows, stamp: committees.recall_library(rows, stamp, body["round_seq"])}
                try:
                    if key == "archive" and body.get("coverage") is True:
                        result, extra["coverage"] = committees.archive_with_coverage(events, now)
                    elif key == "submission_evidence" and body.get("ungraded") is True:
                        result = audit.submission_evidence(events, now, body["submission_seq"], ungraded=True)
                    elif key == "audit_check":
                        snapshot = report()
                        now = int(self.accounts.clock() * 1000)
                        result = audit.readiness(events, snapshot, now, can_save=can_save,
                                                 preview=body.get("preview", False),
                                                 offer_prefix=body.get("offer_prefix", False),
                                                 offer_final=body.get("offer_final", False),
                                                 preview_page=body.get("preview_page", 0), **self.audit_sources)
                        if int(self.accounts.clock() * 1000) >= result["close_ms"] + INTERVAL_MS:
                            raise ValueError("AUDIT_STALE")
                    else:
                        result = render[key](events, now)
                        if key == "audit_history" and body.get("calls") is True:
                            extra["calls"] = meeting_coverage(events, now)
                            if body.get("anchors") is True:
                                extra["anchors"] = audit.submission_anchors(events, result)
                finally:
                    # Even availability errors must not disclose a round after revocation.
                    self.journal.check_snapshot(cookie, owner, events, now)
                return {key: result, **extra, "owner": owner, "version": len(events),
                        "paper_only": True, "orders_enabled": False}
            finally:
                self._export_slot.release()
        capacity = {}
        if body["action"] == "audit" and "prefix" in body:
            events, can_save = self.journal.read_for_audit_check(cookie, owner)
            capacity = dict(prefix=body["prefix"], can_save=can_save)
        else:
            events = self.journal.read(cookie, owner)
        if body["action"] == "assist":
            if body["expected"] != len(events):
                raise OverflowError("TEAM_VERSION_CONFLICT")
            return dict(suggestion=instructions.route(body["question"], provider=self.classifier),
                        owner=owner, version=len(events), paper_only=True, orders_enabled=False)
        diagnostics = {}
        if body["action"] != "view" and not _retry(body, events):
            if body["action"] == "consult" or body["action"] == "brief" and body["task"] != "VERIFY":
                # Reject a copied private identifier before any temporary hint.
                self.journal._check_private(owner, cookie, session, json.dumps(body["question"], ensure_ascii=False))
            # A pause, question about a saved opinion, or closure must work
            # during an upstream outage. No new evidence is accepted here.
            check = None
            snapshot = None if body["action"] in (*RECORDED, *risk.ACTIONS, "paper_cancel", "brief") else report()
            if body["action"] in RESEARCH:
                market = _market(snapshot, body, clock=self.accounts.clock)
                if (body["action"] in ("research", "revise") and snapshot["status"] == "CURRENT"
                        and audit.conflicts_with_history(events, market["bars"])):
                    raise ValueError("DESK_PRICE_CONFLICT")
            if body["action"] == "audit":
                now = int(self.accounts.clock()*1000)
                try:
                    plan = audit.plan(events, snapshot, now, **self.audit_sources, **capacity)
                except ValueError:
                    self.journal.check_snapshot(cookie, owner, events, now)
                    raise
                data = plan.receipt
                if plan.missing or plan.conflicts or plan.remaining:
                    diagnostics["audit_queue"] = plan.counts()
                # The terminal confirmation already passed the same owner,
                # exact price-window and zero-exposure checks during planning.
                check = audit.CheckedAudit(events, data, now) if audit.final_receipt(data) else audit.validate_commit
            elif body["action"] == "brief":
                data = dialogue.prepare(body, events, activity=self.activity, scope=scope)
            elif body["action"] in personal.ACTIONS:
                book = personal.Personal(events)
                data = book.prepare(body, events, snapshot, int(self.accounts.clock()*1000), self.history)
                if body["action"] == "paper_buy" and audit.conflicts_with_history(events, data["bars"]):
                    raise ValueError("DESK_PRICE_CONFLICT")
                check = book.validate_commit
            elif body["action"] in risk.ACTIONS:
                # Only resume asks for evidence. Stop and limit changes
                # must still work without a price feed.
                data = risk.change(body, events, lambda: ledger_report(report()), self.accounts.clock)
            elif body["action"] in RESEARCH:
                with self.activity.track(owner, body, scope=scope):
                    data = research(body, snapshot, events)
            elif body["action"] in RECORDED:
                data = research(body, snapshot, events, activity=self.activity, scope=scope)
            else:
                data = _analyze(body, snapshot, _active(events))
                if body["action"] == "submit":
                    personal.attach_check(data, snapshot, events, int(self.accounts.clock()*1000))
                    bars = snapshot["market"]["bars"]
                    if data["status"] == "CURRENT" and len(bars) >= LOOKBACK:
                        if audit.conflicts_with_history(events, bars[-LOOKBACK:]):
                            raise ValueError("DESK_PRICE_CONFLICT")
                        data["audit_bars"] = deepcopy(bars[-LOOKBACK:])
                        quote_id = audit.submission_quote(data, snapshot)
                        if quote_id:
                            data["audit_quote_id"] = quote_id
            kind = body["action"].upper()
            if kind == "RISK_RESUME" and data.get("trip"):
                kind = "RISK_TRIP"
            try:
                event = self.journal.append(cookie, owner, expected=body["expected"],
                                            request_id=body["request_id"], kind=kind,
                                            data=data, check=check)
            except OverflowError:
                diagnostics.clear()
                # Simultaneous identical requests can have different report
                # timestamps. Only the already committed command may win.
                events = self.journal.read(cookie, owner)
                if not _retry(body, events):
                    raise
            else:
                events.append(event)
        if body["action"] == "risk_resume":
            committed = events[body["expected"]]
            if committed["kind"] == "RISK_TRIP":
                raise risk.ReleaseDenied([committed["data"]["trip"]], recorded=True)
        desk = [e for e in events if e["kind"] in KINDS]
        visible = [_desk_entry(e) for e in desk[-HISTORY_LIMIT:]]
        now = int(self.accounts.clock()*1000)
        history = _meeting_history(desk, now)
        if history:
            diagnostics["meeting_history"] = history
        # A failed audit replay must not hide a committed pause, protective
        # exit or emergency stop. Never display unverified results.
        try:
            assessment = audit.summary(events, now)
        except ValueError as exc:
            if str(exc) != "AUDIT_MISMATCH":
                raise
            assessment = None
        if events and events[-1]["kind"] == "AUDIT" and audit.final_receipt(events[-1]["data"]):
            diagnostics["audit_sealed"] = True
        if schedule_refs is not None:
            schedule_refs.update(scheduled_links(owner, events, audits_valid=assessment is not None))
        team = summary(events)
        # A damaged or legacy scene must not hide a risk stop or disrupt
        # authenticated access to the existing journal and minutes.
        try:
            projection = scene(events, team) if team else None
        except ValueError as exc:
            if str(exc) != "SCENE_MISMATCH":
                raise
            projection = None
        if team and projection:
            team.update(project_agenda(events, team))
            team.update(evidence.project(events, team))
        return dict(owner=owner, version=len(events), total=len(desk), events=visible,
                    scene=projection, scene_error="SCENE_MISMATCH" if team and not projection else None,
                    paper=personal.Personal(events).view(events, now), audit=assessment,
                    audit_error="AUDIT_MISMATCH" if assessment is None else None,
                    active=_active(desk), team=team, dialogue=dialogue.summary(events),
                    risk=risk.state(events, history=True),
                    paper_only=True, orders_enabled=False,
                    **diagnostics, **self.accounts.session_window(*window))
