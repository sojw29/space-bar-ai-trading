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


def _accumulate(bucket, parts):
    bucket["closed_trades"] += 1
    for key, value in parts.items():
        bucket[key] += value
    bucket["net_wins"] += int(parts["net_pnl"] > 0)
    bucket["wins_erased_by_costs"] += int(parts["gross_pnl"] > 0 and parts["net_pnl"] <= 0)


def closed_totals(executions, summary, visit):
    """Reconcile each filled long round trip and the whole ledger, including an open entry."""
    total = _bucket()
    entry = None
    for event in executions:
        if event["status"] in ("CAPACITY_REJECTED", "EXPOSURE_REJECTED"):
            continue
        if event["status"] != "FILLED" or event["intent"]["side"] != event["fill"]["side"]:
            raise ValueError("INVALID_EXECUTION")
        fill = event["fill"]
        if fill["side"] == "BUY" and entry is None:
            entry = event
            _reconcile(event["realized_pnl"], 0.)
            continue
        if fill["side"] != "SELL" or entry is None or entry["fill"]["quantity"] != fill["quantity"]:
            raise ValueError("INVALID_ROUND_TRIP")
        buy = entry["fill"]
        gross = fill["quantity"] * (fill["reference_price"] - buy["reference_price"])
        fees = buy["fee"] + fill["fee"]
        spread = buy["spread_cost"] + fill["spread_cost"]
        slippage = buy["slippage_cost"] + fill["slippage_cost"]
        net = event["realized_pnl"]
        _reconcile(gross - fees - spread - slippage, net)
        parts = dict(gross_pnl=gross, fees=fees, spread_cost=spread, slippage_cost=slippage, net_pnl=net)
        _accumulate(total, parts)
        visit(entry, event, parts)
        entry = None
    pending = entry["fill"] if entry else {}
    _reconcile(total["closed_trades"], summary["closed_trades"])
    _reconcile(total["net_pnl"], summary["realized_pnl"])
    _reconcile(total["fees"] + pending.get("fee", 0.), summary["total_fees"])
    _reconcile(pending.get("quantity", 0.), summary["open_quantity"])
    return total, pending


def attribute(result, regimes):
    """Group by the signal that preceded the entry fill."""
    groups = {name: _bucket() for name in ("UPTREND", "DOWNTREND", "SIDEWAYS", "HIGH_VOLATILITY")}

    def group(entry, exit_event, parts):
        regime = regimes[entry["timestamp_ms"] - INTERVAL_MS]
        _accumulate(groups[regime], parts)

    total, pending = closed_totals(result["executions"], result["summary"], group)
    return {"closed": total, "by_entry_signal": groups, "deferred_entry_fee": pending.get("fee", 0.)}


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
