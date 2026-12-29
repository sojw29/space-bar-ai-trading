"""Private forward observations, kept separate from orders and their P&L.

Only the server selects the window and prices. Keep the skipped bar for
continuity and six full subsequent candles to reproduce each measurement.
"""
from datetime import datetime, timezone

from agents.analysis_audit_score import parse, score_parsed
from agents.analysis_audit_stats import statistics
from agents.analysis_team import _ms, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.paper_room import LOOKBACK


_SUBJECTS = ("SUBMIT", "RESEARCH", "REVISE", "REVIEW")
_BATCH = 24
_ERRORS = (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, OSError)


def _time(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def _check(condition):
    if not condition:
        raise ValueError("AUDIT_MISMATCH")


def _merge(prices, bars):
    for bar in bars:
        _check(prices.setdefault(bar["timestamp_ms"], bar) == bar)


def _check_order_windows(events, records):
    """Don't append a grade that would invalidate an existing order review.

    A single open paper cycle always belongs to the last selected submission.
    Compare only its skipped bar and six observation bars, including volume.
    Never delay a protective sale or reinterpret previously committed fills.
    """
    windows = {r["seq"]: {bar["timestamp_ms"]: bar for bar in r["bars"]} for r in records}
    window = None
    for event in events:
        if event["kind"] == "PAPER_BUY":
            window = windows.get(event["data"]["submission"])
        elif window and event["kind"] == "PAPER_SYNC":
            for bar in event["data"]["bars"]:
                _check(window.get(bar["timestamp_ms"], bar) == bar)


def _receipt(event, by_seq, prices, results):
    data, stamp = event["data"], event["created_ms"]
    _check(data.keys() == {"version", "source", "symbol", "close_ms", "asof_ms", "records"}
           and type(data["version"]) is int and data["version"] == 1
           and data["source"] == "BYBIT" and data["symbol"] == "BTCUSDT"
           and type(data["close_ms"]) is int and type(data["asof_ms"]) is int
           and data["close_ms"] % I == 0
           and data["close_ms"] <= data["asof_ms"] <= stamp < data["close_ms"] + I
           and type(data["records"]) is list and 0 < len(data["records"]) <= _BATCH)
    cutoff = _time(data["asof_ms"])
    for entry in data["records"]:
        seq, bars = entry["seq"], entry["bars"]
        _check(entry.keys() == {"seq", "bars", "digest", "bridged", "indirect"}
               and type(seq) is int and 0 < seq < event["seq"] and seq not in results
               and type(entry["bridged"]) is int and type(entry["indirect"]) is int
               and 0 <= entry["indirect"] <= entry["bridged"] and len(bars) == 7)
        validate_candles(bars, now=cutoff, min_bars=7)
        parsed = parse(by_seq[seq], by_seq)
        _check(parsed[0]["status"] == "ELIGIBLE")
        _merge(prices, parsed[1])
        _merge(prices, bars)
        outcome = score_parsed(parsed, bars[1:], now=cutoff)
        _check(outcome["end_ms"] <= data["close_ms"] and identity(outcome) == entry["digest"])
        results[seq] = dict(outcome, audit_seq=event["seq"], recorded_ms=stamp,
                            bridged=entry["bridged"], indirect=entry["indirect"])


def _verified(events, *, before=None):
    by_seq, prices, results = {}, {}, {}
    for event in events:
        if before is not None and type(event.get("created_ms")) is int and event["created_ms"] >= before:
            raise ValueError("AUDIT_STALE")
        by_seq[event["seq"]] = event
        if event["kind"] == "AUDIT":
            try:
                _receipt(event, by_seq, prices, results)
            except _ERRORS:
                raise ValueError("AUDIT_MISMATCH") from None
    return by_seq, prices, results


def recorded(events):
    """Recheck persisted evidence and calculation before using results as memory."""
    return list(_verified(events)[2].values())


def _summary(events, now, *, complete):
    by_seq, _, graded = _verified(events)
    total, pending, items = 0, 0, []
    for seq, event in reversed(by_seq.items()):
        if event["kind"] not in _SUBJECTS:
            continue
        total += 1
        item = graded.get(seq) or parse(event, by_seq)[0]
        if item["status"] == "ELIGIBLE":
            pending += 1
            item["status"] = "READY" if item["end_ms"] <= now else "PENDING"
        if complete or len(items) < 30:
            items.append(item)
    return dict(items=items, total=total, scored=len(graded), pending=pending,
                statistics=statistics(graded.values()), paper_only=True, orders_enabled=False, used_for_book=False)


def summary(events, now):
    return _summary(events, now, complete=False)


def audit_history(events, now):
    """Project every subject from a verified owner snapshot, without fetching prices."""
    try:
        _check(type(now) is int and 0 < now < 2**53 and type(events) in (list, tuple))
        last = 0
        for seq, event in enumerate(events, 1):
            stamp = event["created_ms"]
            _check(type(event["seq"]) is int and event["seq"] == seq and type(stamp) is int
                   and 0 < stamp <= now and last <= stamp)
            last = stamp
        return dict(asof_ms=now, audit=_summary(events, now, complete=True))
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def validated_market(report, now):
    try:
        market = report["market"]
        close, stamp, bars = market["close_ms"], _ms(report["asof"]), market["bars"]
        if (report["status"] != "CURRENT" or report["source"] != "BYBIT" or report["symbol"] != "BTCUSDT"
                or report["paper_only"] is not True or report["orders_enabled"] is not False
                or report.get("live_trading_approved", False) is not False
                or type(close) is not int or not close <= stamp <= now < close+I
                or len(bars) > 200 or bars[-1]["timestamp_ms"]+I != close):
            raise ValueError()
        check = report.get("observations", {}).get("bybit", {}).get("chart_check", {})
        validate_candles(bars, now=_time(stamp), min_bars=LOOKBACK)
    except _ERRORS:
        raise ValueError("AUDIT_STALE") from None
    _check(type(check) is dict and check.get("status") != "DIFFERENT")
    return close, stamp, bars


def _join(prior, chart, history):
    """Require unchanged intersections or the reconciled local observer bridge."""
    start = prior[-1]["timestamp_ms"] + I
    gap = chart[0]["timestamp_ms"] - start
    bridge, indirect = [], 0
    if gap > 0:
        resolved = history(prior, chart) if history else None
        if resolved is None:
            return None
        bridge, indirect = resolved
        _check(type(indirect) is int and 0 <= indirect <= len(bridge)
               and len(bridge)*I == gap and bridge[0]["timestamp_ms"] == start)
        validate_candles(bridge, now=_time(chart[0]["timestamp_ms"]), min_bars=1)
    else:
        known = {bar["timestamp_ms"]: bar for bar in prior}
        _merge(known, chart)
    offset = max(0, -gap // I)
    return (bridge[:7] + chart[offset:offset+7])[:7], len(bridge), indirect


def _due(by_seq, done, close):
    """Yield validated, mature subjects in journal order, without looking up prices."""
    for seq, event in by_seq.items():
        if seq in done or event["kind"] not in _SUBJECTS:
            continue
        parsed = parse(event, by_seq)
        meta = parsed[0]
        if meta["status"] == "ELIGIBLE" and meta["end_ms"] <= close:
            yield parsed


def has_due(events, close):
    """Recheck all stored scores, including any manual audit in this same slot."""
    if type(close) is not int or not 0 < close < 2**53 or close % I:
        raise ValueError("AUDIT_STALE")
    by_seq, _, done = _verified(events, before=close+I)
    return next(_due(by_seq, done, close), None) is not None


def _prepare(events, report, now, history, *, count_remaining):
    close, stamp, chart = validated_market(report, now)
    by_seq, prices, done = _verified(events)
    _merge(prices, chart)
    records, missing, remaining = [], 0, 0
    due = _due(by_seq, done, close)
    for parsed in due:
        meta, prior = parsed[:2]
        try:
            joined = _join(prior, chart, history)
            if joined is None:
                # An old gap must not starve a later, complete window.
                missing += 1
                continue
            bars, bridged, indirect = joined
            _merge(prices, prior)
            _merge(prices, bars)
            outcome = score_parsed(parsed, bars[1:], now=_time(stamp))
        except _ERRORS:
            raise ValueError("AUDIT_MISMATCH") from None
        records.append(dict(seq=meta["seq"], bars=bars, digest=identity(outcome), bridged=bridged, indirect=indirect))
        if len(records) == _BATCH:
            if count_remaining:
                remaining = sum(1 for _ in due)
            break
    if not records:
        raise ValueError("AUDIT_GAP" if missing else "AUDIT_NOT_DUE")
    _check_order_windows(by_seq.values(), records)
    receipt = dict(version=1, source="BYBIT", symbol="BTCUSDT", close_ms=close, asof_ms=stamp, records=records)
    return receipt, missing, remaining


def prepare(events, report, now, history=None):
    return _prepare(events, report, now, history, count_remaining=False)[0]


def prepare_queue(events, report, now, history=None):
    """Return the unchanged receipt, gaps encountered, and mature subjects left unpriced."""
    return _prepare(events, report, now, history, count_remaining=True)


def verify_pending(events, data, stamp):
    """Recompute only the new batch against the authenticated, unchanged prefix."""
    try:
        _check(type(stamp) is int and 0 < stamp < 2**53)
        by_seq, prices, done = {}, {}, {}
        for seq, event in enumerate(events, 1):
            _check(type(event["seq"]) is int and event["seq"] == seq and event["created_ms"] <= stamp)
            by_seq[seq] = event
            if event["kind"] == "AUDIT":
                for entry in event["data"]["records"]:
                    done[entry["seq"]] = None
                    _merge(prices, entry["bars"])
        _check(type(data["records"]) is list and 0 < len(data["records"]) <= _BATCH)
        subjects = [record["seq"] for record in data["records"]]
        _check(subjects == sorted(subjects))
        pending = dict(seq=len(by_seq)+1, kind="AUDIT", created_ms=stamp, data=data)
        _receipt(pending, by_seq, prices, done)
        _check_order_windows(by_seq.values(), data["records"])
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def validate_commit(event):
    data = event["data"]
    if not data["asof_ms"] <= event["created_ms"] < data["close_ms"]+I:
        raise ValueError("AUDIT_STALE")
