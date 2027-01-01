"""Read-only attribution of a private V26 paper cycle to its exact submission.

The caller authenticates the journal. A six-bar price observation and the
owner's actual close-to-close fills have different clocks and units.
"""
from copy import deepcopy
from math import fsum, isclose, isfinite
from re import fullmatch

from agents.analysis_audit import _merge, _pin_orders, _pin_published, audit_history, recorded
from agents.analysis_audit_score import parse
from agents.analysis_paper_guard import _Denied, _personal
from agents.analysis_paper_session import KINDS, Personal, _proposal, _veto
from agents.analysis_risk_policy import state
from agents.analysis_team import canonical, verified_outcome
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


def _require(ok):
    if not ok:
        raise ValueError("TRADE_REVIEW_INVALID")


def _positive(value):
    return type(value) is int and 0 < value < 2**53


def _allocation(quote, snapshot, bars, policy):
    """Check the private allocation at this event, independently of fills."""
    # A quote and an order can agree with each other but not the owner's
    # capital. The original observer's balance is neither needed nor used.
    expected = _personal(snapshot, bars, policy["limits"])
    _require(quote["reasons"] == [] and
             canonical((quote["quantity"], quote["estimate"])) == canonical(expected))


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
        _allocation(proposal, snapshot, data["bars"], data["policy"])
    elif kind == "PAPER_SELL":
        _require(not pending and snapshot["close_ms"] == close and snapshot["quantity"] > 0)
    elif kind == "PAPER_SYNC":
        _require((pending or snapshot["quantity"] > 0)
                 and data.get("guard") in (None, "DAILY_STOP", "DRAWDOWN_HALT")
                 and (not data.get("guard") or (pending and pending["side"] == "BUY")))
        # A delayed sync can close the position before its last bar. The
        # resulting flat balance alone cannot prove uninterrupted coverage.
        bars, start = data["bars"], snapshot["close_ms"]
        bridged, indirect = data.get("bridged", 0), data.get("indirect", 0)
        _require(type(bars) is list and type(bridged) is int and type(indirect) is int
                 and 0 <= indirect <= bridged and 1 <= len(bars)-bridged <= 200
                 and start + len(bars)*I == close
                 and all(bar["timestamp_ms"] == start+i*I for i, bar in enumerate(bars)))


def _replay(events, now, *, include_orders, audit=None, screenings=None):
    _require(type(events) in (list, tuple) and _positive(now))
    indexed, last = {}, 0
    for seq, event in enumerate(events, 1):
        stamp = event["created_ms"]
        _require(_positive(event["seq"]) and seq == event["seq"] and _positive(stamp)
                 and last <= stamp <= now)
        indexed[seq], last = event, stamp

    assessed = recorded(events) if audit is None else audit["items"]
    grades = {r["seq"]: r for r in assessed if r["kind"] == "SUBMIT" and r["status"] == "SCORED"}
    windows = {r["seq"]: r["bars"] for e in events if e["kind"] == "AUDIT"
               for r in e["data"]["records"] if r["seq"] in grades}
    paper = Personal([])
    orders, settlements = [], []
    active = None
    for event in events:
        kind, data = event["kind"], event["data"]
        if kind == "SUBMIT" and screenings and event["seq"] in screenings:
            # Reuse the owner ledger exactly at publication, before later
            # orders, policy changes or a vote with the same timestamp.
            screenings[event["seq"]] = _screening(events, event["seq"], paper.book.snapshot())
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
    return orders[::-1], settlements[::-1], paper.book.snapshot()


_ERRORS = (LookupError, ValueError, TypeError, AttributeError, ArithmeticError,
           OSError, RecursionError, StopIteration)


