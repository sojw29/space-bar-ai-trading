"""Read-only attribution of a private V26 paper cycle to its exact submission.

The caller authenticates the journal. A six-bar price observation and the
owner's actual close-to-close fills have different clocks and units.
"""
from agents.analysis_audit import recorded
from agents.analysis_audit_score import parse
from agents.analysis_paper_session import KINDS, Personal, _proposal
from agents.analysis_risk_policy import state
from agents.analysis_team import canonical, verified_outcome
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


def _require(ok):
    if not ok:
        raise ValueError("TRADE_REVIEW_INVALID")


def _positive(value):
    return type(value) is int and 0 < value < 2**53


def _entry(event, submission, indexed):
    """Confirm the original user-selected buy, even for pre-audit journals."""
    data = event["data"]
    _require(submission and _positive(data["submission"]) and data["submission"] == submission["seq"])
    signal = submission["data"]
    quote = signal["paper_check"]
    _require(quote["eligible"] is True and quote["reason"] == "READY"
             and quote["policy_version"] == data["policy"]["version"]
             and quote["evidence_id"] == data["evidence_id"]
             and quote["quantity"] == data["quantity"]
             and quote["price"] == data["bars"][-1]["close"]
             and data["mode"] in ("MARKET", "LIMIT")
             and data["limit"] == (quote["price"] if data["mode"] == "LIMIT" else None))
    meta, bars = parse(submission, indexed)[:2]
    _require(meta["status"] in ("ELIGIBLE", "UNPINNED") and meta["decision"] == "LONG"
             and meta["close_ms"] == data["close_ms"])
    if meta["status"] == "UNPINNED":
        # A saved buy window may corroborate the seven ballots. It must
        # never turn an unpinned signal into a forecast or modify history.
        candidate = dict(submission, data=dict(signal, audit_bars=data["bars"]))
        _require(parse(candidate, indexed)[0]["status"] == "ELIGIBLE")
    else:
        _require(canonical(bars) == canonical(data["bars"]))
    return meta


def _grade(meta, assessment, now):
    result = dict(grade="UNPINNED", audit_seq=None, start_ms=None, end_ms=None, change_pct=None)
    if meta["status"] == "ELIGIBLE":
        result.update(start_ms=meta["start_ms"], end_ms=meta["end_ms"],
                      grade="READY" if meta["end_ms"] <= now else "PENDING")
    if assessment is not None:
        _require(meta["status"] == "ELIGIBLE" and all(assessment[k] == meta[k] for k in
                 ("seq", "kind", "decision", "published_ms", "close_ms", "start_ms", "end_ms")))
        result.update(grade="SCORED", audit_seq=assessment["audit_seq"], change_pct=assessment["change_pct"])
    return result


def _item(meta, event, assessment, now):
    outcome = dict(event["data"]["outcome"], sync_seq=event["seq"], created_ms=event["created_ms"])
    owner_signal = dict(meta, symbol="BTCUSDT", created_ms=meta["published_ms"])
    _require(verified_outcome(owner_signal, outcome, now+1)
             and outcome["closed_ms"] <= event["data"]["close_ms"])
    return dict(outcome, **_grade(meta, assessment, now))


def _track(orders, paper, event, meta, grades, now):
    """Read each order at its own transition, before the 30-row display rolls over.

    The sole pending order can fill on at most three closes and can record
    a cancellation/expiry at the same instant as a partial fill. One sync
    may also issue the next protective sale, with a different order ID.
    """
    book = paper.book.snapshot()
    pending = book["pending"]
    if orders and orders[-1]["status"] in ("OPEN", "PARTIAL", "SETTLE_FIRST"):
        current = orders[-1]
        history = [r for r in reversed(book["history"]) if r["seq"] == current["seq"]]
        _require(len(history) <= 4 and history[:len(current["history"])] == current["history"])
        # A backfilled bar can precede the actual receipt by hours. Track the
        # event that made this order state observable, not the latest query.
        status = None
        if pending and pending["seq"] == current["seq"]:
            status = "SETTLE_FIRST" if paper.cancel_due else pending["status"]
        if status != current["status"] or current["history"] != history:
            current.update(event_seq=event["seq"], recorded_ms=event["created_ms"])
        current["history"] = history
        if status:
            current["remaining"] = pending["remaining"]
            current["status"] = status
            return
        _require(history and history[-1]["status"] in ("FILLED", "CANCELLED", "EXPIRED", "REJECTED"))
        current["status"] = history[-1]["status"]
        current["remaining"] = max(0., current["quantity"] - sum(r["quantity"] for r in history))
        if current["status"] == "FILLED":
            _require(current["remaining"] <= 1e-12)
            current["remaining"] = 0.
    if pending:
        _require(meta and pending["seq"] == event["seq"] and pending["created_ms"] == event["created_ms"])
        exit_reason = paper.exit_reason if pending["side"] == "SELL" else None
        orders.append(dict(pending, submission=meta["seq"], signal_ms=meta["close_ms"],
                           event_seq=event["seq"], recorded_ms=event["created_ms"],
                           exit_reason=exit_reason, history=[], **_grade(meta, grades.get(meta["seq"]), now)))


