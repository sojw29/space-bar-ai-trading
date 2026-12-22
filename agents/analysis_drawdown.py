"""Describe the deepest decline of a reconciled, initially flat CSV replay."""
from math import fsum, isclose

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY


def drawdown_window(replay):
    """Use the last equal high before the first occurrence of the worst drawdown."""
    marks = replay["summaries"]
    equity = [row["marked_equity"] for row in marks]
    # No fill is possible on the first decision bar.
    if not equity or equity[0] != INITIAL_EQUITY:
        raise ValueError("INVALID_INITIAL_MARK")
    high = peak = low = 0
    depth = 0.
    for i, mark in enumerate(equity):
        if mark >= equity[high]:
            high = i
        decline = 1 - mark/equity[high]
        if decline > depth:
            depth, peak, low = decline, high, i
    if not isclose(depth*100, replay["summary"]["max_drawdown_pct"], rel_tol=1e-12):
        raise ValueError("DRAWDOWN_MISMATCH")
    if not depth:
        return None

    def close_ms(i):
        return replay["timeline"][i]["bar_open_ms"] + INTERVAL_MS

    recovery = next((i for i in range(low+1,len(marks)) if equity[i] >= equity[peak]), None)
    end = recovery if recovery is not None else len(marks)-1
    # An execution at the peak close belongs to the next bar. The open at
    # the trough close cannot yet have affected the mark at the trough.
    attempts = [step["execution"] for step in replay["timeline"][peak+1:low+1] if step["execution"]]
    fills = [event["fill"] for event in attempts if event["status"]=="FILLED"]
    fees, spread, slippage = (fsum(fill[k] for fill in fills)
                              for k in ("fee","spread_cost","slippage_cost"))
    realized = marks[low]["realized_pnl"] - marks[peak]["realized_pnl"]
    if not isclose(realized, fsum(e["realized_pnl"] for e in attempts if e["status"]=="FILLED"),
                   rel_tol=1e-12, abs_tol=1e-8):
        raise ValueError("DRAWDOWN_SETTLEMENT_MISMATCH")
    change = equity[low] - equity[peak]
    return dict(peak_close_ms=close_ms(peak), trough_close_ms=close_ms(low),
                recovery_close_ms=close_ms(recovery) if recovery is not None else None,
                peak_equity=equity[peak], trough_equity=equity[low],
                decline_bars=low-peak, observed_bars=end-peak,
                change=change, realized_change=realized, unrealized_change=change-realized,
                fills=len(fills), rejections=len(attempts)-len(fills),
                costs=dict(fees=fees, spread=spread, slippage=slippage, total=fees+spread+slippage))
