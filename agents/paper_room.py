"""Long/flat BTCUSDT research replay. Only V145 simulated fills reach the ledger."""
from collections import Counter
from dataclasses import asdict, dataclass
from math import isfinite

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.multi_agent_v26 import analyze
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_trade_session_v149 import OfflineTradeSession

LOOKBACK = 55
INITIAL_EQUITY = 10_000.0
POLICY = {
    "allocation": 0.10, "entry_cost_cap": 0.20, "max_participation": 0.01,
    "stop": 0.006, "take": 0.018, "max_holding_bars": 12,
    "daily_loss": 0.02, "drawdown": 0.05,
    "spread_bps": 2.0, "slippage_bps": 3.0, "fee_bps": 5.5,
}


def meeting(window):
    """Run the V26 first round, then challenge price-only consensus with volume."""
    analysis = analyze(window)
    votes = {vote["agent"]: vote["decision"] for vote in analysis["agents"]}
    proposal = analysis["commander"]["decision"]
    # Trend, breakout and momentum all depend on price. Require separate
    # directional volume confirmation to open, even if all three agree.
    if analysis["commander"]["risk_veto"]:
        verdict, reason = "WAIT", "VOLATILITY_VETO"
    elif proposal == "LONG" and votes["ORBIT"] != "LONG":
        verdict, reason = "WAIT", "VOLUME_UNCONFIRMED"
    elif proposal == "WAIT":
        verdict, reason = "WAIT", "NO_CONSENSUS"
    else:
        verdict, reason = proposal, "CONSENSUS"
    return {"analysis": analysis, "verdict": verdict, "review": reason}


@dataclass(frozen=True)
class Intent:
    side: str
    quantity: float
    reason: str
    decided_at_ms: int
    volume: float


class _Book:
    """One isolated simulation per run. Exits take priority and stay pending on rejection."""

    def __init__(self, stress):
        self.session = OfflineTradeSession(INITIAL_EQUITY)
        self.costs = {k: POLICY[k] * (2 if stress else 1)
                      for k in ("spread_bps", "slippage_bps", "fee_bps")}
        self.pending = None
        self.held = 0
        self.rejections = 0
        self.peak = self.mark = self.day_open = INITIAL_EQUITY
        self.max_drawdown = 0.0
        self.day = None
        self.daily_stop = self.halted = False

    def summary(self):
        ledger = self.session.ledger
        return {
            "closed_trades": len(self.session.performance.records),
            "realized_pnl": ledger.realized_pnl, "total_fees": ledger.total_fees,
            "open_quantity": ledger.signed_qty, "marked_equity": self.mark,
            "max_drawdown_pct": 100 * self.max_drawdown,
            "return_pct": 100 * (self.mark / INITIAL_EQUITY - 1),
            "halted": self.halted, "rejections": self.rejections,
        }

    def _execute(self, timestamp, opening):
        pending = self.pending
        if pending is None:
            return None
        if pending.decided_at_ms != timestamp:
            raise ValueError("NON_ADJACENT_FILL")
        fill = simulate_fill(side=pending.side, quantity=pending.quantity,
                             reference_price=opening, available_volume=pending.volume,
                             max_participation=POLICY["max_participation"], **self.costs)
        result = {"timestamp_ms": timestamp, "intent": asdict(pending)}
        if fill is None:
            return dict(result, status="CAPACITY_REJECTED")
        if pending.side == "BUY" and (
                fill.notional + fill.fee > self.mark * POLICY["entry_cost_cap"]):
            return dict(result, status="EXPOSURE_REJECTED")
        pnl = self.session.apply_fill(fill)
        self.held = 0
        return dict(result, status="FILLED", fill=asdict(fill), realized_pnl=pnl)

    def _risk(self, timestamp, close):
        ledger = self.session.ledger
        day = timestamp // 86_400_000
        if day != self.day:
            self.day, self.day_open, self.daily_stop = day, self.mark, False
        self.mark = INITIAL_EQUITY + ledger.realized_pnl + ledger.unrealized_pnl(close)
        if not isfinite(self.mark) or self.mark <= 0:
            raise ValueError("INVALID_PAPER_EQUITY")
        self.peak = max(self.peak, self.mark)
        self.max_drawdown = max(self.max_drawdown, 1 - self.mark / self.peak)
        self.halted |= self.max_drawdown >= POLICY["drawdown"]
        self.daily_stop |= self.mark <= self.day_open * (1 - POLICY["daily_loss"])
        if self.halted:
            return "DRAWDOWN_HALT"
        if self.daily_stop:
            return "DAILY_STOP"
        return None

    def close_bar(self, bar, review):
        ts, price = bar["timestamp_ms"], bar["close"]
        execution = self._execute(ts, bar["open"])
        if execution and execution["status"] != "FILLED":
            self.rejections += 1
        guard = self._risk(ts, price)
        ledger = self.session.ledger
        verdict = review["verdict"]
        risk_veto = review["analysis"]["commander"]["risk_veto"]
        side = None
        if ledger.signed_qty:
            self.held += 1
            move = price / ledger.average_entry - 1
            if self.pending and self.pending.side == "SELL":
                reason = self.pending.reason
            elif guard:
                reason = guard
            elif risk_veto:
                reason = "VOLATILITY_VETO"
            elif move <= -POLICY["stop"]:
                reason = "STOP"
            elif move >= POLICY["take"]:
                reason = "TAKE"
            elif verdict == "SHORT":
                reason = "OPPOSING_CONSENSUS"
            elif self.held >= POLICY["max_holding_bars"]:
                reason = "TIME_LIMIT"
            else:
                reason = "HOLD"
            if reason != "HOLD":
                side, quantity = "SELL", ledger.signed_qty
        elif guard:
            reason = guard
        elif execution and execution["status"] == "FILLED":
            reason = "COOLDOWN"
        elif verdict == "LONG":
            side, reason = "BUY", "CONFIRMED_LONG"
            quantity = self.mark * POLICY["allocation"] / price
        else:
            reason = "LONG_ONLY" if verdict == "SHORT" else review["review"]
        self.pending = (Intent(side, quantity, reason, ts + INTERVAL_MS, bar["volume"])
                        if side else None)
        return {"bar_open_ms": ts, "execution": execution, "reason": reason,
                "next_intent": asdict(self.pending) if self.pending else None,
                "guard": guard, "quantity": ledger.signed_qty, "equity": self.mark,
                "meeting": review}