def paper_windows(events, now):
    """Recover direct BYBIT observations from one authenticated paper journal.

    Reconcile the full ledger before extracting any prices. The audit verifier
    calls this function itself, so never consult a saved score during replay.
    """
    try:
        _replay(events, now, include_orders=False, audit={"items": []})
        result = {}
        window = None
        for event in events:
            data = event["data"]
            if event["kind"] == "PAPER_BUY":
                buy, submission = event["seq"], data["submission"]
                # _entry accepted either ELIGIBLE or a legacy UNPINNED
                # submission. The latter has no published price boundary.
                signal = events[submission-1]["data"]
                window = [] if "audit_bars" in signal else None
            elif event["kind"] == "PAPER_SYNC":
                bars = data["bars"]
                # _check_paper has checked continuity and the recovery counts.
                if data.get("bridged"):
                    window = None
                if window is None:
                    continue
                # Keep the publication candle and six subsequent closes.
                window.extend(bars[:7-len(window)])
                if len(window) == 7:
                    result[submission] = dict(paper_buy_seq=buy, paper_sync_seq=event["seq"],
                                              bars=deepcopy(window))
                    window = None
        return result
    except _ERRORS:
        raise ValueError("TRADE_REVIEW_INVALID") from None


def review(events, now):
    """Include every verified settlement as of now, newest journal commit first."""
    try:
        _, settlements, _ = _replay(events, now, include_orders=False)
        return dict(symbol="BTCUSDT", source="BYBIT", asof_ms=now, items=settlements)
    except _ERRORS:
        raise ValueError("TRADE_REVIEW_INVALID") from None


def _public_orders(orders):
    for order in orders:
        del order["event_seq"], order["recorded_ms"]
    return orders


def order_review(events, now):
    """All simulated orders, including never-filled and still open orders."""
    try:
        orders, _, _ = _replay(events, now, include_orders=True)
        return dict(symbol="BTCUSDT", source="BYBIT", asof_ms=now, items=_public_orders(orders))
    except _ERRORS:
        raise ValueError("ORDER_REVIEW_INVALID") from None


def _cycle(signal, orders, settlement):
    """One V26 submission, never a join by price window or decision alone."""
    item = dict(seq=signal["seq"], state="NO_ORDER", buy_seq=None, sell_seqs=[],
                settlement_seq=None, bought=0., sold=0., held=0., fees=0.)
    if not orders:
        _require(settlement is None)
        return item
    buy, *sales = orders
    _require(signal["decision"] == "LONG" and signal["source"] == "BYBIT"
             and buy["side"] == "BUY" and all(s["side"] == "SELL" for s in sales))
    settled = settlement["sync_seq"] if settlement else None
    _require(all(o["signal_ms"] == signal["close_ms"] and o["settled_seq"] == settled
                 and o["grade"] == signal["status"] for o in orders))
    buys = [h for h in buy["history"] if h["quantity"]]
    sells = [h for o in sales for h in o["history"] if h["quantity"]]
    bought = fsum(h["quantity"] for h in buys)
    sold = fsum(h["quantity"] for h in sells)
    fees = fsum(h["fee"] for h in buys + sells)
    held = bought - sold
    if abs(held) <= 1e-12:  # The personal ledger's flat-position tolerance.
        held = 0.
    active = orders[-1]["status"] in ("OPEN", "PARTIAL", "SETTLE_FIRST")
    if settlement:
        _require(buys and sells and not held and orders[-1]["status"] == "FILLED"
                 and settlement["opened_ms"] == buys[0]["at_ms"]
                 and settlement["closed_ms"] == sells[-1]["at_ms"]
                 and settlement["reason"] == orders[-1]["exit_reason"])
        # Actual fill prices already include spread and slippage.
        net = fsum(h["quantity"] * h["price"] for h in sells) - fsum(
            h["quantity"] * h["price"] for h in buys) - fees
        _require(isclose(settlement["fees"], fees, abs_tol=1e-9)
                 and isclose(settlement["net"], net, abs_tol=1e-8))
        status = "CLOSED"
    elif bought:
        _require(held > 0)
        status = "EXITING" if sales and active else "HELD"
    else:
        _require(not sales)
        status = "PENDING" if active else "UNFILLED"
    return dict(item, state=status, buy_seq=buy["seq"], sell_seqs=[o["seq"] for o in sales],
                settlement_seq=settled, bought=bought, sold=sold, held=held, fees=fees)


