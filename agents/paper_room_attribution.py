"""Descriptive diagnostics for validated paper replays. Never selects a strategy."""
from math import isclose

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.market_regime_v107 import classify
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_trade_session_v149 import OfflineTradeSession
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY


def signal_regimes(rows):
    """One causal V107 series, preserving preceding EMA history across test periods."""
    labels = classify([{"timestamp": r["timestamp_ms"], "close": r["close"]} for r in rows])
    return {item["timestamp"]: item["regime"] for item in labels}


def _bucket():
    return {"closed_trades": 0, "gross_pnl": 0., "fees": 0., "spread_cost": 0.,
            "slippage_cost": 0., "net_pnl": 0., "net_wins": 0, "wins_erased_by_costs": 0}


def _reconcile(actual, expected):
    if not isclose(actual, expected, abs_tol=1e-8, rel_tol=1e-12):
        raise ValueError("ATTRIBUTION_MISMATCH")


def attribute(result, regimes):
    """Pair only filled long round trips. Reference-price P&L uses actual simulated size."""
    total = _bucket()
    groups = {name: _bucket() for name in ("UPTREND", "DOWNTREND", "SIDEWAYS", "HIGH_VOLATILITY")}
    entry = None
    for event in result["executions"]:
        if event["status"] in ("CAPACITY_REJECTED", "EXPOSURE_REJECTED"):
            continue
        if event["status"] != "FILLED" or event["intent"]["side"] != event["fill"]["side"]:
            raise ValueError("INVALID_EXECUTION")
        fill = event["fill"]
        if fill["side"] == "BUY" and entry is None:
            entry = fill
            # Candle timestamps are opens. This signal closed at the fill timestamp.
            regime = regimes[event["timestamp_ms"] - INTERVAL_MS]
            _reconcile(event["realized_pnl"], 0.)
            continue
        if fill["side"] != "SELL" or entry is None or entry["quantity"] != fill["quantity"]:
            raise ValueError("INVALID_ROUND_TRIP")
        gross = fill["quantity"] * (fill["reference_price"] - entry["reference_price"])
        fees = entry["fee"] + fill["fee"]
        spread = entry["spread_cost"] + fill["spread_cost"]
        slippage = entry["slippage_cost"] + fill["slippage_cost"]
        net = event["realized_pnl"]
        _reconcile(gross - fees - spread - slippage, net)
        for bucket in (groups[regime], total):
            bucket["closed_trades"] += 1
            bucket["gross_pnl"] += gross
            bucket["fees"] += fees
            bucket["spread_cost"] += spread
            bucket["slippage_cost"] += slippage
            bucket["net_pnl"] += net
            bucket["net_wins"] += int(net > 0)
            bucket["wins_erased_by_costs"] += int(gross > 0 and net <= 0)
        entry = None
    summary = result["summary"]
    deferred = entry["fee"] if entry else 0.
    _reconcile(total["closed_trades"], summary["closed_trades"])
    _reconcile(total["net_pnl"], summary["realized_pnl"])
    _reconcile(total["fees"] + deferred, summary["total_fees"])
    _reconcile(entry["quantity"] if entry else 0., summary["open_quantity"])
    return {"closed": total, "by_entry_signal": groups, "deferred_entry_fee": deferred}


def passive_comparison(sample, result):
    """Fixed 10% long from first possible fill to scheduled last open, otherwise cash."""
    first, last = sample[LOOKBACK], sample[-1]
    quantity = INITIAL_EQUITY * POLICY["allocation"] / sample[LOOKBACK-1]["close"]
    book = OfflineTradeSession(INITIAL_EQUITY)
    for side, bar, previous in (("BUY", first, sample[LOOKBACK-1]), ("SELL", last, sample[-2])):
        fill = simulate_fill(side=side, quantity=quantity, reference_price=bar["open"],
                             available_volume=previous["volume"],
                             max_participation=POLICY["max_participation"], **result["costs"])
        if fill is None:
            return {"status": side + "_CAPACITY_REJECTED", "excess_pct_points": None}
        if side == "BUY" and fill.notional + fill.fee > INITIAL_EQUITY * POLICY["entry_cost_cap"]:
            return {"status": "EXPOSURE_REJECTED", "excess_pct_points": None}
        book.apply_fill(fill)
    passive = 100 * book.ledger.realized_pnl / INITIAL_EQUITY
    active = result["summary"]
    return {"status": "OPEN_ACTIVE_BOOK" if active["open_quantity"] else "COMPARABLE",
            "buy_ms": first["timestamp_ms"], "sell_ms": last["timestamp_ms"],
            "passive_return_pct": passive,
            "excess_pct_points": None if active["open_quantity"] else active["return_pct"] - passive}


def diagnostics(sample, result, regimes):
    return {**attribute(result, regimes), "passive": passive_comparison(sample, result)}