def replay(rows, *, stress=False, trace=False, panel=None):
    """Start flat. The first 54 bars are observations only, never a source of fills."""
    validate_candles(rows, min_bars=LOOKBACK)
    if type(stress) is not bool:
        raise ValueError("INVALID_STRESS_MODE")
    bars = [{"timestamp": row["timestamp_ms"] // 1000,
             **{key: row[key] for key in ("open", "high", "low", "close", "volume")}}
            for row in rows]
    book = _Book(stress)
    events, timeline, summaries = [], [], []
    decisions = Counter()
    inference = False
    for i in range(LOOKBACK-1, len(rows)):
        review = meeting(bars[i-LOOKBACK+1:i+1])
        if panel is not None:
            discussion = panel.discuss(rows[i-LOOKBACK+1:i+1], review["verdict"],
                                       review["analysis"]["commander"]["risk_veto"])
            review["local_panel"] = discussion
            inference |= any(v["probabilities"] is not None for v in discussion["votes"])
            # Classifiers may veto entries only. Never suppress a protective
            # exit, create an entry, or override the deterministic risk gate.
            if review["verdict"] == "LONG" and discussion["decision"] != "LONG":
                review["verdict"], review["review"] = "WAIT", "MODEL_ABSTENTION"
        step = book.close_bar(rows[i], review)
        decisions[step["reason"]] += 1
        if step["execution"]:
            events.append(step["execution"])
        if trace:
            timeline.append(step)
            summaries.append(book.summary())
    return {
        "paper_only": True, "orders_enabled": False, "live_trading_approved": False,
        "model_inference_performed": inference, "validated_edge": False,
        "first_decision_bar_ms": rows[LOOKBACK-1]["timestamp_ms"],
        "last_bar_ms": rows[-1]["timestamp_ms"], "costs": book.costs,
        "decisions": dict(decisions), "latest": step, "executions": events,
        "summary": book.summary(),
        **({"timeline": timeline, "summaries": summaries} if trace else {}),
    }