def _outcomes(events, now, *, include_screenings=False, screening_seq=None):
    """Reconcile all submissions and fills against one authenticated journal snapshot."""
    try:
        audit = audit_history(events, now)["audit"]
        _require(all(r["status"] != "INVALID" for r in audit["items"]))
        signals = [r for r in audit["items"] if r["kind"] == "SUBMIT"]
        screenings = {}
        if include_screenings or screening_seq is not None:
            ordered = {e["data"]["submission"] for e in events if e["kind"] == "PAPER_BUY"}
            screenings = {s["seq"]: None for s in signals
                          if (include_screenings or s["seq"] == screening_seq)
                          and s["seq"] not in ordered and s["source"] == "BYBIT" and s["decision"] == "LONG"
                          and s["status"] in ("PENDING", "READY", "SCORED")}
        orders, settlements, book = _replay(events, now, include_orders=True, audit=audit, screenings=screenings)
        if orders and audit["scored"]:
            # A different ballot may be the only one scored in this window.
            # Check the same pinned bars as audit admission, never borrowing
            # that ballot's grade or restricting subsequent protective exits.
            prices = {}
            for subject in audit["items"]:
                if subject["status"] == "SCORED":
                    # A chair assessment uses its original or revised round.
                    seq = subject["prior_seq"] if subject["kind"] == "REVIEW" else subject["seq"]
                    _pin_published(events[seq-1], prices)
            for event in events:
                if event["kind"] == "AUDIT":
                    for record in event["data"]["records"]:
                        _merge(prices, record["bars"])
            _pin_orders(events, prices)
            _require(None not in prices.values())
        grouped = {s["seq"]: [] for s in signals}
        for order in reversed(orders):
            grouped[order["submission"]].append(order)
        closed = {r["submission"]: r for r in settlements}
        _require(len(closed) == len(settlements) and closed.keys() <= grouped.keys())
        items = [_cycle(s, grouped[s["seq"]], closed.get(s["seq"])) for s in signals]
        for item in items:
            if item["state"] == "NO_ORDER" and screenings.get(item["seq"]):
                item["screening"] = screenings[item["seq"]]
        _require(isclose(book["quantity"], fsum(i["held"] for i in items), abs_tol=1e-12)
                 and isclose(book["fees"], fsum(i["fees"] for i in items), abs_tol=1e-9))
        return dict(format="SPACE_BAR_OUTCOMES_V1", asof_ms=now, audit=audit,
                    orders=orders, settlements=settlements, items=items), book
    except _ERRORS:
        raise ValueError("OUTCOME_INVALID") from None


_SHARED = {"ADMIN_STOP", "CALCULATION_FAILED", "CAPACITY_REJECTED", "DAILY_STOP",
           "DRAWDOWN_HALT", "EXPOSURE_REJECTED", "INVALID_BARS", "INVALID_LEDGER",
           "INVALID_POLICY", "MISSING_LEDGER", "POSITION_OPEN", "STALE_MARKET"}
_VETO_REASONS = _SHARED | {"INVALID_RISK", "MISSING_BARS", "MISSING_RISK", "VOLATILITY_VETO"}
_DIRECT_REASONS = _SHARED | {"ORDER_PENDING"}
_PRIVATE_DENIALS = {"ORDER_PENDING", "POSITION_OPEN", "DAILY_STOP", "DRAWDOWN_HALT",
                    "CAPACITY_REJECTED", "EXPOSURE_REJECTED", "INVALID_LEDGER"}


