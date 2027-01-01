"""Owner-only V26 forward simulation. Source signals and reviewed team votes stay immutable.

The desk journal is the sole write boundary. A caller can select a submitted
signal and an execution model, never a price, fill, timestamp or position.
"""
from copy import deepcopy
from datetime import datetime

from agents.analysis_desk_evidence import run
from agents.analysis_paper_book import Book
from agents.analysis_paper_guard import check_bar, check_entry, check_feed
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_team import canonical, frame, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.paper_room import LOOKBACK, POLICY


ACTIONS = ("paper_buy", "paper_sell", "paper_sync", "paper_cancel")
KINDS = tuple(a.upper() for a in ACTIONS)


def validate(body, base):
    buy = body["action"] == "paper_buy"
    fields = base | {"submission", "mode"} if buy else base
    if set(body) != fields or (buy and (
            type(body["submission"]) is not int or not 0 < body["submission"] <= body["expected"]
            or body["mode"] not in ("MARKET", "LIMIT"))):
        raise ValueError("DESK_REQUEST_INVALID")


def _stamp(report, policy, now):
    try:
        f = frame(report, policy=policy if policy["version"] else None)
        if (f["status"] == "CURRENT" and f["source"] == "BYBIT"
                and f["asof_ms"] <= now < f["close_ms"] + I):
            return dict(close_ms=f["close_ms"], asof_ms=f["asof_ms"], policy=policy,
                        source=f["source"], symbol=f["symbol"])
    except (ValueError, LookupError, ArithmeticError, AttributeError, TypeError, OSError):
        pass
    raise ValueError("PAPER_STALE")


def _check(report, policy, snapshot):
    result = check_entry(report, policy, snapshot)
    # Pin the same inputs on both sides of the explicit user confirmation.
    return dict(reason=result["reason"], eligible=result["eligible"], price=result["price"],
                reasons=result["evidence"]["reasons"],
                quantity=result["quantity"], estimate=result["estimate"],
                evidence_id=identity(result["evidence"]), policy_version=policy["version"])


def _blocking_control(data):
    for role in data["opinions"]:
        flag = {"SHIELD": "veto", "EXECUTOR": "entry_blocked"}.get(role["agent"])
        if flag and (role["status"] != "OBSERVED" or role["metrics"].get(flag) is not False):
            return role
    return None


def _veto(event):
    data = event["data"]
    if data.get("source") != "BYBIT":
        return False
    if event["kind"] == "REVIEW":
        return data["review"]["shield_veto"]
    if event["kind"] in ("RESEARCH", "REVISE"):
        return _blocking_control(data) is not None
    return False


def _first_veto(events, close):
    return next((e for e in events if e["data"].get("close_ms") == close and _veto(e)), None)


def _recently_blocked(events, close):
    # A vote of the 15 is never interpreted as authorization. Respect an
    # explicit same-slot veto, including a failed control role, across rounds.
    return _first_veto(events, close) is not None


def slot_veto(events, close, now):
    """Explain the first same-candle block in an authenticated journal prefix.

    Presentation only. A missing or unverifiable explanation never lifts a
    veto and cannot be replaced with a later vote or today's observer state.
    """
    from agents.analysis_audit_score import parse
    from agents.analysis_team import Agent, calculate, unavailable
    from agents.analysis_team_controls import _REASONS

    try:
        event = _first_veto(events, close)
        if not event or event["kind"] not in ("RESEARCH", "REVISE"):
            return None
        seq = event["seq"]
        if (type(seq) is not int or not 0 < seq <= len(events) or events[seq-1] is not event
                or event["created_ms"] > now):
            return None
        meta, _, rows, _, _ = parse(event, dict(enumerate(events[:seq], 1)))
        if meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT":
            return None
        data = event["data"]
        row = _blocking_control(data)
        name = row["agent"]
        agent = Agent(name)
        observation = agent.observe(data["frame"])
        if row["status"] == "ERROR" and not row["metrics"]:
            # A failed worker has no computation to retry. Check only the
            # bounded failure record and its binding to the original inputs.
            reasons = row["missing"]
            if len(reasons) != 1 or reasons[0] not in ("TIMEOUT", "WORKER_START", "ANALYSIS_FAILED"):
                return None
            expected = agent.analyze(observation, lambda _: unavailable(reasons[0], error=True))
        else:
            reasons = row["metrics"]["reasons"]
            if not reasons or not all(r in _REASONS for r in reasons):
                return None
            expected = agent.analyze(observation, calculate)
        if expected["opinion_id"] != rows[name]["opinion_id"]:
            return None
        return dict(seq=seq, agent=name, reasons=list(reasons))
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError, RecursionError):
        return None


