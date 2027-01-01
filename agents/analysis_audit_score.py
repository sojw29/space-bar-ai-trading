"""Private, read-only forward audit. No order, monetary return or learned weight.

A decision published during a five-minute bar skips that bar. Its observation
is the first subsequent open through the sixth completed close. A revision
and its earlier opinion are compared on that same later window.
"""
from datetime import datetime, timezone
from math import isfinite

from agents.analysis_desk_evidence import NAMES, run
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_team import Agent, _ms, canonical, identity
from agents.analysis_team_review import _decision, _validated_round
from agents.analysis_research_roles import ROLES
from agents.analysis_team_signals import _trend
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.paper_room import LOOKBACK


_KINDS = ("SUBMIT", "RESEARCH", "REVISE", "REVIEW")
_CHAIR = ("HALTED", "RISK_LIMIT", "INSUFFICIENT", "WAIT", "MORE_ANALYSIS")
_ERRORS = (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, OSError)


def _require(ok):
    if not ok:
        raise ValueError("AUDIT_TARGET_INVALID")


def _integer(value):
    return type(value) is int and 0 < value < 2**53


def _meta(event):
    """Never echo arbitrary text or malformed numbers even on an invalid record."""
    event = event if isinstance(event, dict) else {}
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    kind, source = event.get("kind"), data.get("source")
    seq, close, stamp = event.get("seq"), data.get("close_ms"), event.get("created_ms")
    stamp = stamp if _integer(stamp) else 0
    start = (stamp//I + 1)*I if stamp else 0
    return dict(seq=seq if _integer(seq) else 0, kind=kind if kind in _KINDS else "UNKNOWN",
                source=source if source in ("BYBIT", "CSV") else "UNKNOWN",
                close_ms=close if _integer(close) else 0, published_ms=stamp,
                start_ms=start, end_ms=start+6*I if start else 0,
                status="INVALID", decision="UNKNOWN")


def _window(bars, close, asof):
    validate_candles(bars, now=datetime.fromtimestamp(asof/1000, timezone.utc), min_bars=LOOKBACK)
    _require(len(bars) <= 200 and bars[-1]["timestamp_ms"] + I == close)
    _require(all(isfinite(x) for x in _trend(bars)[:2]))
    return bars


def _round(data, asof, state):
    from agents.analysis_team_session import _stored_frame

    frozen = _stored_frame(data)
    _require(frozen["symbol"] == "BTCUSDT" and frozen["status"] == state and _integer(frozen["asof_ms"])
             and frozen["asof_ms"] == asof and _integer(frozen["close_ms"]))
    rows = _validated_round(data["opinions"])
    ids = {key: identity(value) for key, value in frozen["inputs"].items()}
    for name, row in rows.items():
        _require(row["input_ids"] == {k: ids[k] for k in ROLES[name].sources if k in ids}
                 and row["market_status"] == state and row["source"] == frozen["source"]
                 and row["close_ms"] == frozen["close_ms"] and row["asof_ms"] == asof)
    return _window(frozen["inputs"]["bars"], frozen["close_ms"], asof), rows


def _chair(review, initial, rows, by_seq, seq, prior):
    """Cross-check the chair's recorded result without another ballot or discussion."""
    _require(review["frame_id"] == initial["frame"]["id"] and review["decision"] in _CHAIR
             and review["paper_only"] is True and review["orders_enabled"] is False
             and review["entry_blocked"] is True and review["used_for_book"] is False)
    votes = review["votes"]
    _require(votes == {k: row["direction"] if row["status"] == "OBSERVED" else "WAIT"
                       for k, row in rows.items()})
    conflict = {"LONG", "SHORT"} <= set(votes.values())
    decision, _ = _decision(rows, votes, conflict)
    risk = rows["SHIELD"]
    veto = risk["metrics"].get("veto") is not False or risk["status"] != "OBSERVED"
    # A missing observer ledger deliberately omits the policy projection.
    # Recover the owner's latch at review time, ignoring any subsequent change.
    policy = risk_state([by_seq[i] for i in sorted(by_seq) if i < seq])
    own_stop = initial.get("trip") and prior == policy["version"]
    _require(own_stop or initial.get("policy_version", 0) == policy["version"])
    projected = initial["frame"]["inputs"].get("risk", {}).get("policy")
    if projected is not None and not own_stop:
        _require(canonical(projected) == canonical(policy))
    if policy["halted"] and decision != "HALTED":
        decision, veto = "HALTED", True
    _require(review["decision"] == decision and review["shield_veto"] is veto)
    return decision


def _read(event, by_seq, depth=0):
    meta = _meta(event)
    kind, seq = meta["kind"], meta["seq"]
    close, published = meta["close_ms"], meta["published_ms"]
    _require(depth <= 4 and kind in _KINDS and seq and close and published and close % I == 0
             and meta["source"] != "UNKNOWN" and isinstance(by_seq, dict))
    data = event["data"]
    asof = _ms(data["asof"])
    state = "HISTORY" if meta["source"] == "CSV" else "CURRENT"
    _require(data.get("symbol", "BTCUSDT") == "BTCUSDT" and data.get("status", state) == state
             and close <= asof <= published)
    status = "ARCHIVE" if state == "HISTORY" else "LATE" if published >= close+I else "ELIGIBLE"
    bars, rows, prior, old = None, {}, None, {}
    if kind == "SUBMIT":
        _require(data["symbol"] == "BTCUSDT" and data["status"] == state)
        rows = data["rows"]
        _require(rows.keys() == set(NAMES) and all(
            rows[k]["agent"] == k and rows[k]["decision"] in ("LONG", "SHORT", "WAIT")
            and rows[k]["status"] in ("COMPLETE", "ABSTAIN", "INSUFFICIENT", "ERROR") for k in NAMES))
        decision = rows["COMMANDER"]["decision"]
        if "audit_bars" in data:
            bars = _window(data["audit_bars"], close, asof)
            _require(len(bars) == LOOKBACK and canonical(run(dict(bars=bars, close_ms=close), "ALL")) == canonical(rows))
        elif status == "ELIGIBLE":
            status = "UNPINNED"
    else:
        if kind in ("REVISE", "REVIEW"):
            prior = data["previous_seq" if kind == "REVISE" else "initial_seq"]
            _require(_integer(prior) and prior < seq)
            origin = by_seq[prior]
            _require(origin["seq"] == prior and origin["kind"] in ("RESEARCH", "REVISE"))
            parent, before, old, _, _ = _read(origin, by_seq, depth+1)
            _require(parent["source"] == meta["source"] and parent["published_ms"] <= published)
        if kind == "REVIEW":
            _require(parent["close_ms"] == close and asof >= _ms(origin["data"]["asof"]))
            decision = _chair(data["review"], origin["data"], old, by_seq, seq, prior)
            bars = before
        else:
            decision = "OPINIONS"
            bars, rows = _round(data, asof, state)
            if kind == "REVISE":
                _require(parent["close_ms"] < close and parent["published_ms"] <= asof)
                prior_prices = {bar["timestamp_ms"]: bar for bar in before}
                _require(all(prior_prices.get(bar["timestamp_ms"], bar) == bar for bar in bars))
                changes = [dict(agent=name, **Agent(name).revise(old[name], row))
                           for name, row in rows.items()
                           if row["verifiable"] and row["input_ids"] != old[name]["input_ids"]]
                _require(canonical(data["revisions"]) == canonical(changes))
    meta.update(status=status, decision=decision)
    return meta, bars, rows, prior, old


def parse(event, by_seq):
    """Return (metadata, bars, rows, prior_seq, prior_rows) for this server-side read only."""
    try:
        return _read(event, by_seq)
    except _ERRORS:
        return _meta(event), None, {}, None, {}


def target(event, by_seq):
    """Classify every candidate, including records that can never be scored."""
    return parse(event, by_seq)[0]


def prior_bars(event, by_seq):
    """The pinned signal-time bars only, safe for a caller to join by timestamp."""
    meta, bars, _, _, _ = parse(event, by_seq)
    _require(meta["status"] == "ELIGIBLE")
    return [dict(row) for row in bars]


def _hit(side, change):
    return None if side in (None, "WAIT") else change > 0 if side == "LONG" else change < 0


def score(event, by_seq, future, *, now):
    """Score one eligible event against exactly six complete BTCUSDT bars."""
    return score_parsed(parse(event, by_seq), future, now=now)


def score_parsed(parsed, future, *, now):
    """Reuse a trusted parse result in one request, never client-supplied data."""
    _require(type(parsed) is tuple and len(parsed) == 5)
    meta, bars, rows, prior, old = parsed
    _require(meta["status"] == "ELIGIBLE")
    try:
        validate_candles(future, min_bars=6, now=now)
        _require(isinstance(now, datetime) and now.utcoffset() is not None
                 and len(future) == 6 and future[0]["timestamp_ms"] == meta["start_ms"])
        opening, closing = future[0]["open"], future[-1]["close"]
        move = closing / opening - 1
        _require(move > -1 and isfinite(move*100))
    except _ERRORS:
        raise ValueError("AUDIT_WINDOW_INVALID") from None

    results = []
    # Include the V26 chair and volatility guard for traceability only.
    # A REVIEW records opportunity movement, not a second set of votes.
    for name in (NAMES if meta["kind"] == "SUBMIT" else rows):
        row = rows[name]
        previous = Agent(name).vote(old[name]) if old else None
        if meta["kind"] == "SUBMIT":
            side = row["decision"] if row["status"] == "COMPLETE" else "WAIT"
            ref, hit = identity(row), _hit(side, move)
        else:
            agent = Agent(name)
            outcome = agent.evaluate(row, future, now=now)
            side = agent.vote(row)
            ref, hit = outcome["reference"], outcome["directional_hit"]
        results.append(dict(agent=name, status=row["status"], direction=side, hit=hit,
                            reference=ref, previous=previous, previous_hit=_hit(previous, move)))
    regime = {"LONG":"UP", "SHORT":"DOWN", "WAIT":"RANGE"}[_trend(bars)[2]]
    return dict(meta, status="SCORED", open=opening, close=closing, change_pct=100*move,
                reference_price=bars[-1]["close"], rows=results, prior_seq=prior, regime=regime)