def _screening(events, seq, snapshot):
    """Report the original quote and any prior same-slot block, never owner intent.

    Replay direct personal limits on the ledger immediately before SUBMIT.
    A legitimate INVALID_LEDGER can concern a revised mark older than the
    retained bars. Omit it when not reproducible, never infer an approval.
    The same codes under SHIELD_VETO concern the independent observer. Its
    original balance and the complete input to evidence_id cannot be rebuilt
    from this price audit. Ignore contradictory or unsupported explanations
    without changing the stored submission, its price score or any order.
    """
    data = events[seq-1]["data"]
    quote = data.get("paper_check")
    if type(quote) is not dict:
        return None
    try:
        policy = state(events[:seq-1])
        reason = quote["reason"]
        _require(type(quote["policy_version"]) is int and quote["policy_version"] == policy["version"]
                 and type(reason) is str and quote["eligible"] is (reason == "READY"))
        if reason == "PAPER_STALE":
            _require(quote.keys() == {"reason", "eligible", "policy_version"})
            return dict(reason=reason, reasons=[])
        _require(quote.keys() == {"reason", "eligible", "policy_version", "reasons", "evidence_id",
                                  "quantity", "price", "estimate"}
                 and fullmatch("[0-9a-f]{64}", quote["evidence_id"])
                 and policy["halted"] == (reason == "ADMIN_STOP")
                 and all(type(v) in (int, float) and isfinite(v) and v >= 0
                         for v in (quote["price"], quote["quantity"], quote["estimate"])))
        price, details = quote["price"], quote["reasons"]
        _require(type(details) is list and (not price or price == data["audit_bars"][-1]["close"]))
        if reason == "READY":
            _require(price)
            _allocation(quote, snapshot, data["audit_bars"], policy)
            prefix = events[:seq]
            proposal = _proposal(prefix, snapshot, policy, prefix[-1]["created_ms"])
            _require(proposal and proposal["seq"] == seq)
            if not proposal["eligible"]:
                # The live rule gives a consumed slot priority. Cite the first
                # matching event, not the cancellation or a later review.
                block = proposal["reason"]
                _require(block in ("USED", "SHIELD_VETO"))
                cause = next(e for e in prefix if e["data"].get("close_ms") == data["close_ms"]
                             and (e["kind"] == "PAPER_BUY" if block == "USED" else _veto(e)))
                _require(cause["seq"] < seq)
                return dict(reason=reason, reasons=[], block=dict(reason=block, seq=cause["seq"]))
        else:
            _require(quote["quantity"] == quote["estimate"] == 0)
            if reason == "SHIELD_VETO":
                _require(price and 0 < len(details) <= len(_VETO_REASONS)
                         and all(type(r) is str and r in _VETO_REASONS for r in details)
                         and len(details) == len(set(details)))
            else:
                _require(reason in _DIRECT_REASONS and details == [reason])
                if reason in _PRIVATE_DENIALS:
                    _require(price)
                    try:
                        _personal(snapshot, data["audit_bars"], policy["limits"])
                    except _Denied as rejection:
                        _require(str(rejection) == reason)
                    else:
                        # A passing replay cannot stand in for a recorded denial.
                        return None
        return dict(reason=reason, reasons=list(details))
    except _ERRORS:
        return None


def outcomes(events, now):
    """Owner projection excludes internal order transitions and raw estimates."""
    report, _ = _outcomes(events, now, include_screenings=True)
    _public_orders(report["orders"])
    return report


def _buy_receipt(order):
    history = order["history"]
    last = history[-1] if history else None
    detail = {k: order[k] for k in ("seq", "created_ms", "quantity", "remaining", "status",
                                    "event_seq", "recorded_ms")}
    # Summing the partial lots separately may overshoot the order by one ULP.
    filled = order["quantity"] if order["status"] == "FILLED" else sum(r["quantity"] for r in history)
    return dict(detail, mode="MARKET" if order["limit"] is None else "LIMIT",
                filled=filled, fees=sum(r["fee"] for r in history),
                reason=last["reason"] if last else None,
                at_ms=last["at_ms"] if last else order["created_ms"])


def _sale_receipt(sales):
    """Latest sell state plus fees on actual fills of this submission only.

    A replacement order inherits the unfilled position, not the fills or
    fees of its predecessor. Never add expired remainders to the open one.
    """
    if not sales:
        return None
    latest = sales[0]  # _outcomes orders are newest first, already checked by _cycle.
    detail = {k: latest[k] for k in ("seq", "status", "exit_reason", "remaining",
                                     "event_seq", "recorded_ms")}
    return dict(detail, filled=fsum(h["quantity"] for h in latest["history"]),
                fees=fsum(h["fee"] for h in latest["history"] if h["quantity"]),
                count=len(sales), expired=sum(s["status"] == "EXPIRED" for s in sales),
                total_fees=fsum(h["fee"] for s in sales for h in s["history"] if h["quantity"]))