def attach_check(data, report, events, now):
    """A failed or missing quote cannot suppress the original committee minutes."""
    if data["status"] != "CURRENT" or data["rows"]["COMMANDER"]["decision"] != "LONG":
        return
    policy = risk_state(events)
    try:
        _stamp(report, policy, now)
        data["paper_check"] = _check(report, policy, Personal(events).book.snapshot())
    except (ValueError, LookupError, ArithmeticError, AttributeError, TypeError, OSError):
        data["paper_check"] = dict(eligible=False, reason="PAPER_STALE", policy_version=policy["version"])


def _proposal(events, snapshot, policy, now):
    submitted = next((e for e in reversed(events) if e["kind"] == "SUBMIT"), None)
    if not submitted:
        return None
    data = submitted["data"]
    decision = data["rows"]["COMMANDER"]["decision"]
    check = data.get("paper_check", {})
    close = data["close_ms"]
    reason = check.get("reason", "REVIEW_REQUIRED")
    if data["status"] != "CURRENT" or data["source"] != "BYBIT":
        reason = "HISTORY"
    elif decision != "LONG":
        reason = "NO_LONG"
    elif any(e["kind"] == "PAPER_BUY" and e["data"]["close_ms"] == close for e in events):
        reason = "USED"
    elif policy["halted"]:
        reason = "ADMIN_STOP"
    elif check.get("policy_version", 0) != policy["version"]:
        reason = "POLICY_CHANGED"
    elif snapshot["pending"]:
        reason = "ORDER_PENDING"
    elif snapshot["quantity"]:
        reason = "POSITION_OPEN"
    elif not close <= submitted["created_ms"] <= now < close + I:
        reason = "STALE"
    elif any(e["kind"] == "CONVENE" for e in events[submitted["seq"]:]):
        reason = "REVIEW_REQUIRED"
    elif _recently_blocked(events, close):
        reason = "SHIELD_VETO"
    return dict(seq=submitted["seq"], close_ms=close, source=data["source"], decision=decision,
                reason=reason, eligible=reason == "READY" and check.get("eligible") is True,
                reasons=check.get("reasons", []) if reason == check.get("reason") else [],
                policy_version=check.get("policy_version", 0),
                **{key: check.get(key, 0) for key in ("price", "estimate", "quantity")})