def _check_paper(event, prefix, paper):
    data, kind = event["data"], event["kind"]
    if kind == "PAPER_CANCEL":
        # Re-derive the permitted order number and deadline from the ledger.
        expected = paper.prepare(dict(action="paper_cancel"), prefix, None, event["created_ms"])
        _require(canonical(data) == canonical(expected))
        return
    close = data["close_ms"]
    _require(data["symbol"] == "BTCUSDT" and data["source"] == "BYBIT"
             and _positive(close) and close % I == 0 and _positive(data["asof_ms"])
             and close <= data["asof_ms"] <= event["created_ms"] < close+I
             and canonical(data["policy"]) == canonical(state(prefix)))
    snapshot = paper.book.snapshot()
    pending = snapshot["pending"]
    if kind == "PAPER_BUY":
        # A replay must honor the same-slot veto, the exact selected ballot
        # and the one-entry limit even for a subsequently cancelled order.
        proposal = _proposal(prefix, snapshot, data["policy"], event["created_ms"])
        _require(proposal and proposal["eligible"] and proposal["seq"] == data["submission"])
    elif kind == "PAPER_SELL":
        _require(not pending and snapshot["close_ms"] == close and snapshot["quantity"] > 0)
    elif kind == "PAPER_SYNC":
        _require((pending or snapshot["quantity"] > 0)
                 and data.get("guard") in (None, "DAILY_STOP", "DRAWDOWN_HALT")
                 and (not data.get("guard") or (pending and pending["side"] == "BUY"))
                 and data["bars"][-1]["timestamp_ms"] + I == close)


def _replay(events, now, *, include_orders):
    _require(type(events) in (list, tuple) and _positive(now))
    indexed, last = {}, 0
    for seq, event in enumerate(events, 1):
        stamp = event["created_ms"]
        _require(_positive(event["seq"]) and seq == event["seq"] and _positive(stamp)
                 and last <= stamp <= now)
        indexed[seq], last = event, stamp

    grades = {r["seq"]: r for r in recorded(events) if r["kind"] == "SUBMIT"}
    windows = {r["seq"]: r["bars"] for e in events if e["kind"] == "AUDIT"
               for r in e["data"]["records"] if r["seq"] in grades}
    paper = Personal([])
    orders, settlements = [], []
    active = None
    for event in events:
        kind, data = event["kind"], event["data"]
        if kind in KINDS:
            _check_paper(event, events[:event["seq"]-1], paper)
            if kind == "PAPER_BUY":
                active = _entry(event, indexed[data["submission"]], indexed)
                prices = {b["timestamp_ms"]: b for b in windows.get(active["seq"], ())}
            elif kind == "PAPER_SYNC":
                _require(active)
                for bar in data["bars"]:
                    _require(prices.get(bar["timestamp_ms"], bar) == bar)
        # Policy changes and SHIELD decisions can cancel a buy even when
        # there was no order command. Replay every event exactly once.
        paper.apply(event)
        if include_orders:
            _track(orders, paper, event, active, grades, now)
        if kind == "PAPER_SYNC" and data["outcome"] is not None:
            settlements.append(_item(active, event, grades.get(active["seq"]), now))
            active = None
    if include_orders:
        closed = {r["submission"]: r["sync_seq"] for r in settlements}
        for row in orders:
            row["settled_seq"] = closed.get(row["submission"])
    return dict(symbol="BTCUSDT", source="BYBIT", asof_ms=now,
                items=(orders if include_orders else settlements)[::-1])


_ERRORS = (LookupError, ValueError, TypeError, AttributeError, ArithmeticError,
           OSError, RecursionError, StopIteration)


def review(events, now):
    """Include every verified settlement as of now, newest journal commit first."""
    try:
        return _replay(events, now, include_orders=False)
    except _ERRORS:
        raise ValueError("TRADE_REVIEW_INVALID") from None


def order_review(events, now):
    """All simulated orders, including never-filled and still open orders."""
    try:
        result = _replay(events, now, include_orders=True)
        for order in result["items"]:
            del order["event_seq"], order["recorded_ms"]
        return result
    except _ERRORS:
        raise ValueError("ORDER_REVIEW_INVALID") from None


def entry_receipts(events, cutoff):
    """Reconcile a strict journal prefix for research only. No raw fills leave this function."""
    try:
        prefix = []
        for event in events:
            _require(_positive(event["created_ms"]))
            if event["created_ms"] >= cutoff:
                break
            prefix.append(event)
        if not any(e["kind"] == "PAPER_BUY" for e in prefix):
            return {}
        orders = _replay(prefix, cutoff-1, include_orders=True)["items"]
        receipts = {}
        for order in orders:
            if order["side"] != "BUY":
                continue
            submission = order["submission"]
            _require(submission not in receipts)
            history = order["history"]
            last = history[-1] if history else None
            detail = {k: order[k] for k in ("seq", "created_ms", "quantity", "remaining", "status",
                                            "event_seq", "recorded_ms")}
            # The last partial lot uses the engine's exact outstanding quantity.
            # Summing the lots separately may overshoot that order by one ULP.
            filled = order["quantity"] if order["status"] == "FILLED" else sum(r["quantity"] for r in history)
            receipts[submission] = dict(detail, mode="MARKET" if order["limit"] is None else "LIMIT",
                                        filled=filled,
                                        fees=sum(r["fee"] for r in history),
                                        reason=last["reason"] if last else None,
                                        at_ms=last["at_ms"] if last else order["created_ms"])
        return receipts
    except _ERRORS:
        # An unverified optional source must not block research or a protective exit.
        return {}
