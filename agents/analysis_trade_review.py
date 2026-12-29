"""Read-only attribution of a private V26 paper cycle to its exact submission.

The caller authenticates the journal. A six-bar price observation and the
owner's actual close-to-close fills have different clocks and units.
"""
from agents.analysis_audit import recorded
from agents.analysis_audit_score import parse
from agents.analysis_paper_session import Personal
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


def _item(meta, event, assessment, now):
    outcome = dict(event["data"]["outcome"], sync_seq=event["seq"], created_ms=event["created_ms"])
    owner_signal = dict(meta, symbol="BTCUSDT", created_ms=meta["published_ms"])
    _require(verified_outcome(owner_signal, outcome, now+1)
             and outcome["closed_ms"] <= event["data"]["close_ms"])
    result = dict(outcome, grade="UNPINNED", audit_seq=None, start_ms=None, end_ms=None, change_pct=None)
    if meta["status"] == "ELIGIBLE":
        result.update(start_ms=meta["start_ms"], end_ms=meta["end_ms"],
                      grade="READY" if meta["end_ms"] <= now else "PENDING")
    if assessment is not None:
        _require(meta["status"] == "ELIGIBLE" and all(assessment[k] == meta[k] for k in
                 ("seq", "kind", "decision", "published_ms", "close_ms", "start_ms", "end_ms")))
        result.update(grade="SCORED", audit_seq=assessment["audit_seq"], change_pct=assessment["change_pct"])
    return result


def review(events, now):
    """Include every verified settlement as of now, newest journal commit first."""
    try:
        _require(type(events) in (list, tuple) and _positive(now))
        indexed, last = {}, 0
        for seq, event in enumerate(events, 1):
            stamp = event["created_ms"]
            _require(_positive(event["seq"]) and seq == event["seq"] and _positive(stamp)
                     and last <= stamp <= now)
            indexed[seq], last = event, stamp

        # Reconcile every fill, cost and settlement digest. Personal.closed
        # only retains 30 rows and cannot be used as the historical record.
        Personal(events)
        grades = {r["seq"]: r for r in recorded(events) if r["kind"] == "SUBMIT"}
        windows = {r["seq"]: r["bars"] for e in events if e["kind"] == "AUDIT"
                   for r in e["data"]["records"] if r["seq"] in grades}
        items, used = [], set()
        submission = active = None
        for event in events:
            kind, data = event["kind"], event["data"]
            if kind in ("SUBMIT", "CONVENE"):
                submission = event if kind == "SUBMIT" else None
            if kind not in ("PAPER_BUY", "PAPER_SYNC", "PAPER_SELL"):
                continue
            close = data["close_ms"]
            _require(data["symbol"] == "BTCUSDT" and data["source"] == "BYBIT"
                     and _positive(close) and close % I == 0 and _positive(data["asof_ms"])
                     and close <= data["asof_ms"] <= event["created_ms"] < close+I
                     and canonical(data["policy"]) == canonical(state(events[:event["seq"]-1])))
            if kind == "PAPER_BUY":
                active = _entry(event, submission, indexed)
                _require(close not in used)
                used.add(close)
                prices = {b["timestamp_ms"]: b for b in windows.get(active["seq"], ())}
            elif kind == "PAPER_SYNC":
                _require(active and data["bars"][-1]["timestamp_ms"]+I == close)
                for bar in data["bars"]:
                    _require(prices.get(bar["timestamp_ms"], bar) == bar)
                if data["outcome"] is not None:
                    items.append(_item(active, event, grades.get(active["seq"]), now))
                    active = None
        return dict(symbol="BTCUSDT", source="BYBIT", asof_ms=now, items=items[::-1])
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, IndexError,
            OSError, RecursionError, StopIteration):
        raise ValueError("TRADE_REVIEW_INVALID") from None