def submission_cycle(events, round_seq, original, number, *, screening=False, archive=False):
    """Reconcile just the requested MEMORY subject with the strictly prior ledger.

    A surviving price assessment cannot restore a missing private order.
    Ordinary requests require a retained SUBMIT. An explicit archive request
    resolves the original publication, never a proxy from a price assessment.
    """
    from agents.analysis_committee_archive import _submission
    from agents.analysis_submission_memory import _scope

    try:
        _require(_positive(number) and type(archive) is bool)
        saved = None
        if archive:
            from agents.analysis_submission_direction import _archived

            subject, _ = _archived(events, round_seq, original, number)
            if subject is None:
                return None
        else:
            memory, indexed = _scope(events, round_seq, original)
            matches = [r for r in memory if r["kind"] == "SUBMIT" and r["seq"] == number]
            if not matches:
                return None
            saved, = matches
            subject = indexed[number]
            if subject["created_ms"] >= saved["close_ms"] + I:
                return None
        cutoff = min(original["frame"]["close_ms"], original["frame"]["asof_ms"])
        prefix = [e for e in events[:round_seq-1] if e["created_ms"] < cutoff]
        _require(prefix[number-1] is subject)
        report, book = _outcomes(prefix, cutoff-1, screening_seq=number if screening else None)
        if archive:
            # _outcomes replayed the pinned bars and all seven original rows.
            signal, = [s for s in report["audit"]["items"] if s["seq"] == number]
            if signal["source"] != "BYBIT" or signal["status"] not in ("PENDING", "READY", "SCORED"):
                return None
        item, = [i for i in report["items"] if i["seq"] == number]
        orders = [o for o in report["orders"] if o["submission"] == number]
        entries = {number: _buy_receipt(orders[-1])} if orders else {}
        if saved is not None:
            _require(canonical(saved) == canonical(_submission(saved, prefix, cutoff, entries)))
            if "outcome" not in saved and (item["state"] == "CLOSED" or orders and "entry_order" not in saved):
                # Older frames may predate order evidence. Do not infer "no order".
                return None
        # A completed non-LONG ballot was never a buy candidate. WAIT is also
        # the sentinel for a failed analysis, so keep that case unclassified.
        commander = subject["data"]["rows"]["COMMANDER"]
        if screening and not orders and commander["status"] == "COMPLETE":
            item = dict(item, decision=commander["decision"])
        settlement = partial = None
        if item["state"] == "CLOSED":
            settlement, = [s for s in report["settlements"] if s["submission"] == number]
            if saved is not None:
                _require(settlement["sync_seq"] == saved["outcome"]["sync_seq"])
        elif item["sold"]:
            from agents.analysis_meeting_agenda import _partial_sale
            partial = _partial_sale(orders, report["settlements"], book)
        return dict(item=item, buy=entries.get(number), sale=_sale_receipt(orders[:-1]),
                    settlement=settlement, partial=partial)
    except _ERRORS:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def entry_receipts(events, cutoff):
    """Reconcile a strict journal prefix for research only. No raw fills leave this function."""
    try:
        prefix = []
        for event in events:
            _require(_positive(event["created_ms"]))
            if event["created_ms"] >= cutoff:
                break
            prefix.append(event)
        return _entry_receipts(prefix, cutoff)
    except _ERRORS:
        return {}


def _entry_receipts(prefix, cutoff, *, scored=None):
    """Use only price receipts verified for this exact prefix by the same caller."""
    try:
        if not any(e["kind"] == "PAPER_BUY" for e in prefix):
            return {}
        audit = None if scored is None else {"items": scored}
        orders, _, _ = _replay(prefix, cutoff-1, include_orders=True, audit=audit)
        receipts = {}
        for order in orders:
            if order["side"] != "BUY":
                continue
            submission = order["submission"]
            _require(submission not in receipts)
            receipts[submission] = _buy_receipt(order)
        return receipts
    except _ERRORS:
        # An unverified optional source must not block research or a protective exit.
        return {}