class Personal:
    """Replay prevalidated journal inputs. Do not use current market data during replay."""

    def __init__(self, events):
        self.book = Book()
        self.tail = []
        self.entered = None
        self.exit_reason = None
        self.cancel_due = None
        self.epochs = []
        self.basis = None
        self.closed = []
        for event in events:
            self.apply(event)

    def apply(self, event):
        kind, data, now = event["kind"], event["data"], event["created_ms"]
        changed = kind in ("RISK_SET", "RISK_STOP", "RISK_RESUME", "RISK_TRIP") or (
            kind in ("RESEARCH", "REVISE") and data.get("trip"))
        if self.epochs and (changed or _veto(event)):
            if changed:
                previous = self.epochs[-1]
                self.epochs.append(dict(version=event["seq"], effective_ms=now,
                                        halted=previous["halted"] if kind == "RISK_SET" else kind != "RISK_RESUME",
                                        limits=data.get("limits", previous["limits"])))
            s = self.book.snapshot()
            pending = s["pending"]
            if pending and pending["side"] == "BUY" and not self.cancel_due:
                reason = "SHIELD_VETO" if not changed else (
                    "POLICY_CHANGED" if kind == "RISK_SET" else "ADMIN_STOP")
                if now < max(pending["first_close_ms"], s["close_ms"] + I):
                    self.book.cancel(reason, at_ms=now)
                else:
                    # The user can immediately halt new entries, never undo
                    # an earlier close by changing limits before a manual sync.
                    self.cancel_due = (now, reason)
            return
        if kind not in KINDS:
            return
        if kind == "PAPER_CANCEL":
            if now >= data["deadline_ms"]:
                raise ValueError("PAPER_CANCEL_LATE")
            self.book.cancel("USER_CANCEL", at_ms=now)
            return
        if not data["close_ms"] <= data["asof_ms"] <= now < data["close_ms"]+I:
            raise ValueError("PAPER_STALE")
        policy = data["policy"]
        if kind == "PAPER_BUY":
            self.epochs = [policy]
            self.tail = data["bars"]
            if self.book.snapshot()["close_ms"] != data["close_ms"]:
                self.book.mark(self.tail[-1], policy)
            prior = self.book.snapshot()
            self.basis = dict(submission=data["submission"], signal_ms=data["close_ms"],
                              **{key: prior[key] for key in ("fees", "spread", "slippage", "realized")})
            self.book.open_order(seq=event["seq"], side="BUY", quantity=data["quantity"], created_ms=now,
                                 policy=policy, limit=data["limit"])
            return
        if kind == "PAPER_SELL":
            self.exit_reason = "USER_EXIT"
        else:
            receipt = self._advance(data)
            if any(canonical(data.get(k)) != canonical(v) for k, v in receipt.items()):
                raise ValueError("PAPER_RECEIPT_INVALID")
        s = self.book.snapshot()
        if self.exit_reason and s["quantity"] and not s["pending"]:
            self.book.open_order(seq=event["seq"], side="SELL", quantity=s["quantity"],
                                 created_ms=now, policy=policy)

    def _advance(self, data):
        outcome = None
        for bar in data["bars"]:
            end = bar["timestamp_ms"] + I
            # Work in the order the limits actually became effective. When
            # timestamps tie, the preceding bar was already closed.
            policy = next(p for p in reversed(self.epochs) if (p["effective_ms"] or 0) < end)
            self.tail = self.tail[1:] + [bar]
            s = self.book.snapshot()
            pending = s["pending"]
            if pending and pending["side"] == "BUY":
                guard = data.get("guard") if end == data["close_ms"] else None
                reason = guard or check_bar(self.tail, policy)
                if reason:
                    self.book.cancel(reason, at_ms=bar["timestamp_ms"] + I)
                    pending = None
            if pending:
                self.book.advance(bar, policy)
            else:
                self.book.mark(bar, policy)
            if self.cancel_due and end <= self.cancel_due[0] < end + I:
                at, reason = self.cancel_due
                if self.book.snapshot()["pending"]:
                    self.book.cancel(reason, at_ms=at)
                self.cancel_due = None
            after = self.book.snapshot()
            if not after["quantity"]:
                if s["quantity"]:
                    # Reconcile one flat-to-flat cycle, including every partial
                    # leg. Entry fees are already present in V149 realized P&L.
                    net = after["realized"] - self.basis["realized"]
                    costs = {key: after[key] - self.basis[key] for key in ("fees", "spread", "slippage")}
                    outcome = dict(submission=self.basis["submission"], signal_ms=self.basis["signal_ms"],
                                   opened_ms=self.entered, closed_ms=end, reason=self.exit_reason,
                                   gross=net+sum(costs.values()), net=net, **costs)
                    self.closed = [outcome, *self.closed[:29]]
                    self.basis = None
                self.entered = self.exit_reason = None
                continue
            if self.entered is None:
                self.entered = after["close_ms"]
            # Once triggered, an exit cannot be erased by a later rebound.
            # It will only be queued when this sync actually commits.
            if not self.exit_reason:
                self.exit_reason = self._protect(after, policy)
            if self.exit_reason and after["pending"] and after["pending"]["side"] == "BUY":
                self.book.cancel(self.exit_reason, at_ms=after["close_ms"])

        # Freeze the money and its evidence before a possible next order.
        # A future implementation cannot silently reprice a past settlement.
        return dict(outcome=outcome, settlement_id=identity(self.book.snapshot()))

    def _protect(self, s, policy):
        if s["daily_stopped"]:
            return "DAILY_STOP"
        if s["drawdown_halted"]:
            return "DRAWDOWN_HALT"
        change = s["price"]/s["average_entry"] - 1
        if change <= -POLICY["stop"]:
            return "STOP"
        if change >= POLICY["take"]:
            return "TAKE"
        if s["close_ms"] - self.entered >= (POLICY["max_holding_bars"]-1)*I:
            return "TIME_LIMIT"
        # A manual *entry* stop is not itself an instruction to liquidate.
        rows = run(dict(bars=self.tail, close_ms=s["close_ms"]), "ALL")
        apex = rows["APEX"]
        if (apex["status"] != "COMPLETE" or apex["metrics"]["거부권"] != "미발동"
                or apex["metrics"]["20봉 변동성(%)"] > policy["limits"]["volatility_bps"]/100):
            return "VOLATILITY_VETO"
        if rows["COMMANDER"]["decision"] == "SHORT":
            return "OPPOSING_CONSENSUS"
        return None

    def view(self, events, now):
        snapshot = self.book.snapshot()
        if self.cancel_due and snapshot["pending"]:
            snapshot["pending"]["status"] = "SETTLE_FIRST"
        proposal = _proposal(events, snapshot, risk_state(events), now)
        if proposal and proposal["reason"] == "SHIELD_VETO":
            if detail := slot_veto(events, proposal["close_ms"], now):
                proposal["slot_veto"] = detail
        return dict(snapshot, proposal=proposal, exit_reason=self.exit_reason, closed=self.closed,
                    paper_only=True, orders_enabled=False)

    def prepare(self, body, events, report, now, history=None):
        action = body["action"]
        s = self.book.snapshot()
        pending = s["pending"]
        if action == "paper_cancel":
            if not pending or pending["side"] != "BUY":
                raise ValueError("PAPER_ORDER_REQUIRED")
            # Cancellation cannot retroactively cherry-pick a completed fill.
            deadline = max(pending["first_close_ms"], s["close_ms"] + I)
            if now >= deadline:
                raise ValueError("PAPER_CANCEL_LATE")
            return dict(order=pending["seq"], deadline_ms=deadline)

        policy = risk_state(events)
        data = _stamp(report, policy, now)
        bars = report["market"]["bars"]
        if action == "paper_buy":
            proposal = _proposal(events, s, policy, now)
            if not proposal or not proposal["eligible"] or proposal["seq"] != body["submission"]:
                raise ValueError("PAPER_BLOCKED")
            submission = events[proposal["seq"]-1]
            check = _check(report, policy, s)
            if (data["close_ms"] != proposal["close_ms"] or not check["eligible"]
                    or canonical(check) != canonical(submission["data"]["paper_check"])
                    or canonical(run(report["market"], "ALL")) != canonical(submission["data"]["rows"])):
                raise ValueError("PAPER_STALE")
            return dict(data, submission=proposal["seq"], mode=body["mode"], bars=bars[-LOOKBACK:],
                        quantity=check["quantity"], evidence_id=check["evidence_id"],
                        limit=check["price"] if body["mode"] == "LIMIT" else None)

        known = {bar["timestamp_ms"]:bar for bar in self.tail}
        if any(known.get(b["timestamp_ms"], b) != b for b in bars):
            raise ValueError("PAPER_STALE")
        if action == "paper_sell":
            if pending or not s["quantity"]:
                raise ValueError("PAPER_POSITION_REQUIRED")
            if data["close_ms"] != s["close_ms"]:
                raise ValueError("PAPER_SETTLE_FIRST")
            return data
        if action != "paper_sync" or not (pending or s["quantity"]):
            raise ValueError("PAPER_ORDER_REQUIRED")
        if data["close_ms"] <= s["close_ms"]:
            raise ValueError("PAPER_NO_CHANGE")
        fresh = [b for b in bars if b["timestamp_ms"] >= s["close_ms"]]
        if fresh and fresh[0]["timestamp_ms"] > s["close_ms"] and history:
            try:
                recovery = history(self.tail, bars)
                if recovery:
                    extra, indirect = recovery
                    fresh = extra + fresh
                    validate_candles(fresh, now=datetime.fromisoformat(report["asof"]), min_bars=1)
                    data.update(bridged=len(extra), indirect=indirect)
            except (ValueError, LookupError, TypeError, ArithmeticError, OSError):
                raise ValueError("PAPER_GAP") from None
        if not fresh or fresh[0]["timestamp_ms"] != s["close_ms"]:
            raise ValueError("PAPER_GAP")
        guard = None
        if pending and pending["side"] == "BUY":
            # A later policy change can only cancel the unfilled remainder.
            # Verify the observer against the original policy up to that time.
            guard = check_feed(report, self.epochs[0] if self.cancel_due else policy)
            if guard not in (None, "DAILY_STOP", "DRAWDOWN_HALT"):
                raise ValueError("PAPER_STALE")
        data.update(bars=fresh, guard=guard)
        data.update(deepcopy(self)._advance(data))
        return data

    def validate_commit(self, event):
        # Run *inside* the owner/version-checked transaction. A new order
        # uses the actual commit stamp, not the time a slow request began.
        deepcopy(self).apply(event)
